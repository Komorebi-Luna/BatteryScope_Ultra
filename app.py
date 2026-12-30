# SPDX-License-Identifier: GPL-3.0-only
"""电池观测台 —— charge.py 的可视化桌面面板（液态玻璃版）。

启动：
    python app.py            正常模式（连接手机后可用）
    python app.py --demo     演示模式（无需设备，用样例数据预览界面）

依赖：PySide6（pip install PySide6）。采集逻辑复用同级目录的 charge.py，
不重复实现，保证与命令行版本口径完全一致。
"""

from __future__ import annotations

import copy
import math
import os
import re
import sys
import threading
import time
import webbrowser
from collections import deque
from datetime import datetime, timedelta
from html import escape
from pathlib import Path
from statistics import median

BASE = Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QUrl,
    QRect,
    QRectF,
    QSize,
    Qt,
    QThread,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QDesktopServices,
    QFont,
    QFontMetrics,
    QIcon,
    QImage,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

import charge
import updater
import wireless
from ui.wireless import PairingImage, WirelessWorker, WirelessTabs, RadioArt
from ui import charts, report as report_mod, theme
from ui.charts import LineChart, RatingBar
from ui.optics import DeepGlass, HealthDial, PhoneArt, liquid_selector

APP_VERSION = "4.3.4"
AI_SEARCH_ENDPOINT = "https://www.qianwen.com/"

SOURCE_LABEL = {
    "sysfs": "内核节点",
    "framework": "电池服务",
    "oplus": "厂商 BMS 节点",
    "learned": "电量计学习值",
    "estimated": "库仑计反推",
    "stats": "框架统计值",
    "unlearned": "学习未收敛",
    "design_echo": "设计值回填",
    "none": "不可用",
}

_SPLIT_NUM_RE = re.compile(r"^([+\-]?\d+(?:\.\d+)?)\s*(.*)$")
_UNSAFE_WIN_NAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def _safe_export_stem(text: str, fallback: str = "电池") -> str:
    """清理导出默认文件名中的 Windows 非法字符与保留设备名，同时保留中文与空格可读性。"""
    s = _UNSAFE_WIN_NAME_RE.sub("_", str(text or "")).strip(" .")
    while ".." in s:
        s = s.replace("..", "_")
    if not s:
        return fallback
    if s.split(".", 1)[0].upper() in getattr(charge, "_WIN_RESERVED_NAMES", ()):
        s = f"_{s}"
    return s[:64]


# ────────────────────────────── 后台采集线程 ──────────────────────────────


class DeviceScanWorker(QThread):
    done = Signal(object, str, str)

    def __init__(self):
        super().__init__()
        self._stop_event = threading.Event()

    def stop(self):
        self._stop_event.set()

    def run(self):
        adb = ""
        try:
            adb = charge.find_adb() or ""
            devices, error = charge.scan_devices(adb, self._stop_event) if adb else ([], "找不到 ADB，请检查平台工具或 ADB_PATH。")
            if adb and wireless.active():
                try:
                    # Windows 上同一 USB 接口只能被一个 ADB 服务独占。本机 15037 无线服务
                    # 若先启动并接管了 USB 手机，默认 5037 服务就看不到它；这里把 15037
                    # 看到的全部设备（无线 + 被接管的 USB）并入列表，并保留 server_port。
                    shared = wireless.Client(adb, self._stop_event).all_devices()
                    if shared:
                        shared_ids = {d["serial"] for d in shared}
                        devices = [d for d in devices if d["serial"] not in shared_ids] + shared
                        states = {d.get("state") for d in devices}
                        if "device" in states:
                            error = ""
                        elif states & {"unauthorized", "authorizing"}:
                            error = "请解锁手机，确认允许这台电脑进行调试。"
                        elif states & {"offline", "connecting"}:
                            error = "设备离线，请重新连接数据线并刷新，或检查无线调试连接端口。"
                except wireless.WirelessError as exc:
                    if not devices:
                        error = str(exc)
        except Exception as exc:
            devices, error = [], str(exc)
        if not self._stop_event.is_set():
            self.done.emit(devices, adb, error)


class CollectWorker(QThread):
    ok = Signal(object)
    failed = Signal(str)

    def __init__(self, adb_exe: str, serial: str, rated, typical, model: str = "", *,
                 test_conditions_confirmed: bool = False, server_port=None, cells=1):
        super().__init__()
        self.adb_exe = adb_exe
        self.server_port = server_port
        self.serial = serial
        self.rated = rated
        self.typical = typical
        self.model = model
        self.cells = charge.normalize_cells(cells) or 1
        self.test_conditions_confirmed = test_conditions_confirmed
        self._stop_event = threading.Event()

    def stop(self):
        self._stop_event.set()

    def run(self):
        try:
            adb = charge.Adb(self.adb_exe, self.serial, cancel_event=self._stop_event, server_port=self.server_port)
            record = charge.collect(adb)
            rated, typical = self.rated, self.typical
            cells = self.cells
            got = (record.get("device") or {}).get("model") or ""
            if self.model and got and self.model != got:
                rated, typical, cells = None, None, 1
            rep = charge.derive(record, rated, typical,
                                test_conditions_confirmed=self.test_conditions_confirmed,
                                cells=cells)
            if not self._stop_event.is_set():
                self.ok.emit({"report": rep, "record": record})
        except Exception as exc:
            self.failed.emit(str(exc))


class MonitorWorker(QThread):
    sample = Signal(object)
    failed = Signal(str)

    def __init__(self, adb_exe: str, serial: str, interval: float, rated, typical, model: str = "", *,
                 cells=1, server_port=None, measurement=False):
        super().__init__()
        self.measurement = measurement
        self.adb_exe = adb_exe
        self.server_port = server_port
        self.serial = serial
        self.interval = max(1.0, float(interval))
        self.rated = rated
        self.typical = typical
        self.model = model
        self.cells = charge.normalize_cells(cells) or 1
        self._stop_event = threading.Event()

    def stop(self):
        self._stop_event.set()

    def run(self):
        adb = charge.Adb(self.adb_exe, self.serial, cancel_event=self._stop_event, server_port=self.server_port)
        estimator = charge.CounterCurrentEstimator()
        consecutive_errors = 0
        next_tick = time.monotonic()
        while not self._stop_event.is_set():
            try:
                if self.measurement:
                    rep = charge.collect(adb, measurement=True)
                else:
                    record = charge.collect(adb, light=True)
                    if self._stop_event.is_set():
                        return
                    rated, typical = self.rated, self.typical
                    cells = self.cells
                    got = (record.get("device") or {}).get("model") or ""
                    if self.model and got and self.model != got:
                        rated, typical, cells = None, None, 1
                    rep = charge.derive(record, rated, typical, cells=cells)
                    if rep.get("current_a") is None:
                        raw = record.get("battery_raw") or {}
                        powered = any(
                            str(raw.get(k, "")).strip().lower() == "true"
                            for k in ("ac powered", "usb powered", "wireless powered", "dock powered")
                        )
                        amps = estimator.sample(
                            time.monotonic(), rep.get("charge_counter_mah"),
                            charging=bool(powered or rep.get("status_code") == 2),
                        )
                        if amps is not None:
                            charge.apply_estimated_current(rep, amps)
                    else:
                        estimator.reset()
                consecutive_errors = 0
                if not self._stop_event.is_set():
                    self.sample.emit(rep)
            except Exception as exc:
                consecutive_errors += 1
                if self._stop_event.is_set():
                    return
                # 容忍 1 次瞬态 USB 抖动重试，连续 2 次失败再上报终止
                if consecutive_errors >= 2:
                    self.failed.emit(str(exc))
                    return
                if self._stop_event.wait(0.35):
                    return
                continue

            # 单调时钟定频调度：扣除本次采集耗时，消除累计采样漂移，并在 stop() 时即时唤醒
            next_tick += self.interval
            now = time.monotonic()
            if next_tick < now:
                next_tick = now + self.interval
            wait_sec = max(0.05, next_tick - now)
            if self._stop_event.wait(wait_sec):
                return


class UpdateSignals(QObject):
    checked = Signal(object)
    progress = Signal(object)
    downloaded = Signal(object)
    failed = Signal(str)


def _run_update_check(signals: UpdateSignals, current_version: str):
    try:
        res = updater.check_for_update(current_version)
        signals.checked.emit({"ok": True, **res})
    except Exception as exc:
        signals.checked.emit({"ok": False, "error": str(exc) or "检查更新失败"})


def _run_update_download(signals: UpdateSignals, target: dict, current_version: str, cancel_event):
    try:
        prep = updater.prepare_update(
            target, current_version,
            progress=lambda done, total: signals.progress.emit(
                {"done": done, "total": total, "label": "正在下载更新包…"}),
            status=lambda text: signals.progress.emit({"done": -1, "total": -1, "label": text}),
            cancel=cancel_event,
        )
        signals.downloaded.emit(prep)
    except updater.UpdateCancelled:
        signals.failed.emit("已取消更新。")
    except Exception as exc:
        signals.failed.emit(str(exc) or "更新失败")


# ────────────────────────────── 液态玻璃基础组件与动效 ──────────────────────────────


def make_card(hi: bool = False, kind: str | None = None, radius: int = 20, strength: float = 1.0, elevated: bool = False) -> QFrame:
    name = kind or ("CardHi" if hi else "Card")
    if name == "Plain":
        card = QFrame()
        card.setObjectName("Plain")
        return card
    card = GlassCard(radius=radius, strength=strength, elevated=elevated or hi)
    card.setObjectName(name)
    return card


def make_rule() -> QFrame:
    line = QFrame()
    line.setObjectName("Rule")
    line.setFixedHeight(1)
    return line


def text_label(text: str, obj: str = "") -> QLabel:
    lbl = QLabel(text)
    lbl.setTextFormat(Qt.PlainText)
    if obj:
        lbl.setObjectName(obj)
    return lbl


class AutoHeightLabel(QLabel):
    """Word-wrapped rich-text label that always asks for its full height."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setTextFormat(Qt.RichText)
        self.setWordWrap(True)
        self.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        self._fit_width = -1

    def _fit(self, width: int | None = None) -> None:
        w = int(width if width is not None else self.width())
        if w <= 8:
            return
        h = self.heightForWidth(w)
        if h is not None and h > 0:
            target = int(h) + 3
            if self.minimumHeight() != target or self.maximumHeight() != target:
                self.setFixedHeight(target)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        w = event.size().width()
        if w != self._fit_width:
            self._fit_width = w
            self._fit(w)

    def setText(self, text: str) -> None:
        super().setText(text)
        self._fit_width = -1
        if self.width() > 120:
            self._fit(self.width())


class GlassCard(QFrame):
    """液态玻璃卡片：多层投影 + 磨砂主体 + 凸透镜高光 + 对角镜面亮边 + 光标追踪高光。"""

    def __init__(
        self,
        parent=None,
        radius: int = 20,
        strength: float = 1.0,
        tint: str | None = None,
        tint_alpha: int = 0,
        elevated: bool = False,
        interactive: bool = True,
        pad: tuple[float, float, float, float] = (3.5, 2.0, 3.5, 5.0),
    ):
        super().__init__(parent)
        self._radius = radius
        self._strength = strength
        self._tint = tint
        self._tint_alpha = tint_alpha
        self._elevated = elevated
        self._interactive = interactive
        self._pad = pad
        self._hover = 0.0
        self._hover_target = 0.0
        self._hover_pos: QPointF | None = None
        self._last_hover_paint_pos: QPointF | None = None
        self._flash = 0.0
        self._idle_cache: QPixmap | None = None
        self._idle_cache_key: tuple | None = None

        self._hover_anim = QVariantAnimation(self)
        self._hover_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._hover_anim.valueChanged.connect(self._on_hover)

        self._flash_anim = QVariantAnimation(self)
        self._flash_anim.setDuration(560)
        self._flash_anim.setStartValue(0.0)
        self._flash_anim.setKeyValueAt(0.25, 1.0)
        self._flash_anim.setEndValue(0.0)
        self._flash_anim.setEasingCurve(QEasingCurve.InOutSine)
        self._flash_anim.valueChanged.connect(self._on_flash)

        self.setAttribute(Qt.WA_StyledBackground, False)
        self.setAttribute(Qt.WA_Hover, interactive)
        if interactive:
            self.setMouseTracking(True)

    def invalidate_glass_cache(self):
        self._idle_cache = None
        self._idle_cache_key = None

    def _on_hover(self, value):
        self._hover = float(value)
        self.update()

    def _on_flash(self, value):
        self._flash = float(value)
        self.update()

    def pulse_highlight(self):
        self._flash_anim.stop()
        self._flash_anim.start()

    def _animate_hover(self, target: float, ms: int):
        # 避免 HoverEnter 与 enterEvent 重复重启同一方向动画
        if abs(target - self._hover_target) < 1e-4:
            return
        self._hover_target = target
        self._hover_anim.stop()
        self._hover_anim.setDuration(ms)
        self._hover_anim.setStartValue(self._hover)
        self._hover_anim.setEndValue(target)
        self._hover_anim.start()

    def event(self, ev):
        if self._interactive:
            t = ev.type()
            if t == QEvent.HoverMove:
                pos = ev.position()
                self._hover_pos = pos
                if self._hover > 0.01:
                    prev = self._last_hover_paint_pos
                    if prev is None or (pos.x() - prev.x()) ** 2 + (pos.y() - prev.y()) ** 2 >= 4.0:
                        self._last_hover_paint_pos = pos
                        self.update()
            elif t == QEvent.HoverEnter:
                self._hover_pos = ev.position()
                self._last_hover_paint_pos = self._hover_pos
                self._animate_hover(1.0, 170)
            elif t == QEvent.HoverLeave:
                self._last_hover_paint_pos = None
                self._animate_hover(0.0, 260)
        return super().event(ev)

    def resizeEvent(self, event):
        self._idle_cache = None
        self._idle_cache_key = None
        super().resizeEvent(event)

    def glass_rect(self) -> QRectF:
        pl, pt, pr, pb = self._pad
        return QRectF(self.rect()).adjusted(pl, pt, -pr, -pb)

    def _get_idle_pixmap(self) -> QPixmap:
        w, h = self.width(), self.height()
        dpr = max(1.0, float(self.devicePixelRatioF()))
        key = (w, h, round(dpr, 3), self._radius, self._strength, self._tint, self._tint_alpha, self._elevated, self._pad)
        if self._idle_cache is not None and self._idle_cache_key == key:
            return self._idle_cache
        pw = max(1, int(math.ceil(w * dpr)))
        ph = max(1, int(math.ceil(h * dpr)))
        pix = QPixmap(pw, ph)
        pix.setDevicePixelRatio(dpr)
        pix.fill(Qt.transparent)
        cp = QPainter(pix)
        theme.draw_liquid_glass(
            cp,
            self.glass_rect(),
            radius=self._radius,
            strength=self._strength,
            hover=0.0,
            hover_pos=None,
            tint=self._tint,
            tint_alpha=self._tint_alpha,
            shadow=True,
            shadow_alpha=1.0,
            elevated=self._elevated,
        )
        cp.end()
        self._idle_cache = pix
        self._idle_cache_key = key
        return pix

    def paintEvent(self, event):
        r = self.glass_rect()
        if r.width() <= 2 or r.height() <= 2:
            return
        p = QPainter(self)
        # 静态态直接复用 DPR 感知离屏玻璃缓存（单次 blit 替代 7 层矢量梯度重算）
        if self._hover <= 0.005 and self._flash <= 0.005:
            p.drawPixmap(0, 0, self._get_idle_pixmap())
            p.end()
            return
        hv = max(self._hover, self._flash * 0.72)
        theme.draw_liquid_glass(
            p,
            r,
            radius=self._radius,
            strength=self._strength + self._flash * 0.12,
            hover=hv,
            hover_pos=self._hover_pos if self._hover > 0.02 else None,
            tint=self._tint,
            tint_alpha=self._tint_alpha,
            shadow=True,
            shadow_alpha=1.0,
            elevated=self._elevated,
        )
        p.end()


class WarnGlassBanner(GlassCard):
    """未满充暖琥珀液态玻璃警示条，带左侧发光指示条。"""

    def __init__(self, parent=None):
        super().__init__(
            parent,
            radius=15,
            strength=0.74,
            tint="#FFDEA4",
            tint_alpha=99,
            interactive=False,
            pad=(3.0, 1.5, 3.0, 4.0),
        )
        self.setObjectName("WarnBanner")

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = self.glass_rect()
        # 琥珀外细框
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(217, 138, 22, 78), 1.0))
        p.drawRoundedRect(r, self._radius, self._radius)
        # 左侧圆润发光强调条
        p.setPen(Qt.NoPen)
        bar_g = QLinearGradient(0, r.top() + 7, 0, r.bottom() - 7)
        bar_g.setColorAt(0.0, QColor("#F3AA36"))
        bar_g.setColorAt(1.0, QColor(theme.WARN))
        p.setBrush(bar_g)
        p.drawRoundedRect(QRectF(r.left() + 6.5, r.top() + 8.0, 4.0, max(6.0, r.height() - 16.0)), 2.0, 2.0)
        p.end()


class BackgroundWidget(QWidget):
    """极光折射渐变底 + 柔光斑轻微呼吸漂移（Ultra：1/3 降采样离屏缓存 + 失焦自动休眠）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._phase = 0.25
        self._ambient_paused = False
        self._buf: QImage | None = None
        self._buf_key: tuple | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(160)  # The slow backdrop is independent of full-rate UI transitions.
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def pause_ambient(self, paused: bool):
        self._ambient_paused = paused

    def _tick(self):
        if self._ambient_paused or not self.isVisible():
            return
        win = self.window()
        if win is not None and (win.isMinimized() or not win.isActiveWindow()):
            return
        self._phase = (self._phase + 0.013) % (math.tau * 100.0)
        self._buf_key = None
        self.update()

    def _ensure_buffer(self) -> QImage:
        # 极光径向渐变属于极低空间频率，1/3 分辨率离屏渲染 + 双线性平滑放大肉眼无损且像素计算量降 ~9x
        bw = max(160, min(520, self.width() // 3))
        bh = max(100, min(340, self.height() // 3))
        key = (bw, bh, round(self._phase, 4))
        if self._buf is not None and self._buf_key == key:
            return self._buf
        if self._buf is None or self._buf.width() != bw or self._buf.height() != bh:
            self._buf = QImage(bw, bh, QImage.Format_RGB32)
        bp = QPainter(self._buf)
        bp.setRenderHint(QPainter.Antialiasing, False)
        theme.draw_aurora_backdrop(bp, QRectF(0.0, 0.0, float(bw), float(bh)), phase=self._phase, intensity=1.0)
        bp.end()
        self._buf_key = key
        return self._buf

    def paintEvent(self, event):
        if self.width() <= 0 or self.height() <= 0:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        p.drawImage(self.rect(), self._ensure_buffer())
        p.end()


def resource_path(rel: str) -> Path:
    """兼容源码运行与 PyInstaller 打包后的资源路径。"""
    base = Path(getattr(sys, "_MEIPASS", BASE))
    return base / rel


class FadeOverlay(QWidget):
    """由半透明弧形玻璃带揭示新页，带内轻微偏移底层画面。"""

    def __init__(self, parent, old_pix: QPixmap, new_pix: QPixmap, direction: int = 1):
        super().__init__(parent)
        self._old = old_pix
        self._new = new_pix
        self._progress = 0.0  # 0 -> 1
        self._direction = direction
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)

    def set_progress(self, value: float):
        self._progress = max(0.0, min(1.0, float(value)))
        self.update()

    # 兼容原方法名
    def set_alpha(self, value: float):
        self._progress = 1.0 - max(0.0, min(1.0, float(value)))
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        t = self._progress
        if t == 0:
            p.drawPixmap(0, 0, self._old)
        if not 0 < t < 1:
            p.end()
            return

        width, height = self.width(), self.height()
        direction = self._direction
        lift = math.sin(math.pi * t)
        crest = height * (t if direction > 0 else 1 - t)
        depth = min(width * .11, 94) * lift

        leading = QPainterPath(QPointF(0, crest))
        leading.cubicTo(width * .27, crest + direction * depth,
                        width * .68, crest - direction * depth, width, crest)
        old_region = QPainterPath(leading)
        far = height if direction > 0 else 0
        old_region.lineTo(width, far)
        old_region.lineTo(0, far)
        old_region.closeSubpath()

        p.save()
        p.setClipPath(old_region)
        p.drawPixmap(0, 0, self._old)
        p.restore()

        # A curved strip with a tapered width and separate highlights on its two edges.
        thickness = min(55.0, height * .09) * lift
        trailing = QPainterPath(QPointF(width, crest - direction * thickness * .35))
        trailing.cubicTo(width * .68, crest - direction * (depth + thickness),
                         width * .27, crest + direction * (depth - thickness),
                         0, crest - direction * thickness * .35)
        lens = QPainterPath(leading)
        lens.connectPath(trailing)
        lens.closeSubpath()
        p.save()
        p.setClipPath(lens)
        p.drawPixmap(QPointF(0, direction * 2.8 * lift), self._new)
        p.restore()

        bounds = lens.boundingRect()
        glaze = QLinearGradient(bounds.topLeft(), bounds.bottomRight())
        glaze.setColorAt(0.0, QColor(203, 231, 252, int(68 * lift)))
        glaze.setColorAt(0.55, QColor(251, 250, 255, int(22 * lift)))
        glaze.setColorAt(1.0, QColor(218, 202, 251, int(60 * lift)))
        p.fillPath(lens, glaze)
        p.setPen(QPen(QColor(132, 146, 211, int(43 * lift)), 5))
        p.drawPath(leading)
        p.setPen(QPen(QColor(247, 253, 255, int(208 * lift)), 1.6))
        p.drawPath(leading)
        p.setPen(QPen(QColor(255, 251, 255, int(115 * lift)), 1))
        p.drawPath(trailing)
        p.end()


def crossfade_stack(stack, old_pix, new_pix, ms: int = 250, direction: int = 1):
    prev = getattr(stack, "_overlay", None)
    if prev is not None:
        try:
            prev.deleteLater()
        except RuntimeError:
            pass
    overlay = FadeOverlay(stack, old_pix, new_pix, direction=direction)
    overlay.setGeometry(stack.rect())
    overlay.show()
    overlay.raise_()

    anim = QVariantAnimation(overlay)
    anim.setDuration(ms)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(QEasingCurve.InOutCubic)
    anim.valueChanged.connect(overlay.set_progress)
    def finish():
        overlay.hide()
        if getattr(stack, "_overlay", None) is overlay:
            stack._overlay = None
        overlay.deleteLater()
    anim.finished.connect(finish)
    anim.start()
    stack._fade_anim = anim
    stack._overlay = overlay


def fade_in(widget: QWidget, ms: int = 260):
    """给控件加一层淡入效果，结束后移除 effect 以免影响绘制性能。"""
    if widget.graphicsEffect() is not None:
        return
    effect = QGraphicsOpacityEffect(widget)
    widget.setGraphicsEffect(effect)
    anim = QPropertyAnimation(effect, b"opacity", widget)
    anim.setDuration(ms)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(QEasingCurve.OutCubic)

    def _clear():
        try:
            widget.setGraphicsEffect(None)
        except RuntimeError:
            pass

    anim.finished.connect(_clear)
    anim.start()
    widget._fade_anim = anim


class IconBadge(QWidget):
    """极简半透明 tinted 玻璃图标徽章。"""

    def __init__(self, icon_name: str, color: str = theme.ACCENT, size: int = 22, parent=None):
        super().__init__(parent)
        self._icon = icon_name
        self._color = QColor(color)
        self.setFixedSize(size, size)

    def set_color(self, color: str):
        self._color = QColor(color)
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        rad = r.width() * 0.32
        c = self._color
        p.setPen(QPen(QColor(c.red(), c.green(), c.blue(), 58), 0.75))
        p.setBrush(QColor(c.red(), c.green(), c.blue(), 24))
        p.drawRoundedRect(r, rad, rad)
        inset = max(3.4, r.width() * 0.21)
        theme.draw_icon(p, self._icon, r.adjusted(inset, inset, -inset, -inset), c, pen_w=1.42)
        p.end()


class AppLogoBadge(QWidget):
    """侧栏顶部应用液态玻璃图标。"""

    def __init__(self, size: int = 40, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        ico = resource_path("assets/app.png")
        self._img = QImage(str(ico)) if ico.exists() else QImage()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        r = QRectF(self.rect()).adjusted(1.5, 1.0, -1.5, -2.5)
        rad = r.width() * 0.28
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(58, 72, 134, 34))
        p.drawRoundedRect(r.adjusted(-0.5, 1.8, 0.5, 2.5), rad + 0.8, rad + 0.8)

        path = QPainterPath()
        path.addRoundedRect(r, rad, rad)
        if not self._img.isNull():
            p.save()
            p.setClipPath(path)
            p.drawImage(r, self._img)
            p.restore()
        else:
            bg = QLinearGradient(r.topLeft(), r.bottomRight())
            bg.setColorAt(0.0, QColor("#E2E9FF"))
            bg.setColorAt(1.0, QColor("#DAF3EC"))
            p.fillPath(path, bg)
            ring = r.adjusted(9, 9, -9, -9)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(theme.ACCENT), 3.4, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(ring, 90 * 16, -260 * 16)

        # 镜面细边框
        rim = QLinearGradient(r.topLeft(), r.bottomRight())
        rim.setColorAt(0.0, QColor(255, 255, 255, 250))
        rim.setColorAt(0.5, QColor(255, 255, 255, 120))
        rim.setColorAt(1.0, QColor(255, 255, 255, 230))
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QBrush(rim), 1.25))
        p.drawPath(path)
        p.end()


def make_section_header(title: str, icon_name: str, color: str = theme.ACCENT, trailing: QWidget | None = None) -> QHBoxLayout:
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(7)
    row.addWidget(IconBadge(icon_name, color, 20))
    row.addWidget(text_label(title, "CardTitle"))
    row.addStretch(1)
    if trailing is not None:
        row.addWidget(trailing)
    return row


class LiquidButton(QPushButton):
    """液态玻璃胶囊按钮：平滑悬停高光、按压弹性微沉、矢量图标。"""

    def __init__(
        self,
        text: str = "",
        parent=None,
        icon_name: str = "",
        chevron: bool = False,
        capsule: bool = True,
        height: int = 36,
    ):
        super().__init__(text, parent)
        self._icon_name = icon_name
        self._chevron = chevron
        self._capsule = capsule
        self._hover = 0.0
        self._press = 0.0
        self._hover_pos: QPointF | None = None

        self.setFixedHeight(height)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover, True)
        self.setMouseTracking(True)

        self._h_anim = QVariantAnimation(self)
        self._h_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._h_anim.valueChanged.connect(lambda v: self._set_h(float(v)))

        self._p_anim = QVariantAnimation(self)
        self._p_anim.setEasingCurve(QEasingCurve.OutQuad)
        self._p_anim.valueChanged.connect(lambda v: self._set_p(float(v)))

    def _set_h(self, v: float):
        self._hover = v
        self.update()

    def _set_p(self, v: float):
        self._press = v
        self.update()

    def set_icon_name(self, name: str):
        self._icon_name = name
        self.update()

    def sizeHint(self) -> QSize:
        f = theme.make_font(12.5, QFont.DemiBold if self.objectName() == "Primary" else QFont.Medium)
        fm = QFontMetrics(f)
        tw = fm.horizontalAdvance(self.text())
        extra = 32
        if self._icon_name:
            extra += 19
        if self._chevron:
            extra += 15
        return QSize(max(self.minimumWidth(), tw + extra), self.height())

    def enterEvent(self, event):
        self._hover_pos = event.position()
        self._h_anim.stop()
        self._h_anim.setDuration(150)
        self._h_anim.setStartValue(self._hover)
        self._h_anim.setEndValue(1.0)
        self._h_anim.start()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._h_anim.stop()
        self._h_anim.setDuration(220)
        self._h_anim.setStartValue(self._hover)
        self._h_anim.setEndValue(0.0)
        self._h_anim.start()
        super().leaveEvent(event)

    def mouseMoveEvent(self, event):
        self._hover_pos = event.position()
        if self._hover > 0.01:
            self.update()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.isEnabled():
            self._p_anim.stop()
            self._p_anim.setDuration(80)
            self._p_anim.setStartValue(self._press)
            self._p_anim.setEndValue(1.0)
            self._p_anim.start()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        self._p_anim.stop()
        self._p_anim.setDuration(170)
        self._p_anim.setStartValue(self._press)
        self._p_anim.setEndValue(0.0)
        self._p_anim.start()
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)

        enabled = self.isEnabled()
        is_primary = self.objectName() == "Primary"
        is_ghost = self.objectName() == "Ghost"
        hv = self._hover if enabled else 0.0
        pr = self._press if enabled else 0.0

        inset_x = 1.5 + pr * 0.9
        inset_y_top = 1.5 + pr * 1.1
        inset_y_bot = 3.0 - pr * 0.4
        r = QRectF(self.rect()).adjusted(inset_x, inset_y_top, -inset_x, -inset_y_bot)
        rad = r.height() * 0.5 if self._capsule else min(13.0, r.height() * 0.45)

        if is_primary:
            # 宝石态靛紫液态玻璃主按钮
            if enabled:
                # 柔和彩色投影光晕
                p.setPen(Qt.NoPen)
                for sp, dy, al in ((3.2, 2.8, int(24 + hv * 16 - pr * 12)), (1.5, 1.5, int(36 + hv * 18 - pr * 16))):
                    if al > 0:
                        sr = r.adjusted(-sp * 0.35, dy * 0.4, sp * 0.35, dy + sp * 0.25)
                        p.setBrush(QColor(86, 102, 244, max(0, al)))
                        p.drawRoundedRect(sr, rad + sp * 0.25, rad + sp * 0.25)
                bg = QLinearGradient(r.topLeft(), r.bottomRight())
                c_a = theme.mix_color("#4A62E6", "#7581FE", hv * 0.42 - pr * 0.15)
                c_m = theme.mix_color("#6159E6", "#796DEC", hv * 0.35 - pr * 0.12)
                c_b = theme.mix_color("#8552DD", "#A28AF6", hv * 0.42 - pr * 0.15)
                for tint in (c_a, c_m, c_b):
                    tint.setAlpha(round(75 + hv * 32))
                bg.setColorAt(0.0, c_a)
                bg.setColorAt(0.52, c_m)
                bg.setColorAt(1.0, c_b)
                path = QPainterPath()
                path.addRoundedRect(r, rad, rad)
                p.fillPath(path, bg)

                p.save()
                p.setClipPath(path)
                # 顶部拱形液膜高光
                gloss = QLinearGradient(0, r.top(), 0, r.top() + r.height() * 0.58)
                gloss.setColorAt(0.0, QColor(255, 255, 255, int(105 + hv * 36)))
                gloss.setColorAt(0.45, QColor(255, 255, 255, int(26 + hv * 14)))
                gloss.setColorAt(1.0, QColor(255, 255, 255, 0))
                p.fillRect(r, gloss)
                # 光标跟随柔光
                if hv > 0.01 and self._hover_pos is not None:
                    rg = QRadialGradient(self._hover_pos, r.width() * 0.65)
                    rg.setColorAt(0.0, QColor(255, 255, 255, int(68 * hv)))
                    rg.setColorAt(1.0, QColor(255, 255, 255, 0))
                    p.fillRect(r, rg)
                p.restore()

                # 对角线白色镜面边框
                rim = QLinearGradient(r.topLeft(), r.bottomRight())
                rim.setColorAt(0.0, QColor(255, 255, 255, 195))
                rim.setColorAt(0.5, QColor(255, 255, 255, 78))
                rim.setColorAt(1.0, QColor(255, 255, 255, 165))
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QBrush(rim), 1.1))
                p.drawRoundedRect(r.adjusted(0.4, 0.4, -0.4, -0.4), rad - 0.4, rad - 0.4)
                fg_color = QColor("#25265C")
            else:
                path = QPainterPath()
                path.addRoundedRect(r, rad, rad)
                p.fillPath(path, QColor(90, 108, 246, 48))
                p.setPen(QPen(QColor(255, 255, 255, 130), 1.0))
                p.drawPath(path)
                fg_color = QColor(theme.ACCENT)
        else:
            st = (0.94 if is_ghost else 1.08) * (1.0 if enabled else 0.55)
            theme.draw_liquid_glass(
                p,
                r,
                radius=rad,
                strength=st,
                hover=hv,
                hover_pos=self._hover_pos if hv > 0.02 else None,
                tint=theme.ACCENT if pr > 0.05 else None,
                tint_alpha=int(18 * pr),
                shadow=enabled,
                shadow_alpha=max(0.25, 0.72 - pr * 0.45),
            )
            fg_color = QColor(theme.MUT_SOFT if not enabled else (theme.INK if (hv > 0.25 or not is_ghost) else theme.INK2))

        # 居中绘制图标 + 文字 + 右侧下拉箭头
        f = theme.make_font(12.5, QFont.DemiBold if is_primary else QFont.Medium)
        p.setFont(f)
        fm = QFontMetrics(f)
        txt = self.text()
        tw = fm.horizontalAdvance(txt)
        ico_s = 13.5 if self._icon_name else 0.0
        ico_gap = 6.0 if (self._icon_name and txt) else 0.0
        chv_s = 10.5 if self._chevron else 0.0
        chv_gap = 4.0 if (self._chevron and txt) else 0.0
        tot = ico_s + ico_gap + tw + chv_gap + chv_s
        x_cur = r.center().x() - tot * 0.5
        cy = r.center().y()

        if self._icon_name:
            ir = QRectF(x_cur, cy - ico_s * 0.5, ico_s, ico_s)
            theme.draw_icon(p, self._icon_name, ir, fg_color, pen_w=1.55)
            x_cur += ico_s + ico_gap

        if txt:
            p.setPen(fg_color)
            p.drawText(QRectF(x_cur, r.top(), tw + 2.0, r.height()), Qt.AlignLeft | Qt.AlignVCenter, txt)
            x_cur += tw + chv_gap

        if self._chevron:
            cc = QColor(fg_color)
            cc.setAlpha(175)
            theme.draw_icon(p, "chevron_down", QRectF(x_cur, cy - chv_s * 0.5 + 0.5, chv_s, chv_s), cc, pen_w=1.6)

        p.end()


class SidebarUpdateButton(QPushButton):
    """侧栏左下角的 iOS 液态玻璃「检查更新」按钮：渐变图标徽章 + 版本胶囊 + 柔光悬停。"""

    def __init__(self, text: str = "检查更新", parent=None):
        super().__init__(text, parent)
        self._hover = 0.0
        self._press = 0.0
        self._hover_pos: QPointF | None = None
        self._busy = False
        self._has_update = False
        self._version = ""
        self._pulse = 0.0
        self.setFixedHeight(46)
        self.setMinimumWidth(150)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover, True)
        self.setMouseTracking(True)
        self.setToolTip("检查 BatteryScope Ultra 最新版本（无需访问 GitHub）")
        self._h_anim = QVariantAnimation(self)
        self._h_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._h_anim.valueChanged.connect(lambda v: self._set_h(float(v)))
        self._p_anim = QVariantAnimation(self)
        self._p_anim.setEasingCurve(QEasingCurve.OutQuad)
        self._p_anim.valueChanged.connect(lambda v: self._set_p(float(v)))
        self._pulse_anim = QVariantAnimation(self)
        self._pulse_anim.setDuration(1100)
        self._pulse_anim.setLoopCount(-1)
        self._pulse_anim.setStartValue(0.0)
        self._pulse_anim.setKeyValueAt(0.5, 1.0)
        self._pulse_anim.setEndValue(0.0)
        self._pulse_anim.setEasingCurve(QEasingCurve.InOutSine)
        self._pulse_anim.valueChanged.connect(lambda v: self._set_pulse(float(v)))

    def _set_h(self, v: float):
        self._hover = v
        self.update()

    def _set_p(self, v: float):
        self._press = v
        self.update()

    def _set_pulse(self, v: float):
        self._pulse = v
        self.update()

    def set_state(self, *, busy: bool = False, has_update: bool = False, version: str | None = None):
        self._busy = bool(busy)
        self._has_update = bool(has_update)
        if version is not None:
            self._version = str(version)
        if self._busy:
            if self._pulse_anim.state() != QVariantAnimation.Running:
                self._pulse_anim.start()
        else:
            self._pulse_anim.stop()
            self._pulse = 0.0
        self.update()

    def enterEvent(self, event):
        self._hover_pos = event.position()
        self._h_anim.stop()
        self._h_anim.setDuration(150)
        self._h_anim.setStartValue(self._hover)
        self._h_anim.setEndValue(1.0)
        self._h_anim.start()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._h_anim.stop()
        self._h_anim.setDuration(220)
        self._h_anim.setStartValue(self._hover)
        self._h_anim.setEndValue(0.0)
        self._h_anim.start()
        super().leaveEvent(event)

    def mouseMoveEvent(self, event):
        self._hover_pos = event.position()
        if self._hover > 0.01:
            self.update()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.isEnabled():
            self._p_anim.stop()
            self._p_anim.setDuration(80)
            self._p_anim.setStartValue(self._press)
            self._p_anim.setEndValue(1.0)
            self._p_anim.start()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        self._p_anim.stop()
        self._p_anim.setDuration(170)
        self._p_anim.setStartValue(self._press)
        self._p_anim.setEndValue(0.0)
        self._p_anim.start()
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        enabled = self.isEnabled()
        hv = self._hover if enabled else 0.0
        pr = self._press if enabled else 0.0
        r = QRectF(self.rect()).adjusted(1.5, 1.5 + pr * 0.8, -1.5, -3.0 + pr * 0.4)
        rad = r.height() * 0.5
        accent_tint = self._has_update or hv > 0.35
        theme.draw_liquid_glass(
            p, r, radius=rad, strength=1.10 + hv * 0.12, hover=hv,
            hover_pos=self._hover_pos if hv > 0.02 else None,
            tint=theme.ACCENT if accent_tint else None,
            tint_alpha=int(10 + hv * 10 + (12 if self._has_update else 0)) if accent_tint else 0,
            shadow=enabled, shadow_alpha=0.82 + hv * 0.18, rim_boost=1.06,
        )
        path = QPainterPath()
        path.addRoundedRect(r, rad, rad)
        p.save()
        p.setClipPath(path)
        if hv > 0.01 or self._has_update:
            glow = QRadialGradient(QPointF(r.right() - 34, r.bottom() - 4), r.width() * 0.58)
            glow.setColorAt(0.0, QColor(148, 122, 255, int((18 if self._has_update else 0) + hv * 32)))
            glow.setColorAt(1.0, QColor(148, 122, 255, 0))
            p.fillRect(r, glow)
        # 悬浮时沿顶部滑过的柔光
        if hv > 0.02 and self._hover_pos is not None:
            hg = QRadialGradient(self._hover_pos, r.width() * 0.6)
            hg.setColorAt(0.0, QColor(255, 255, 255, int(66 * hv)))
            hg.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.fillRect(r, hg)
        p.restore()

        # 渐变图标徽章（靛→紫）
        badge = QRectF(r.left() + 9.0, r.center().y() - 13.0, 26.0, 26.0)
        alpha = 235 if enabled else 110
        if self._busy:
            alpha = int(175 + 60 * self._pulse)
        if self._has_update and enabled:
            glow = QRadialGradient(badge.center(), 22.0)
            glow.setColorAt(0.0, QColor(122, 104, 255, int(72 + hv * 35)))
            glow.setColorAt(1.0, QColor(122, 104, 255, 0))
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(glow))
            p.drawEllipse(badge.center(), 21.0, 21.0)
        bg = QLinearGradient(badge.topLeft(), badge.bottomRight())
        c1 = QColor("#5A6CF6"); c1.setAlpha(alpha)
        c2 = QColor("#8E6DF7"); c2.setAlpha(alpha)
        if self._has_update and enabled:
            c1 = QColor("#6B63F3"); c1.setAlpha(alpha)
            c2 = QColor("#A66BF2"); c2.setAlpha(alpha)
        bg.setColorAt(0.0, c1)
        bg.setColorAt(1.0, c2)
        bpath = QPainterPath()
        bpath.addRoundedRect(badge, 9.0, 9.0)
        p.fillPath(bpath, bg)
        p.save()
        p.setClipPath(bpath)
        gloss = QLinearGradient(0, badge.top(), 0, badge.top() + badge.height() * 0.6)
        gloss.setColorAt(0.0, QColor(255, 255, 255, 95))
        gloss.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillRect(badge, gloss)
        p.restore()
        p.setPen(QPen(QColor(255, 255, 255, 150), 0.8))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(badge.adjusted(0.4, 0.4, -0.4, -0.4), 9.0, 9.0)
        theme.draw_icon(p, "refresh", badge.adjusted(6.4, 6.4, -6.4, -6.4), QColor(255, 255, 255, max(150, alpha)), pen_w=1.65)
        if self._has_update and enabled:
            dot = QPointF(badge.right() - 1.5, badge.top() + 2.0)
            p.setPen(QPen(QColor(255, 250, 240, 235), 1.4))
            p.setBrush(QColor("#FF9A4A"))
            p.drawEllipse(dot, 3.4 + 0.5 * self._pulse, 3.4 + 0.5 * self._pulse)

        # 文字 + 右侧版本胶囊
        cy = r.center().y()
        txt = "正在检查…" if self._busy else ("发现新版本" if self._has_update else "检查更新")
        f = theme.make_font(12.6, QFont.DemiBold if (self._has_update or hv > 0.2) else QFont.Medium)
        p.setFont(f)
        fm = QFontMetrics(f)
        tx = badge.right() + 8.0
        right_edge = r.right() - 9.0
        if self._version:
            fv = theme.make_font(9.6, QFont.DemiBold)
            vtxt = f"V{self._version}"
            vw = QFontMetrics(fv).horizontalAdvance(vtxt) + 14.0
            vrect = QRectF(right_edge - vw, cy - 9.5, vw, 19.0)
            vpath = QPainterPath()
            vpath.addRoundedRect(vrect, 9.5, 9.5)
            p.setPen(QPen(QColor(255, 255, 255, 190), 0.8))
            p.setBrush(QColor(255, 255, 255, 130 if enabled else 80))
            p.drawPath(vpath)
            p.setFont(fv)
            p.setPen(QColor(theme.ACCENT if enabled else theme.MUT))
            p.drawText(vrect, Qt.AlignCenter, vtxt)
            right_edge = vrect.left() - 5.0
        p.setFont(f)
        fg = QColor(theme.INK if enabled else theme.MUT_SOFT)
        if self._has_update and enabled:
            fg = QColor("#31328A")
        avail = max(10.0, right_edge - tx)
        p.setPen(fg)
        p.drawText(QRectF(tx, r.top(), avail, r.height()), Qt.AlignLeft | Qt.AlignVCenter,
                   fm.elidedText(txt, Qt.ElideRight, int(avail)))
        p.end()


class UpdateSparkBadge(QWidget):
    """更新弹窗的渐变液态玻璃图标徽章。"""

    def __init__(self, icon_name: str = "spark", c1: str = "#5A6CF6", c2: str = "#9A6DF7",
                 size: int = 52, parent=None):
        super().__init__(parent)
        self._icon = icon_name
        self._c1 = QColor(c1)
        self._c2 = QColor(c2)
        self.setFixedSize(size, size)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(2.0, 1.5, -2.0, -3.0)
        rad = r.width() * 0.31
        glow = QRadialGradient(r.center(), r.width() * 0.75)
        glow.setColorAt(0.0, QColor(self._c1.red(), self._c1.green(), self._c1.blue(), 62))
        glow.setColorAt(1.0, QColor(self._c1.red(), self._c1.green(), self._c1.blue(), 0))
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(glow))
        p.drawEllipse(r.center(), r.width() * 0.72, r.width() * 0.72)
        path = QPainterPath()
        path.addRoundedRect(r, rad, rad)
        bg = QLinearGradient(r.topLeft(), r.bottomRight())
        bg.setColorAt(0.0, self._c1)
        bg.setColorAt(1.0, self._c2)
        p.fillPath(path, bg)
        p.save()
        p.setClipPath(path)
        gloss = QLinearGradient(0, r.top(), 0, r.top() + r.height() * 0.58)
        gloss.setColorAt(0.0, QColor(255, 255, 255, 105))
        gloss.setColorAt(0.5, QColor(255, 255, 255, 24))
        gloss.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillRect(r, gloss)
        p.restore()
        rim = QLinearGradient(r.topLeft(), r.bottomRight())
        rim.setColorAt(0.0, QColor(255, 255, 255, 190))
        rim.setColorAt(0.55, QColor(255, 255, 255, 70))
        rim.setColorAt(1.0, QColor(255, 255, 255, 155))
        p.setPen(QPen(QBrush(rim), 1.0))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(r.adjusted(0.4, 0.4, -0.4, -0.4), rad - 0.4, rad - 0.4)
        theme.draw_icon(p, self._icon, r.adjusted(12.5, 12.5, -12.5, -12.5), QColor("#FFFFFF"), pen_w=1.9)
        p.end()


def _draw_click_cursor(p: QPainter, rect: QRectF, color: str = "#FFFFFF") -> None:
    """绘制醒目的“点击”光标图标：鼠标指针 + 点击放射线。"""
    p.save()
    p.setRenderHint(QPainter.Antialiasing, True)
    x, y, w, h = rect.left(), rect.top(), rect.width(), rect.height()

    def pt(nx: float, ny: float) -> QPointF:
        return QPointF(x + nx * w, y + ny * h)

    c = QColor(color)
    p.setPen(Qt.NoPen)
    p.setBrush(c)
    path = QPainterPath()
    path.moveTo(pt(0.34, 0.26))
    path.lineTo(pt(0.34, 0.84))
    path.lineTo(pt(0.46, 0.71))
    path.lineTo(pt(0.56, 0.94))
    path.lineTo(pt(0.67, 0.89))
    path.lineTo(pt(0.57, 0.66))
    path.lineTo(pt(0.74, 0.64))
    path.closeSubpath()
    p.drawPath(path)

    pen = QPen(c, max(1.35, w * 0.065), Qt.SolidLine, Qt.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    for (ax, ay), (bx, by) in (
        ((0.21, 0.19), (0.08, 0.07)),
        ((0.34, 0.15), (0.32, 0.01)),
        ((0.16, 0.33), (0.01, 0.31)),
    ):
        p.drawLine(pt(ax, ay), pt(bx, by))
    p.restore()


class ClickBadge(QWidget):
    """渐变圆形“点击”徽标：用于 AI 搜索卡片的视觉锚点。"""

    def __init__(self, size: int = 44, parent=None):
        super().__init__(parent)
        self._size = size
        self.setFixedSize(size, size)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        s = float(self._size)
        r = QRectF(3.0, 3.0, s - 6.0, s - 6.0)
        # 柔和投影光晕
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(90, 108, 246, 32))
        p.drawRoundedRect(r.adjusted(-2.2, -1.2, 2.2, 3.0), 16.0, 16.0)
        grad = QLinearGradient(r.topLeft(), r.bottomRight())
        grad.setColorAt(0.0, QColor("#5C6CFF"))
        grad.setColorAt(0.55, QColor("#7B62F2"))
        grad.setColorAt(1.0, QColor("#9B6CF7"))
        path = QPainterPath()
        path.addRoundedRect(r, 14.5, 14.5)
        p.fillPath(path, grad)
        # 顶部高光
        p.save()
        p.setClipPath(path)
        gloss = QLinearGradient(0, r.top(), 0, r.top() + r.height() * 0.62)
        gloss.setColorAt(0.0, QColor(255, 255, 255, 105))
        gloss.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillRect(r, gloss)
        p.restore()
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 150), 1.0))
        p.drawRoundedRect(r, 14.5, 14.5)
        _draw_click_cursor(p, r.adjusted(r.width() * 0.20, r.height() * 0.18, -r.width() * 0.20, -r.height() * 0.18), "#FFFFFF")
        p.end()


class AISearchButton(LiquidButton):
    """AI 搜索主按钮：靛紫渐变液态玻璃 + 醒目点击图标 + 右侧「千问网页版 ↗」徽标。"""

    def __init__(self, text: str = "使用千问网页版搜索", parent=None):
        super().__init__(text, parent, icon_name="click", height=46)
        self.setObjectName("Primary")
        self.setAccessibleName("使用千问网页版搜索（点击跳转到千问网页版）")

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        enabled = self.isEnabled()
        hv = self._hover if enabled else 0.0
        pr = self._press if enabled else 0.0
        inset_x = 1.5 + pr * 0.9
        r = QRectF(self.rect()).adjusted(inset_x, 1.5 + pr * 1.1, -inset_x, -2.6 + pr * 0.4)
        rad = r.height() * 0.5
        path = QPainterPath()
        path.addRoundedRect(r, rad, rad)
        if not enabled:
            p.fillPath(path, QColor(120, 130, 180, 70))
            p.setPen(QPen(QColor(255, 255, 255, 120), 1.0))
            p.drawPath(path)
            p.end()
            return

        # 柔和彩色光晕
        p.setPen(Qt.NoPen)
        for sp, dy, al in ((4.0, 3.2, int(26 + hv * 18 - pr * 12)), (1.8, 1.8, int(40 + hv * 22 - pr * 14))):
            if al > 0:
                sr = r.adjusted(-sp * 0.35, dy * 0.4, sp * 0.35, dy + sp * 0.25)
                p.setBrush(QColor(92, 98, 244, max(0, al)))
                p.drawRoundedRect(sr, rad + sp * 0.25, rad + sp * 0.25)

        bg = QLinearGradient(r.topLeft(), r.bottomRight())
        c1 = QColor(theme.mix_color("#4A5CEC", "#6678FF", hv))
        c2 = QColor(theme.mix_color("#6554E8", "#8372F6", hv))
        c3 = QColor(theme.mix_color("#8A50D8", "#A486F5", hv))
        for c in (c1, c2, c3):
            c.setAlpha(246)
        bg.setColorAt(0.0, c1)
        bg.setColorAt(0.52, c2)
        bg.setColorAt(1.0, c3)
        p.fillPath(path, bg)

        p.save()
        p.setClipPath(path)
        gloss = QLinearGradient(0, r.top(), 0, r.top() + r.height() * 0.6)
        gloss.setColorAt(0.0, QColor(255, 255, 255, int(96 + hv * 34)))
        gloss.setColorAt(0.42, QColor(255, 255, 255, 22))
        gloss.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillRect(r, gloss)
        if hv > 0.01 and self._hover_pos is not None:
            rg = QRadialGradient(self._hover_pos, r.width() * 0.5)
            rg.setColorAt(0.0, QColor(255, 255, 255, int(56 * hv)))
            rg.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.fillRect(r, rg)
        if pr > 0.01:
            p.fillRect(r, QColor(20, 24, 80, int(22 * pr)))
        p.restore()

        rim = QLinearGradient(r.topLeft(), r.bottomRight())
        rim.setColorAt(0.0, QColor(255, 255, 255, 205))
        rim.setColorAt(0.5, QColor(255, 255, 255, 86))
        rim.setColorAt(1.0, QColor(255, 255, 255, 170))
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QBrush(rim), 1.1))
        p.drawRoundedRect(r.adjusted(0.4, 0.4, -0.4, -0.4), rad - 0.4, rad - 0.4)

        # 主图标 + 文字（整条按钮居中，无右侧徽标）
        f = theme.make_font(14.2, QFont.Bold)
        p.setFont(f)
        fm = QFontMetrics(f)
        txt = self.text()
        tw = fm.horizontalAdvance(txt)
        ico = 19.0
        gap = 8.0
        total = ico + gap + tw
        ix = r.center().x() - total * 0.5
        ico_r = QRectF(ix, r.center().y() - 9.5, 19.0, 19.0)
        if self._icon_name == "check":
            theme.draw_icon(p, "check", ico_r, "#FFFFFF", pen_w=2.3)
        else:
            _draw_click_cursor(p, ico_r, "#FFFFFF")
        tx = ix + ico + gap
        p.setPen(QColor("#FFFFFF"))
        p.drawText(QRectF(tx - 1.0, r.top(), tw + 10.0, r.height()),
                   Qt.AlignLeft | Qt.AlignVCenter, txt)
        p.end()


class LiquidSidebarNav(QWidget):
    """iOS 26 悬浮液态玻璃侧栏导航：带弹性滑动高亮胶囊与矢量图标。"""

    currentRowChanged = Signal(int)

    def __init__(self, items: list[tuple[str, str]], parent=None):
        super().__init__(parent)
        self._items = items  # [(label, icon_name), ...]
        self._current = 0
        self._hover_idx = -1
        self._pill_y = self._from_y = 2.0
        self._row_h = 46.0
        self._row_gap = 9.0
        self._stretch = 1.0

        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)
        min_h = int(len(items) * self._row_h + max(0, len(items) - 1) * self._row_gap + 8)
        self.setFixedHeight(min_h)

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(560)
        self._anim.setEasingCurve(QEasingCurve.Linear)
        self._anim.valueChanged.connect(self._on_slide)
        self._anim.finished.connect(self._on_slide_done)

    def _y_for(self, idx: int) -> float:
        return 2.0 + idx * (self._row_h + self._row_gap)

    def fit_height(self, window_height):
        # Reserve room for both the wireless button and the multi-device selector.
        row = min(46, max(33, (window_height - 338) // 6))
        gap = min(9, max(2, (window_height - 540) // 16))
        if (row, gap) == (self._row_h, self._row_gap):
            return
        self._anim.stop()
        self._row_h, self._row_gap = row, gap
        self.setFixedHeight(len(self._items) * (row + gap) - gap + 8)
        self._on_slide_done()

    def _on_slide(self, v):
        self._stretch = float(v)
        self._pill_y = self._from_y + (self._y_for(self._current)-self._from_y)*self._stretch
        self.update()

    def _on_slide_done(self):
        self._stretch = 1.0
        self._pill_y = self._y_for(self._current)
        self.update()

    def currentRow(self) -> int:
        return self._current

    def setCurrentRow(self, idx: int, animate: bool = True, emit_signal: bool = True):
        if idx < 0 or idx >= len(self._items):
            return
        changed = idx != self._current
        old_y = self._pill_y if changed else self._y_for(idx)
        self._current = idx
        target_y = self._y_for(idx)
        if animate and self.isVisible() and changed:
            self._anim.stop()
            self._from_y = old_y
            self._stretch = 0.0
            self._anim.setStartValue(0.0)
            self._anim.setEndValue(1.0)
            self._anim.start()
        else:
            self._anim.stop()
            self._pill_y = target_y
            self._stretch = 1.0
            self.update()
        if changed and emit_signal:
            self.currentRowChanged.emit(idx)

    def _idx_at(self, y: float) -> int:
        for i in range(len(self._items)):
            top = self._y_for(i)
            if top <= y <= top + self._row_h:
                return i
        return -1

    def mouseMoveEvent(self, event):
        idx = self._idx_at(event.position().y())
        if idx != self._hover_idx:
            self._hover_idx = idx
            self.setCursor(Qt.PointingHandCursor if idx >= 0 else Qt.ArrowCursor)
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        if self._hover_idx != -1:
            self._hover_idx = -1
            self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            idx = self._idx_at(event.position().y())
            if idx >= 0:
                self.setCurrentRow(idx, animate=True, emit_signal=True)
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Up and self._current > 0:
            self.setCurrentRow(self._current - 1)
            return
        if event.key() == Qt.Key_Down and self._current < len(self._items) - 1:
            self.setCurrentRow(self._current + 1)
            return
        super().keyPressEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        w = float(self.width())

        if 0 <= self._hover_idx < len(self._items) and self._hover_idx != self._current:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255,255,255,110))
            p.drawRoundedRect(QRectF(3, self._y_for(self._hover_idx), w-6, self._row_h), 23, 23)
        liquid_selector(p, w, self._from_y, self._y_for(self._current), self._stretch, self._row_h)
        # 绘制各导航项图标与文字
        for i, (label, icon_name) in enumerate(self._items):
            rr = QRectF(2.0, self._y_for(i), w - 4.0, self._row_h)
            is_sel = i == self._current
            is_hov = i == self._hover_idx
            col = QColor("#28336D" if is_sel else theme.INK if is_hov else theme.INK2)
            ico_r = QRectF(rr.left() + 18.0, rr.center().y() - 9, 18, 18)
            theme.draw_icon(p, icon_name, ico_r, col, pen_w=1.7 if is_sel else 1.5)

            f = theme.make_font(14, QFont.DemiBold if is_sel else QFont.Medium)
            p.setFont(f)
            p.setPen(col)
            p.drawText(QRectF(rr.left() + 49.0, rr.top(), rr.width() - 52.0, rr.height()), Qt.AlignLeft | Qt.AlignVCenter, label)

        p.end()


def _split_value_html(text: str, color: str | None = None) -> str:
    """将 '4689 mAh' / '100%' / '27.4 °C' 拆分为大号粗体数字 + 精致次级单位。"""
    s = (text or "").strip()
    num_fam = theme.num_font_family()
    ui_fam = theme.ui_font_family()
    val_col = color or theme.INK
    m = _SPLIT_NUM_RE.match(s)
    if m and m.group(2):
        num_part, unit_part = m.group(1), m.group(2).strip()
        unit_col = val_col if (color and unit_part == "%") else theme.MUT
        unit_fam = num_fam if unit_part.isascii() else ui_fam
        gap = "&nbsp;" if unit_part != "%" else "<span style='font-size:4px;'>&nbsp;</span>"
        return (
            f"<span style=\"font-family:'{num_fam}';font-size:26px;font-weight:700;color:{val_col};\">"
            f"{escape(num_part)}</span>"
            f"{gap}"
            f"<span style=\"font-family:'{unit_fam}';font-size:12.5px;font-weight:600;color:{unit_col};\">"
            f"{escape(unit_part)}</span>"
        )
    if s in ("—", "不可读", ""):
        return f"<span style=\"font-family:'{ui_fam}';font-size:22px;font-weight:600;color:{theme.MUT};\">{escape(s or '—')}</span>"
    return f"<span style=\"font-family:'{num_fam}';font-size:25px;font-weight:700;color:{val_col};\">{escape(s)}</span>"


class _StatusDot(QWidget):
    """完美正圆发光状态点（避免 QLabel 样式表 margin 挤压成短横线）。"""

    def __init__(self, color: str = theme.MUT, size: int = 12, parent=None):
        super().__init__(parent)
        self._color = QColor(color)
        self.setFixedSize(size, size + 6)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)

    def set_color(self, color: str):
        self._color = QColor(color)
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        cx = self.width() * 0.5
        cy = 7.5
        halo = QColor(self._color)
        halo.setAlpha(58)
        p.setPen(Qt.NoPen)
        p.setBrush(halo)
        p.drawEllipse(QPointF(cx, cy), 5.2, 5.2)
        p.setBrush(self._color)
        p.drawEllipse(QPointF(cx, cy), 3.1, 3.1)
        p.setBrush(QColor(255, 255, 255, 165))
        p.drawEllipse(QPointF(cx - 0.9, cy - 0.9), 1.0, 1.0)
        p.end()


class GlassComboPopup(QWidget):
    """Transparent liquid-glass dropdown shared by all LiquidComboBox widgets."""

    chosen = Signal(int)
    dismissed = Signal()

    MARGIN = 9.0
    PAD = 6.0
    ROW_H = 34.0

    def __init__(self, combo: "LiquidComboBox"):
        super().__init__(combo, Qt.Popup | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.combo = combo
        self._hover = -1
        self._picked = False
        self._count = combo.count()
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        fm = QFontMetrics(theme.make_font(12.2, QFont.Medium))
        text_w = max((fm.horizontalAdvance(combo.itemText(i)) for i in range(self._count)), default=0)
        self._content_w = float(max(combo.width(), max(176, text_w + 54)))
        self._content_h = self.PAD * 2 + max(1, self._count) * self.ROW_H
        self.setFixedSize(int(self._content_w + self.MARGIN * 2), int(self._content_h + self.MARGIN * 2))

    def _content_rect(self) -> QRectF:
        return QRectF(self.MARGIN, self.MARGIN, self._content_w, self._content_h)

    def _row_rect(self, index: int) -> QRectF:
        return QRectF(
            self.MARGIN + self.PAD,
            self.MARGIN + self.PAD + index * self.ROW_H,
            self._content_w - self.PAD * 2,
            self.ROW_H - 2.0,
        )

    def _row_at(self, pos: QPoint) -> int:
        y = pos.y() - (self.MARGIN + self.PAD)
        if y < 0:
            return -1
        idx = int(y // self.ROW_H)
        return idx if 0 <= idx < self._count else -1

    def show_for_combo(self) -> None:
        combo = self.combo
        screen = combo.screen().availableGeometry() if combo.screen() is not None else QApplication.primaryScreen().availableGeometry()
        origin = combo.mapToGlobal(QPoint(0, 0))
        x_content = origin.x()
        if self._content_w > combo.width():
            x_content = origin.x() + combo.width() - self._content_w
        y_content = origin.y() + combo.height() + 5
        if y_content + self._content_h > screen.bottom() - 4:
            y_content = origin.y() - 6 - self._content_h
        x_content = max(screen.left() + 4, min(x_content, screen.right() - self._content_w - 4))
        y_content = max(screen.top() + 4, min(y_content, screen.bottom() - self._content_h - 4))
        self.move(int(x_content - self.MARGIN), int(y_content - self.MARGIN))
        self.show()
        self.raise_()
        self.setFocus(Qt.PopupFocusReason)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        content = self._content_rect()
        path = QPainterPath()
        path.addRoundedRect(content, 16.0, 16.0)

        # Soft cool shadow, kept inside the transparent widget margin.
        p.setPen(Qt.NoPen)
        for spread, dy, alpha in ((6.0, 5.0, 22), (3.6, 3.0, 28), (1.8, 1.5, 26)):
            sp = QPainterPath()
            sp.addRoundedRect(content.adjusted(-spread * 0.35, dy, spread * 0.35, dy + spread * 0.5),
                              16.0 + spread * 0.3, 16.0 + spread * 0.3)
            p.fillPath(sp, QColor(34, 52, 86, alpha))

        # Thick frosted glass body: translucent but hides text underneath.
        body = QLinearGradient(content.topLeft(), content.bottomRight())
        body.setColorAt(0.0, QColor(250, 252, 255, 242))
        body.setColorAt(0.48, QColor(243, 248, 255, 236))
        body.setColorAt(1.0, QColor(232, 241, 255, 240))
        p.fillPath(path, body)

        p.save()
        p.setClipPath(path)
        # Neutral icy/sky refractions (no purple cast).
        halo = QRadialGradient(QPointF(content.left() + content.width() * 0.18, content.top() + 8.0),
                               content.width() * 0.9)
        halo.setColorAt(0.0, QColor(188, 232, 244, 72))
        halo.setColorAt(0.5, QColor(214, 236, 248, 30))
        halo.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillRect(content, halo)
        halo2 = QRadialGradient(QPointF(content.right() - 10.0, content.bottom() - 4.0),
                                content.width() * 0.75)
        halo2.setColorAt(0.0, QColor(214, 228, 248, 46))
        halo2.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillRect(content, halo2)

        # Top convex glass sheen.
        sheen = QLinearGradient(0, content.top(), 0, content.top() + content.height() * 0.48)
        sheen.setColorAt(0.0, QColor(255, 255, 255, 150))
        sheen.setColorAt(0.36, QColor(255, 255, 255, 38))
        sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillRect(content, sheen)

        current = self.combo.currentIndex()
        for i in range(self._count):
            rr = self._row_rect(i)
            is_sel = i == current
            is_hov = i == self._hover
            if is_sel or is_hov:
                rp = QPainterPath()
                rp.addRoundedRect(rr, 10.0, 10.0)
                p.fillPath(rp, QColor(255, 255, 255, 156 if is_sel else 88))
                # No coloured outline ring: selection is shown only by a soft
                # neutral highlight + weight, matching the glass surface.
            f = theme.make_font(12.2, QFont.DemiBold if is_sel else QFont.Medium)
            p.setFont(f)
            p.setPen(QColor(theme.INK))
            text = self.combo.itemText(i)
            text_rect = rr.adjusted(12.0, 0.0, -26.0 if is_sel else -10.0, 0.0)
            p.drawText(
                text_rect,
                Qt.AlignLeft | Qt.AlignVCenter,
                QFontMetrics(f).elidedText(text, Qt.ElideRight, int(text_rect.width())),
            )
            if is_sel:
                theme.draw_icon(
                    p, "check",
                    QRectF(rr.right() - 21.0, rr.center().y() - 6.5, 13.0, 13.0),
                    QColor("#5B6880"), pen_w=1.7,
                )
        p.restore()

        # Frosted rim: subtle cool outer edge + crisp white inner highlight.
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(112, 132, 164, 46), 1.0))
        p.drawRoundedRect(content.adjusted(0.5, 0.5, -0.5, -0.5), 15.5, 15.5)
        p.setPen(QPen(QColor(255, 255, 255, 225), 1.1))
        p.drawRoundedRect(content.adjusted(1.3, 1.3, -1.3, -1.3), 14.7, 14.7)
        p.end()

    def mouseMoveEvent(self, event):
        idx = self._row_at(event.position().toPoint())
        if idx != self._hover:
            self._hover = idx
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        if self._hover != -1:
            self._hover = -1
            self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            idx = self._row_at(event.position().toPoint())
            if idx >= 0:
                self._pick(idx)
                return
            self.close()
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        key = event.key()
        if key == Qt.Key_Escape:
            self.close()
            return
        if key in (Qt.Key_Down, Qt.Key_Up):
            step = 1 if key == Qt.Key_Down else -1
            base = self._hover if self._hover >= 0 else self.combo.currentIndex()
            self._hover = max(0, min(self._count - 1, base + step))
            self.update()
            return
        if key in (Qt.Key_Return, Qt.Key_Enter) and self._hover >= 0:
            self._pick(self._hover)
            return
        super().keyPressEvent(event)

    def _pick(self, idx: int):
        self._picked = True
        self.close()
        self.chosen.emit(idx)

    def hideEvent(self, event):
        super().hideEvent(event)
        if not self._picked:
            self.dismissed.emit()


class LiquidComboBox(QComboBox):
    """与 LiquidButton 同源的 iOS 26 液态玻璃胶囊下拉框（原生矢量箭头）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._popup: GlassComboPopup | None = None
        self._hov = 0.0
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumWidth(108)
        self._hov_anim = QVariantAnimation(self)
        self._hov_anim.setDuration(150)
        self._hov_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._hov_anim.valueChanged.connect(self._on_hov)

    def _on_hov(self, v):
        self._hov = float(v)
        self.update()

    def enterEvent(self, event):
        self._hov_anim.stop()
        self._hov_anim.setStartValue(self._hov)
        self._hov_anim.setEndValue(1.0)
        self._hov_anim.start()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hov_anim.stop()
        self._hov_anim.setStartValue(self._hov)
        self._hov_anim.setEndValue(0.0)
        self._hov_anim.start()
        super().leaveEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        r = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -2.5)
        rad = r.height() * 0.5
        theme.draw_liquid_glass(
            p,
            r,
            radius=rad,
            strength=1.08 + self._hov * 0.14,
            hover=self._hov,
            shadow=True,
            shadow_alpha=0.58 + self._hov * 0.25,
            rim_boost=1.05,
        )
        f = theme.make_font(12.2, QFont.Medium)
        p.setFont(f)
        p.setPen(QColor(theme.INK if self.isEnabled() else theme.MUT))
        txt_r = QRectF(r.left() + 15.0, r.top(), r.width() - 38.0, r.height())
        p.drawText(txt_r, Qt.AlignLeft | Qt.AlignVCenter, QFontMetrics(f).elidedText(self.currentText(), Qt.ElideRight, int(txt_r.width())))

        chev_r = QRectF(r.right() - 22.0, r.center().y() - 5.5, 11.0, 11.0)
        theme.draw_icon(p, "chevron_down", chev_r, theme.INK2 if self.isEnabled() else theme.MUT, pen_w=1.55)
        p.end()

    def showPopup(self):
        if self.count() <= 0 or not self.isEnabled():
            return
        self.hidePopup()
        popup = GlassComboPopup(self)
        popup.chosen.connect(self._on_popup_chosen)
        popup.dismissed.connect(self._on_popup_dismissed)
        self._popup = popup
        popup.show_for_combo()

    def hidePopup(self):
        popup = self._popup
        self._popup = None
        if popup is not None:
            try:
                popup.close()
                popup.deleteLater()
            except RuntimeError:
                pass

    def _on_popup_chosen(self, idx: int):
        popup = self._popup
        self._popup = None
        self.setCurrentIndex(idx)
        self.activated.emit(idx)
        if popup is not None:
            popup.deleteLater()

    def _on_popup_dismissed(self):
        popup = self._popup
        self._popup = None
        if popup is not None:
            popup.deleteLater()


class StatTile(GlassCard):
    """标题 + 右上角微图标 + 拆分大数字 + 说明 的液态玻璃小卡片。"""

    def __init__(self, title: str, parent=None, icon_name: str = "", icon_color: str = theme.ACCENT, compact: bool = False):
        super().__init__(parent, radius=18, strength=1.04)
        self.setObjectName("Card")
        self._num = 0.0
        self._anim = None
        self._target_text: str | None = None
        self._color: str | None = None
        self._progress: float | None = None
        self._progress_color: str = icon_color
        self._icon_badge: IconBadge | None = None

        lay = QVBoxLayout(self)
        if compact:
            lay.setContentsMargins(16, 9, 15, 13)
            lay.setSpacing(2)
            self.setMinimumHeight(88)
        else:
            lay.setContentsMargins(21, 13, 19, 17)
            lay.setSpacing(1)
            self.setMinimumHeight(114)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        self.title = text_label(title, "CardTitle")
        top.addWidget(self.title)
        top.addStretch(1)
        if icon_name:
            self._icon_badge = IconBadge(icon_name, icon_color, 22 if compact else 30)
            top.addWidget(self._icon_badge)
        lay.addLayout(top)

        self.value = QLabel()
        self.value.setObjectName("BigValue")
        self.value.setTextFormat(Qt.RichText)
        self.value.setText(_split_value_html("—"))
        self.value.setMinimumHeight(36)
        self.value.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

        self.sub = text_label("", "Muted")
        self.sub.setWordWrap(True)
        self.sub.setStyleSheet(f"color:{theme.MUT_SOFT};font-size:11.2px;")

        lay.addWidget(self.value)
        lay.addWidget(self.sub)

    def set_progress(self, frac: float | None, color: str | None = None):
        self._progress = None if frac is None else max(0.0, min(1.0, float(frac)))
        if color:
            self._progress_color = color
            if self._icon_badge is not None:
                self._icon_badge.set_color(color)
        self.update()

    def _paint_color(self, color: str | None):
        self._color = color
        if color and self._icon_badge is not None:
            self._icon_badge.set_color(color)

    def set(self, value: str, sub: str = "", color: str | None = None):
        prev = getattr(self, "_anim", None)
        if prev is not None:
            prev.stop()
            prev.deleteLater()
            self._anim = None
        self._num = 0.0
        self._target_text = value
        self._paint_color(color)
        self.value.setText(_split_value_html(value, color))
        self.sub.setText(sub)

    def animate_to(self, target: float, formatter, sub: str = "", color: str | None = None):
        """数字从当前值滚动到目标值；formatter 负责加单位。"""
        self.sub.setText(sub)
        self._paint_color(color)
        prev = getattr(self, "_anim", None)
        if prev is not None:
            prev.stop()
            prev.deleteLater()
        start = float(getattr(self, "_num", 0.0) or 0.0)
        self._num = float(target)
        self._target_text = formatter(float(target))

        anim = QVariantAnimation(self)
        anim.setDuration(520)
        anim.setEasingCurve(QEasingCurve.OutQuart)
        anim.setStartValue(start)
        anim.setEndValue(float(target))
        anim.valueChanged.connect(lambda v: self.value.setText(_split_value_html(formatter(float(v)), color)))
        anim.finished.connect(lambda: self.value.setText(_split_value_html(self._target_text or "", color)))
        anim.start()
        self._anim = anim
        self.pulse_highlight()

    def finish_animation(self):
        prev = getattr(self, "_anim", None)
        if prev is not None:
            prev.stop()
        if self._target_text is not None:
            self.value.setText(_split_value_html(self._target_text, self._color))

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._progress is not None:
            p = QPainter(self)
            p.setRenderHint(QPainter.Antialiasing, True)
            r = self.glass_rect()
            pad_x = 16.0
            bw = max(8.0, r.width() - pad_x * 2.0)
            by = r.bottom() - 4.8
            bh = 2.6
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(88, 106, 152, 28))
            p.drawRoundedRect(QRectF(r.left() + pad_x, by, bw, bh), bh * 0.5, bh * 0.5)
            fw = max(bh, bw * self._progress)
            c = QColor(self._progress_color)
            g = QLinearGradient(r.left() + pad_x, 0, r.left() + pad_x + fw, 0)
            g.setColorAt(0.0, c)
            g.setColorAt(1.0, c.lighter(126))
            p.setBrush(g)
            p.drawRoundedRect(QRectF(r.left() + pad_x, by, fw, bh), bh * 0.5, bh * 0.5)
            p.end()


class Pill(QWidget):
    """自绘液态玻璃状态胶囊，带呼吸光点指示器（无 QGraphicsOpacityEffect 发灰问题）。"""

    def __init__(self, text: str = "", color: str = theme.INK2, parent=None, height: int = 28):
        super().__init__(parent)
        self._text = text
        self._color = color
        self._pulse = 0.0
        self._pulsing = False
        self._pulse_anim: QVariantAnimation | None = None
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self._sync_size()

    def _sync_size(self):
        f = theme.make_font(11.0, QFont.DemiBold, letter_spacing=0.2)
        tw = QFontMetrics(f).horizontalAdvance(self._text)
        self.setFixedWidth(max(58, tw + 34))

    def setText(self, text: str):
        self._text = text
        self._sync_size()
        self.update()

    def text(self) -> str:
        return self._text

    def set_color(self, color: str):
        self._color = color
        self.update()

    def set(self, text: str, color: str):
        self._text = text
        self._color = color
        self.stop_pulse()
        self._sync_size()
        self.update()

    def start_pulse(self):
        """扫描/采集/监控时柔和声呐圆点呼吸动画。"""
        if self._pulse_anim is not None:
            return
        self._pulsing = True
        anim = QVariantAnimation(self)
        anim.setDuration(1150)
        anim.setStartValue(0.0)
        anim.setKeyValueAt(0.5, 1.0)
        anim.setEndValue(0.0)
        anim.setLoopCount(-1)
        anim.setEasingCurve(QEasingCurve.InOutSine)
        anim.valueChanged.connect(lambda v: self._on_pulse(float(v)))
        anim.start()
        self._pulse_anim = anim

    def _on_pulse(self, v: float):
        self._pulse = v
        self.update()

    def stop_pulse(self):
        anim = self._pulse_anim
        if anim is not None:
            anim.stop()
            anim.deleteLater()
            self._pulse_anim = None
        self._pulsing = False
        self._pulse = 0.0
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        r = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -2.0)
        rad = r.height() * 0.5
        c = QColor(self._color)

        theme.draw_liquid_glass(
            p,
            r,
            radius=rad,
            strength=0.95,
            tint=c,
            tint_alpha=24 + int(14 * self._pulse),
            shadow=True,
            shadow_alpha=0.42,
        )
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(c.red(), c.green(), c.blue(), 72), 0.85))
        p.drawRoundedRect(r, rad, rad)

        # 状态圆点 + 呼吸光晕环
        dot_x = r.left() + 12.0
        dot_y = r.center().y()
        p.setPen(Qt.NoPen)
        halo_r = 4.6 + self._pulse * 3.4
        halo_a = int(68 - self._pulse * 36) if self._pulsing else 52
        p.setBrush(QColor(c.red(), c.green(), c.blue(), max(10, halo_a)))
        p.drawEllipse(QPointF(dot_x, dot_y), halo_r, halo_r)
        p.setBrush(c)
        p.drawEllipse(QPointF(dot_x, dot_y), 2.8, 2.8)

        f = theme.make_font(11.0, QFont.DemiBold, letter_spacing=0.2)
        p.setFont(f)
        p.setPen(c)
        p.drawText(QRectF(r.left() + 19.0, r.top(), r.width() - 27.0, r.height()), Qt.AlignCenter, self._text)
        p.end()


class FloatingToast(QWidget):
    """底部居中的悬浮液态玻璃提示胶囊（带滑入/淡出动效）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._msg = ""
        self._error = False
        self._opacity = 0.0
        self._y_offset = 14.0
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.hide()

        self._anim = QVariantAnimation(self)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self._anim.valueChanged.connect(self._on_anim)

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._fade_out)

    def _on_anim(self, v):
        t = float(v)
        self._opacity = t
        self._y_offset = (1.0 - t) * 14.0
        self._reposition()
        self.update()
        if t <= 0.001 and self._anim.endValue() == 0.0:
            self.hide()

    def _reposition(self):
        par = self.parentWidget()
        if par is None:
            return
        x = (par.width() - self.width()) // 2
        y = int(par.height() - self.height() - 22 + self._y_offset)
        self.move(x, y)

    def show_message(self, msg: str, error: bool = False, duration_ms: int = 3400):
        self._msg = msg
        self._error = error
        f = theme.make_font(12.2, QFont.Medium)
        fm = QFontMetrics(f)
        max_w = max(240, (self.parentWidget().width() - 120) if self.parentWidget() else 520)
        display_w = min(max_w, fm.horizontalAdvance(msg) + 58)
        self.setFixedSize(int(display_w), 40)
        self._reposition()
        self.show()
        self.raise_()

        self._hide_timer.stop()
        self._anim.stop()
        self._anim.setDuration(220)
        self._anim.setStartValue(self._opacity)
        self._anim.setEndValue(1.0)
        self._anim.start()
        self._hide_timer.start(duration_ms)

    def _fade_out(self):
        self._anim.stop()
        self._anim.setDuration(280)
        self._anim.setStartValue(self._opacity)
        self._anim.setEndValue(0.0)
        self._anim.start()

    def paintEvent(self, event):
        if self._opacity <= 0.005:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        p.setOpacity(self._opacity)
        r = QRectF(self.rect()).adjusted(4.0, 2.0, -4.0, -5.0)
        rad = r.height() * 0.5
        accent = theme.BAD if self._error else theme.GOOD

        theme.draw_liquid_glass(
            p,
            r,
            radius=rad,
            strength=1.28,
            tint=accent,
            tint_alpha=18,
            shadow=True,
            shadow_alpha=1.15,
            elevated=True,
        )
        ic_r = QRectF(r.left() + 10.0, r.center().y() - 9.0, 18.0, 18.0)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(accent))
        p.drawEllipse(ic_r)
        theme.draw_icon(p, "alert" if self._error else "check", ic_r.adjusted(3.2, 3.2, -3.2, -3.2), "#FFFFFF", pen_w=1.8)

        f = theme.make_font(12.0, QFont.Medium)
        p.setFont(f)
        p.setPen(QColor(theme.INK))
        elided = QFontMetrics(f).elidedText(self._msg, Qt.ElideMiddle, int(r.width() - 48))
        p.drawText(QRectF(r.left() + 34.0, r.top(), r.width() - 46.0, r.height()), Qt.AlignLeft | Qt.AlignVCenter, elided)
        p.end()


# ────────────────────────────── 三个核心功能页面 ──────────────────────────────


def button(text, icon, slot, primary=False, height=40):
    b = LiquidButton(text, icon_name=icon, height=height)
    b.setObjectName("Primary" if primary else "Ghost")
    b.clicked.connect(slot)
    return b


def heading(root, title, subtitle):
    row = QHBoxLayout()
    col = QVBoxLayout()
    col.setSpacing(3)
    col.addWidget(text_label(title, "H1"))
    line = text_label(subtitle, "Muted")
    line.setWordWrap(True)
    col.addWidget(line)
    row.addLayout(col, 1)
    root.addLayout(row)
    return row


def page_layout(page):
    root = QVBoxLayout(page)
    root.setContentsMargins(16, 12, 16, 12)
    root.setSpacing(14)
    return root


def test_guide():
    """The original test instructions, shared by the connected and disconnected home.

    USB 调试与无线调试分别放在两个独立卡片中，避免只按 USB 流程准备导致无线连接找不到入口。
    """
    row = QHBoxLayout()
    row.setSpacing(8)
    cards = (
        ("建议测试条件", "shield", "#149B8C", False, (
            "避免高温、低温和暴晒，电池温度 15–35 °C 更稳",
            "充到 100% 后继续加充 20–40 分钟；刚满电误差偏大，完成后息屏 2 分钟再采集",
        )),
        ("USB 调试", "usb", theme.ACCENT, True, (
            "数据线连接电脑，耐心等几秒",
            "有弹窗选「传输文件」，无弹窗忽略",
            "设置 → 关于手机，连点版本号 7 次",
            "打开「USB 调试」，有弹窗点允许",
            "完成全部步骤后，息屏 2 分钟再采集",
        )),
        ("无线调试", "wifi", theme.ACCENT_2, True, (
            "手机与电脑连同一 Wi-Fi（需 Android 11+）",
            "设置 → 开发者选项，打开「无线调试」",
            "电脑点左侧「无线调试」，用二维码或配对码配对",
            "手机扫码，或在电脑输入手机显示的六位配对码",
            "配对后选择设备连接；完成后息屏 2 分钟采集",
        )),
    )
    for title, icon, accent, numbered, items in cards:
        card = make_card(radius=19, strength=.78)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(15, 3, 15, 4)
        layout.setSpacing(0)
        layout.addLayout(make_section_header(title, icon, accent))
        for index, item in enumerate(items, 1):
            item_row = QHBoxLayout()
            item_row.setSpacing(6)
            marker = text_label(str(index) if numbered else "•")
            marker.setFixedSize(16, 16)
            marker.setAlignment(Qt.AlignCenter)
            marker.setStyleSheet(
                f"font-size:11px;font-weight:700;color:{accent};"
                "border-radius:8px;background:rgba(255,255,255,0.38);"
            )
            item_row.addWidget(marker, 0, Qt.AlignTop)
            label = text_label(item, "Dim")
            label.setWordWrap(True)
            label.setStyleSheet("font-size:10.8px;")
            item_row.addWidget(label, 1)
            layout.addLayout(item_row)
        if numbered:
            foot = text_label("（详细步骤见程序目录下「使用说明.txt」）", "Muted")
            foot.setWordWrap(True)
            foot.setStyleSheet("font-size:9.6px;")
            layout.addWidget(foot)
        layout.addStretch()
        row.addWidget(card, 1)
    return row


class ConnectPage(QWidget):
    def __init__(self, win):
        super().__init__()
        root = page_layout(self)
        top = heading(root, "电池概览", "连接 Android 手机，查看电池健康度、容量与充放电数据。")
        self.status = Pill("正在检测", theme.ACCENT, height=31)
        top.addWidget(self.status)
        hero = DeepGlass()
        hero.setMinimumHeight(272)
        layout = QHBoxLayout(hero)
        layout.setContentsMargins(36, 15, 16, 20)
        text = QVBoxLayout()
        text.setSpacing(12)
        text.addStretch()
        tag = text_label("ANDROID    /    USB   +   WI-FI")
        tag.setStyleSheet("font-size:12px;font-weight:700;letter-spacing:1.3px;color:#515BCA;")
        text.addWidget(tag)
        self.head = text_label("连接你的手机")
        self.head.setStyleSheet("color:#151F37;font-size:30px;font-weight:700;")
        text.addWidget(self.head)
        self.info = text_label("用数据线连接并允许 USB 调试，或点击左侧「无线调试」扫码/配对码连接。")
        self.info.setWordWrap(True)
        self.info.setStyleSheet("font-size:14px;color:#44526F;")
        text.addWidget(self.info)
        text.addSpacing(9)
        buttons = QHBoxLayout()
        buttons.setSpacing(9)
        self.refresh = button("刷新设备", "refresh", win.scan_devices, True, 44)
        self.refresh.setMinimumWidth(124)
        buttons.addWidget(self.refresh)
        self.preview = button("体验演示", "spark", win.start_demo, height=44)
        self.preview.setMinimumWidth(118)
        buttons.addWidget(self.preview)
        buttons.addStretch()
        text.addLayout(buttons)
        text.addStretch()
        layout.addLayout(text, 6)
        layout.addWidget(PhoneArt(), 5)
        root.addWidget(hero, 3)
        root.addLayout(test_guide(), 1)
        bottom = QHBoxLayout()
        bottom.addWidget(IconBadge("info", theme.ACCENT, 20))
        note = text_label("只读采集，数据保存在本机。不同厂商开放的电池字段可能不同。", "Muted")
        note.setWordWrap(True)
        bottom.addWidget(note, 1)
        bottom.addWidget(button("连接诊断", "gauge", lambda: win.nav.setCurrentRow(4), height=36))
        root.addLayout(bottom)


def history_soh_value(row):
    raw = row.get("health_typical")
    if raw is None or str(raw).strip() == "":
        raw = row.get("health_pct")
    return raw


def history_row_is_full(row) -> bool:
    """历史记录是否达到满充（电量 100%）。未满充读数只作参考，不进入趋势曲线。"""
    pct = charge.to_number(row.get("level_pct"))
    return pct is not None and pct >= 99.95


def history_points(rows, key):
    # 曲线只使用满充（100%）记录：未满充读数受充电状态影响，不参与趋势对比。
    full_rows = [row for row in rows if history_row_is_full(row)]
    points = []
    for row in full_rows[-60:]:
        raw = history_soh_value(row) if key == "health_soh" else row.get(key)
        value = charge.to_number(raw)
        points.append((str(row.get("collected_at") or "")[5:10], value if value is not None and abs(value) <= 1e6 else None))
    return points


def history_card(rows, chart, key, label, unit):
    pts = history_points(rows, key)
    chart.set_series([{"name": label, "color": theme.ACCENT, "points": pts}], unit, label)


class DashboardPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        root = QVBoxLayout(self)
        root.setContentsMargins(15, 6, 16, 7)
        root.setSpacing(4)
        head = QHBoxLayout()
        head.setSpacing(7)
        col = QVBoxLayout()
        col.setSpacing(2)
        self.title = text_label("", "H1")
        self.subtitle = text_label("", "Muted")
        for field in (self.title, self.subtitle):
            field.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            col.addWidget(field)
        head.addLayout(col, 1)
        self.pill_conn = Pill("已连接", theme.GOOD, height=30)
        head.addWidget(self.pill_conn)
        self.btn_scan = button("刷新设备", "refresh", win.scan_devices, height=35)
        self.btn_scan.setToolTip("重新检测设备  F5")
        self.btn_collect = button("重新采集", "bolt", win.refresh, True, height=35)
        self.btn_collect.setToolTip(charge.RETEST_GUIDANCE)
        self.btn_export = LiquidButton("导出", icon_name="export", chevron=True, height=35)
        self.btn_export.clicked.connect(self._show_export_menu)
        for b in (self.btn_scan, self.btn_export, self.btn_collect):
            head.addWidget(b)
        root.addLayout(head)
        root.addWidget(make_rule())
        self.warn = WarnGlassBanner()
        warn_layout = QHBoxLayout(self.warn)
        warn_layout.setContentsMargins(17, 7, 12, 9)
        warn_layout.addWidget(IconBadge("alert", theme.WARN_DEEP, 24))
        self.warn_text = text_label("", "WarnText")
        self.warn_text.setTextFormat(Qt.RichText)
        self.warn_text.setWordWrap(True)
        warn_layout.addWidget(self.warn_text, 1)
        self.basis_button = button("填写基准", "settings", win.edit_capacity, height=34)
        warn_layout.addWidget(self.basis_button)
        self.measure_button = button("充电测容", "bolt", lambda: win.nav.setCurrentRow(2), height=34)
        warn_layout.addWidget(self.measure_button)
        self.warn.hide()
        root.addWidget(self.warn)
        mid = QHBoxLayout()
        mid.setSpacing(8)
        gauge_card = DeepGlass()
        gl = QVBoxLayout(gauge_card)
        gl.setContentsMargins(10, 9, 10, 11)
        gl.setSpacing(0)
        g_title = text_label("健康度评估")
        g_title.setStyleSheet("color:#202E49;font-size:16px;font-weight:600;")
        gl.addWidget(g_title, 0, Qt.AlignHCenter)
        self.gauge = HealthDial()
        self.gauge.setMinimumSize(155, 144)
        self.gauge.setMaximumHeight(190)
        gl.addWidget(self.gauge, 1)
        self.gauge_note = text_label("")
        self.gauge_note.setStyleSheet("color:#454D70;font-size:12px;")
        gl.addWidget(self.gauge_note, 0, Qt.AlignHCenter)
        mid.addWidget(gauge_card, 10)
        grid = QGridLayout()
        grid.setSpacing(6)
        self.tile_full = StatTile("满充容量 FCC", icon_name="battery", icon_color=theme.ACCENT)
        self.tile_cycles = StatTile("循环次数", icon_name="cycles", icon_color=theme.ACCENT_2)
        self.tile_level = StatTile("荷电状态 SOC", icon_name="bolt", icon_color=theme.GOOD)
        self.tile_temp = StatTile("电池温度", icon_name="temp", icon_color="#C87616")
        for i, tile in enumerate((self.tile_full, self.tile_cycles, self.tile_level, self.tile_temp)):
            tile.setMinimumHeight(92)
            tile.layout().setContentsMargins(16, 10, 14, 11)
            tile.layout().setSpacing(3)
            grid.addWidget(tile, i//2, i%2)
        for i in (0, 1):
            grid.setRowStretch(i, 1)
            grid.setColumnStretch(i, 1)
        metrics = QVBoxLayout()
        metrics.setSpacing(5)
        metrics.addLayout(grid, 1)
        mid.addLayout(metrics, 19)
        root.addLayout(mid)

        strip = make_card(radius=14, strength=.82)
        line = QHBoxLayout(strip)
        line.setContentsMargins(11, 5, 11, 7)
        self.details = []
        for label in ("额定容量", "典型容量", "额定健康度", "典型健康度", "厂商健康度"):
            group = QVBoxLayout()
            group.setSpacing(0)
            heading_label = text_label(label, "Muted")
            heading_label.setStyleSheet("font-size:10.4px;")
            group.addWidget(heading_label)
            val = text_label("", "H2")
            val.setStyleSheet("font-size:13px;")
            val.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            group.addWidget(val)
            line.addLayout(group, 1)
            self.details.append(val)
        metrics.addWidget(strip)

        info = make_card(radius=19, strength=.81)
        notes_layout = QVBoxLayout(info)
        notes_layout.setContentsMargins(17, 6, 17, 8)
        notes_layout.setSpacing(2)
        notes_layout.addLayout(make_section_header("说明", "info"))
        self.notes = AutoHeightLabel()
        self.notes.setObjectName("Dim")
        self.notes.setStyleSheet("font-size:11.8px;")
        notes_layout.addWidget(self.notes)
        root.addWidget(info)

        legend = make_card(radius=20, strength=.79, elevated=True)
        rating_layout = QVBoxLayout(legend)
        rating_layout.setContentsMargins(16, 7, 16, 10)
        rating_layout.setSpacing(2)
        self.pill_grade = Pill("待采集", theme.MUT, height=24)
        rating_layout.addLayout(make_section_header("评级参考", "scale", theme.GOOD, trailing=self.pill_grade))
        self.rating = RatingBar()
        rating_layout.addWidget(self.rating)
        rating_layout.addWidget(make_rule())
        rating_note = text_label(
            "若读数准确，低于 80% 时，续航会明显缩短，充电速度变慢，高负载下更容易降频、卡顿，低电量下也可能直接关机，建议考虑更换电池。",
            "Muted"
        )
        rating_note.setWordWrap(True)
        rating_note.setStyleSheet("font-size:11.2px;")
        rating_layout.addWidget(rating_note)
        root.addWidget(legend)
        root.addLayout(test_guide())
        root.addStretch()

    def update_report(self, rep):
        ctx = report_mod._extract_report_ctx(rep)
        dev = ctx["dev"]
        self.title.setText(ctx["title"][:20])
        self.title.setToolTip(ctx["title"])
        stamp = str(rep.get("collected_at") or "").replace("T", " ")
        self.subtitle.setText(
            f"{dev.get('model') or '未知机型'}   ·   Android {dev.get('android') or '?'} (API {dev.get('sdk') or '?'})   ·   {stamp}"
        )
        self.subtitle.setToolTip(ctx["meta"])
        self.btn_scan.setVisible(not self.win.demo)
        self.btn_collect.setText("回放演示" if self.win.demo else "重新采集")
        self.pill_conn.set("演示数据" if self.win.demo else "系统模拟" if rep.get("simulated") else "已连接",
                           theme.ACCENT_2 if self.win.demo else theme.GOOD)
        gauge_muted = not bool(rep.get("is_full"))
        gauge_danger = (not gauge_muted) and ctx["base"] is not None and ctx["base"] < 80.0
        self.gauge.set_value(ctx["base"], ctx["base_label"], ctx["gauge_sub"],
                             danger=gauge_danger, muted=gauge_muted)
        badge = ctx["verdict"]
        if not ctx["test_conditions_confirmed"] and not rep.get("simulated") and not ctx["grade_allowed"]:
            badge = "参考 · 不评级" if ctx["is_full"] else "未满充 · 不评级" if rep.get("level_pct") is not None else "不评级"
        self.pill_grade.set(badge, ctx["hcolor"])
        self.rating.set_value(ctx["rating_pct"], rated=ctx["grade_allowed"])
        src = SOURCE_LABEL.get(rep.get("capacity_source"), "不可用")
        self.gauge_note.setText(f"满充容量来源  ·  {src}")
        self.warn_text.setText(
            f'<b style="color:{theme.WARN_DEEP}">{escape(ctx["warn_title"])}</b>　{escape(ctx["warn_body"])}'
        )
        self.basis_button.setVisible(ctx["missing_basis"] and not self.win.demo)
        self.measure_button.setVisible(not ctx["missing_basis"] and not rep.get("simulated")
                                       and (not rep.get("system_soh") or not rep.get("charge_full_mah")))
        self.warn.setVisible(bool(ctx["warn_title"]))
        lvl, temp = rep.get("level_pct"), rep.get("temp_c")
        self.tile_level.set_progress(None if lvl is None else lvl/100, theme.GOOD if (lvl or 0) >= 20 else theme.WARN)
        volt = rep.get("voltage_v")
        for tile, v, fmt, sub, col in (
            (self.tile_full, rep.get("charge_full_mah") or rep.get("predicted_fcc"), "{:.0f} mAh", "预测值" if ctx["predicted"] else src, None),
            (self.tile_cycles, rep.get("cycles"), "{:.0f} 次", rep.get("cycles_source") or "设备未提供", None),
            (self.tile_level, lvl, "{:.0f}%", rep.get("status_text") or "—", theme.GOOD if (lvl or 0) >= 20 else theme.WARN),
            (self.tile_temp, temp, "{:.1f} °C", f"端电压  {volt:.3f} V" if volt else "端电压不可读", theme.BAD if (temp or 0) >= 45 else None),
        ):
            if v is not None:
                tile.animate_to(v, fmt.format, sub, col)
            else:
                tile.set("—", sub)
        for label, key in zip(self.details, ("rated_mah","typical_mah","health_pct","health_typical","system_soh")):
            v = rep.get(key)
            txt = "—" if v is None else f"{v:.0f} mAh" if key.endswith("mah") else f"{v:.1f}%"
            label.setText(txt)
            label.setToolTip((rep.get("sources") or {}).get(key) or txt)
        notes = list(rep.get("errors") or []) + list(rep.get("notes") or [])
        if ctx["advice"]:
            notes.insert(0, ctx["advice"])
        if not notes:
            notes.append("本次采集没有需要说明的异常。")
        limit_note = "部分 Android 版本或厂商会限制电池节点，未开放的字段将留空。"
        if limit_note not in notes:
            notes.append(limit_note)
        self.notes.setText("".join(
            f'<div style="margin:0 0 4px 0"><span style="color:{theme.ACCENT}">●</span>　{escape(str(note))}</div>'
            for note in notes
        ))

    def _show_export_menu(self):
        menu = ExportMenu(self.win)
        menu.adjustSize()
        pos = self.btn_export.mapToGlobal(QPoint(0, self.btn_export.height() + 4))
        screen = self.window().screen().availableGeometry()
        x = pos.x() + self.btn_export.width() - menu.width() + 8
        y = pos.y() - 4
        x = max(screen.left() + 8, min(x, screen.right() - menu.width() - 8))
        y = max(screen.top() + 8, min(y, screen.bottom() - menu.height() - 8))
        menu.move(x, y)
        menu.btn_png.clicked.connect(lambda: (menu.close(), self.win.export_png()))
        menu.btn_pdf.clicked.connect(lambda: (menu.close(), self.win.export_pdf()))
        menu.popup_animated()


class HistoryPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.rows = []
        root = page_layout(self)
        header = heading(root, "历史记录", "仅显示当前连接手机的历史记录。同型号不同手机按序列号尾号区分，曲线不再混合；未充到 100% 的记录置信度低、标记“置信度低”，仅保留在列表、不参与趋势曲线；未连接设备时不显示记录。")
        self._groups: dict[str, dict] = {}
        self.models = LiquidComboBox()
        self.models.setFixedSize(204, 39)
        self.models.currentIndexChanged.connect(self.render_rows)
        header.addWidget(self.models)
        self.export = button("导出全部 CSV", "export", win.export_csv, True)
        header.addWidget(self.export)
        card = make_card()
        lay = QVBoxLayout(card)
        lay.setContentsMargins(18, 12, 18, 12)
        top = QHBoxLayout()
        self.info = text_label("", "Dim")
        top.addWidget(self.info, 1)
        self.field = LiquidComboBox()
        self.field.setFixedSize(164, 38)
        for item in (("电池温度", "temp_c", " °C"), ("电量", "level_pct", "%"),
                     ("循环次数", "cycles", " 次"), ("电池健康度", "health_soh", "%")):
            self.field.addItem(item[0], item)
        self.field.setCurrentIndex(3)  # 默认先看测出的电池健康度趋势
        self.field.setToolTip("曲线只纳入满充（100%）记录；置信度低（未满充）记录仅在列表标记“置信度低”，不进入曲线。电池健康度优先典型口径，无则回退额定口径。")
        self.field.currentIndexChanged.connect(self.draw)
        top.addWidget(self.field)
        lay.addLayout(top)
        self.chart = LineChart()
        self.chart.setMinimumHeight(174)
        lay.addWidget(self.chart)
        root.addWidget(card, 4)
        second = make_card()
        area = QVBoxLayout(second)
        area.setContentsMargins(12, 8, 12, 14)
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["采集时间", "电量", "温度", "满充容量", "循环次数", "健康度", "置信度"])
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(38)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.Stretch)
        hdr.setSectionResizeMode(0, QHeaderView.Fixed)
        self.table.setColumnWidth(0, 150)
        self.table.setMinimumHeight(176)
        area.addWidget(self.table)
        root.addWidget(second, 5)

    def _build_groups(self, rows):
        groups: dict[str, dict] = {}
        for row in rows:
            model = str(row.get("model") or "").strip()
            if self.win.demo:
                key = "demo"
                label = f"演示数据 · {model or '未知机型'}"
            else:
                ident = str(row.get("_device_id") or "").strip()
                if not ident:
                    # 旧版历史没有序列号：仍保留在 CSV / 导出里，但不在设备列表里制造噪音。
                    continue
                tail = str(row.get("_serial_tail") or "").strip()
                key = f"dev:{ident}"
                label = f"{model or '未知机型'} · 尾号 {tail or '—'}"
            if key not in groups:
                groups[key] = {"key": key, "label": label, "rows": []}
            groups[key]["rows"].append(row)
        return sorted(groups.values(), key=lambda g: g["label"])

    def _current_history_key(self) -> str:
        if self.win.demo:
            return "demo"
        if not self.win.serial:
            return ""
        latest = self.win.latest or {}
        dev = latest.get("device") or {}
        if dev.get("serial") != self.win.serial:
            dev = {}
        ident = charge.device_identity(
            self.win.current_model(), dev.get("history_serial") or self.win.serial)
        return f"dev:{ident['id']}" if ident else ""

    def refresh(self):
        self.export.setDisabled(self.win.demo)
        self.export.setToolTip("演示模式不访问真实历史" if self.win.demo else "导出全部本地记录（20 列 CSV）")
        self._all = self.win.history()
        ordered = self._build_groups(self._all)
        wanted = self._current_history_key()
        # 只保留并显示当前连接手机所属的那一组；未连接或当前手机无记录时下拉为空并隐藏。
        ordered = [g for g in ordered if g["key"] == wanted] if wanted else []
        self._groups = {g["key"]: g for g in ordered}
        self.models.blockSignals(True)
        self.models.clear()
        for group in ordered:
            self.models.addItem(group["label"], group["key"])
        self.models.setVisible(bool(ordered))
        if ordered:
            self.models.setCurrentIndex(0)
        self.models.blockSignals(False)
        self.render_rows()

    def render_rows(self):
        group = self._groups.get(self.models.currentData())
        self.rows = list(group["rows"]) if group else []
        if self.win.demo:
            label = group["label"] if group else "暂无设备历史记录"
        elif not self.win.serial:
            label = "未连接设备 · 连接手机后仅显示当前手机的历史记录"
        elif group is None:
            model = self.win.current_model()
            label = f"暂无设备历史记录 · 当前设备{f'（{model}）' if model else ''}采集一次后会显示在这里"
        else:
            label = group["label"]
        full_count = sum(1 for row in self.rows if history_row_is_full(row))
        suffix = (
            f"  ·  共 {len(self.rows)} 条（满充 {full_count} 条参与曲线）"
            "  ·  曲线只使用满充（100%）记录，未满充记录标记“置信度低”、不参与曲线"
            "  ·  图表最近 60 条，列表最近 500 条"
        ) if self.rows else ""
        self.info.setText(f"{label}{suffix}")
        self.info.setToolTip(label)
        self.info.setWordWrap(True)
        self.table.setRowCount(min(500, len(self.rows)))
        for i, row in enumerate(reversed(self.rows[-500:])):
            is_full = history_row_is_full(row)
            for j, key in enumerate(("collected_at", "level_pct", "temp_c", "charge_full_mah", "cycles", "health_soh")):
                val = history_soh_value(row) if key == "health_soh" else (row.get(key) or "")
                if j == 0:
                    txt = str(val).replace("T", " ")[:19]
                else:
                    n = charge.to_number(val)
                    units = ("", "%", " °C", " mAh", "", "%")
                    txt = "—" if n is None else f"{n:g}{units[j]}"
                    if key == "health_soh" and not is_full and n is not None:
                        txt = f"{n:g}%（参考）"
                cell = QTableWidgetItem(txt)
                cell.setTextAlignment(Qt.AlignCenter)
                if key == "health_soh" and not is_full and n is None:
                    cell.setToolTip("置信度低记录（未满充），本次没有有效健康度读数")
                self.table.setItem(i, j, cell)
            status = QTableWidgetItem("置信度高" if is_full else "置信度低")
            status.setTextAlignment(Qt.AlignCenter)
            status.setForeground(QBrush(QColor(theme.GOOD if is_full else theme.WARN_DEEP)))
            if not is_full:
                status.setToolTip("未充到 100%：置信度低，仅保留在列表，不参与趋势曲线" if not is_full else "已充到 100%：置信度高，参与趋势曲线")
            self.table.setItem(i, 6, status)
        self.draw()

    def draw(self):
        name, key, unit = self.field.currentData()
        history_card(self.rows, self.chart, key, name, unit)


class DiagnosticsPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        root = page_layout(self)
        header = heading(root, "读取诊断", "查看每项数据的实际来源，以及系统允许访问的电池节点。USB 调试与无线调试采集同一套只读数据，任一连接方式均可查看。")
        header.addWidget(button("返回概览", "overview", lambda: win.nav.setCurrentRow(0)))
        first = make_card()
        lay = QVBoxLayout(first)
        lay.setContentsMargins(22,17,22,20)
        lay.setSpacing(10)
        self.summary = text_label("", "H2")
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)
        self.reason = text_label("", "Dim")
        self.reason.setWordWrap(True)
        lay.addWidget(self.reason)
        self.access = text_label("", "Muted")
        self.access.setWordWrap(True)
        lay.addWidget(self.access)
        root.addWidget(first)
        second = make_card()
        fields = QGridLayout(second)
        fields.setContentsMargins(24,18,24,22)
        fields.setVerticalSpacing(10)
        for j, caption in enumerate(("电池指标","本次读数","读取来源")):
            fields.addWidget(text_label(caption,"CardTitle"), 0,j)
        self.readings = {}
        for i, (key,title,unit) in enumerate((
            ("level_pct","电量","%"),("temp_c","温度"," °C"),("voltage_v","端电压"," V"),
            ("current_a","电流"," A"),("power_w","功率"," W"),("cycles","循环次数"," 次"),
            ("charge_counter_mah","剩余电量"," mAh"),("charge_full_mah","满充容量"," mAh"),
            ("system_soh","厂商健康度","%"),("rated_mah","额定容量"," mAh"),("typical_mah","典型容量"," mAh"),
        ),1):
            val, source = text_label("—","Dim"), text_label("—","Muted")
            source.setWordWrap(True)
            self.readings[key] = (val,source,unit)
            for j, item in enumerate((text_label(title,"Dim"),val,source)):
                fields.addWidget(item,i,j)
        for j,n in enumerate((2,2,4)):
            fields.setColumnStretch(j,n)
        root.addWidget(second, 1)
        third = make_card()
        more = QVBoxLayout(third)
        more.setContentsMargins(22,15,22,21)
        more.addLayout(make_section_header("诊断说明", "book"))
        self.notes = text_label("", "Dim")
        self.notes.setWordWrap(True)
        self.notes.setTextInteractionFlags(Qt.TextSelectableByMouse)
        more.addWidget(self.notes)
        root.addWidget(third)
        self.fields = second

    def refresh(self):
        rep = self.win.latest or {}
        states = {"readable":"可读", "partial":"部分受限", "denied":"权限受限", "empty":"无数据", "unreadable":"不可读"}
        nodes = "    ·    ".join(f"{k}  {states.get(v,v)}" for k,v in (rep.get("sysfs_status") or {}).items())
        self.fields.setVisible(bool(rep))
        self.access.setText(nodes or "尚无内核节点信息")
        if self.win.demo:
            self.summary.setText("演示数据")
            self.reason.setText("以下数据展示可能的读取路径，不代表当前手机的权限。")
        elif rep:
            self.summary.setText("系统模拟数据" if rep.get("simulated") else "已完成采集")
            self.reason.setText(self.win.scan_error or "只读 ADB 已授权（USB 调试或无线调试）。未开放的字段将留空。")
        elif self.win.serial:
            self.summary.setText("等待采集")
            self.reason.setText(self.win.scan_error or "设备已连接，请先在电池概览完成一次采集，再查看读取诊断。")
        else:
            self.summary.setText("等待连接")
            self.reason.setText(self.win.scan_error or "请用 USB 数据线连接并允许 USB 调试，或点击左侧「无线调试」扫码/配对码连接（同一 Wi-Fi，Android 11 及以上）。")
        for key,(label,source,unit) in self.readings.items():
            v = rep.get(key)
            label.setText(f"{v:g}{unit}" if v is not None else "—")
            source.setText((rep.get("sources") or {}).get(key) or "未提供" if v is not None else "无有效数据")
        notes = (rep.get("errors") or []) + (rep.get("notes") or [])
        if not rep:
            notes += [
                "USB 调试：使用支持数据传输的数据线直连电脑，解锁手机并在弹窗中允许 USB 调试；若设备管理器显示驱动异常，请从手机厂商获取 USB 驱动。",
                "无线调试（Android 11 及以上）：手机与电脑连同一 Wi-Fi，在开发者选项打开「无线调试」，点左侧「无线调试」扫码或用配对码配对后连接；无法发现时请检查路由器设备隔离，或手动填写手机上的 IP:端口（重新开启后端口可能变化）。",
                "如已授权但设备离线：USB 请重新插拔数据线，无线请重新打开无线调试或重新连接，再按 F5 刷新设备。",
            ]
        notes.append("部分 Android 版本或厂商会限制电池节点。Windows 管理员权限无法改变手机端读取权限。")
        self.notes.setText("\n\n".join(notes))



class MonitorPage(QWidget):
    MAX_POINTS = 90
    MAX_EXPORT_POINTS = 3600

    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self.samples: deque = deque(maxlen=self.MAX_POINTS)
        self._export_samples = deque(maxlen=self.MAX_EXPORT_POINTS)
        self._interval = 1
        self._power_estimated = False
        self.worker: MonitorWorker | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 12, 22, 14)
        root.setSpacing(12)

        head = QHBoxLayout()
        head.setContentsMargins(4, 2, 4, 2)
        head.setSpacing(10)
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        tcol.addWidget(text_label("实时监控", "H1"))
        self.sub_h = text_label("电池端功率 = |电流| × 端电压；在「设置 → 容量基准」选择单电芯或串联双电芯，非充电器输入功率。", "Muted")
        tcol.addWidget(self.sub_h)
        self.sub_h.setWordWrap(True)
        head.addLayout(tcol, 1)

        self.status = Pill("未运行", theme.MUT, height=30)
        head.addWidget(self.status, 0, Qt.AlignVCenter)

        self.combo_interval = LiquidComboBox()
        for sec in (1, 2, 3, 5):
            self.combo_interval.addItem(f"每 {sec} 秒", sec)
        self.combo_interval.setCurrentIndex(0)
        self.combo_interval.setFixedSize(108, 36)
        head.addWidget(self.combo_interval, 0, Qt.AlignVCenter)

        self.btn_export = LiquidButton("导出曲线", icon_name="image", height=35)
        self.btn_export.setObjectName("Ghost")
        self.btn_export.setMinimumWidth(98)
        self.btn_export.setToolTip("导出高清 PNG 图表（功率曲线 + 电量时间曲线，含会话摘要）")
        self.btn_export.clicked.connect(self.export_curves_png)
        head.addWidget(self.btn_export, 0, Qt.AlignVCenter)

        self.btn_toggle = LiquidButton("启动监控", icon_name="bolt", height=36)
        self.btn_toggle.setObjectName("Primary")
        self.btn_toggle.setMinimumWidth(112)
        self.btn_toggle.clicked.connect(self.toggle)
        head.addWidget(self.btn_toggle, 0, Qt.AlignVCenter)

        root.addLayout(head)
        root.addWidget(make_rule())

        tiles = QHBoxLayout()
        tiles.setSpacing(8)
        self.t_level = StatTile("SOC", icon_name="battery", icon_color=theme.GOOD, compact=True)
        self.t_current = StatTile("电流", icon_name="current", icon_color=theme.ACCENT_2, compact=True)
        self.t_power = StatTile("功率", icon_name="bolt", icon_color=theme.ACCENT, compact=True)
        self.t_temp = StatTile("温度", icon_name="temp", icon_color=theme.WARN, compact=True)
        self.t_volt = StatTile("端电压", icon_name="volt", icon_color="#149B8C", compact=True)
        for t in (self.t_level, self.t_current, self.t_power, self.t_temp, self.t_volt):
            tiles.addWidget(t, 1)
        root.addLayout(tiles)

        # 会话摘要条：时段 / 时长 / 电量变化 / 能量变化（与导出 PNG 同步）
        summary_card = make_card(radius=15, strength=.82)
        sum_l = QHBoxLayout(summary_card)
        sum_l.setContentsMargins(16, 6, 16, 8)
        sum_l.setSpacing(26)
        self.sum_range = text_label("—", "Dim")
        self.sum_dur = text_label("—", "Dim")
        self.sum_delta = text_label("—", "Dim")
        self.sum_energy = text_label("—", "Dim")
        self.sum_range.setToolTip("监测时段（起止日期与时间）")
        self.sum_dur.setToolTip("本次监测持续时间")
        self.sum_delta.setToolTip("电量范围：首次采样 → 末次采样，以及首末变化量")
        self.sum_energy.setToolTip("能量变化：电池端功率对时间积分估算")
        sum_l.addWidget(self.sum_range, 0)
        sum_l.addWidget(self.sum_dur, 0)
        sum_l.addWidget(self.sum_delta, 0)
        sum_l.addWidget(self.sum_energy, 0)
        sum_l.addStretch(1)
        root.addWidget(summary_card)
        self._render_summary()

        charts_row = QHBoxLayout()
        charts_row.setSpacing(10)

        c1 = make_card(radius=22, strength=1.06, elevated=True)
        l1 = QVBoxLayout(c1)
        l1.setContentsMargins(14, 12, 14, 12)
        self.chart_power = LineChart()
        l1.addWidget(self.chart_power)
        charts_row.addWidget(c1, 1)

        c2 = make_card(radius=22, strength=1.06, elevated=True)
        l2 = QVBoxLayout(c2)
        l2.setContentsMargins(14, 12, 14, 12)
        self.chart_soc = LineChart()
        l2.addWidget(self.chart_soc)
        charts_row.addWidget(c2, 1)

        root.addLayout(charts_row, 1)

        hint_card = make_card(radius=14, strength=0.82)
        hl = QHBoxLayout(hint_card)
        hl.setContentsMargins(16, 8, 16, 10)
        hl.setSpacing(8)
        hl.addWidget(IconBadge("info", theme.MUT, 18))
        self.hint = text_label("连接设备后启动监控，面板按设定周期采样；采样后可点击「导出曲线」保存高清 PNG。", "Muted")
        self.hint.setWordWrap(True)
        hl.addWidget(self.hint, 1)
        root.addWidget(hint_card)

    def toggle(self):
        if self.worker and self.worker.isRunning():
            self.stop()
        else:
            self.start()

    def start(self):
        if self.win.demo:
            self.replay_reveal()
            return
        if self.win.page_measure.worker:
            self.win.toast("请先结束充电测容。", True)
            return
        if self.win._scanning or self.worker is not None:
            return
        if not self.win.adb_exe or not self.win.serial:
            self.win.toast("请先通过 USB 或无线调试连接手机。", error=True)
            return
        if self.win.cells_setting() not in (1, 2):
            self.win.toast("请先勾选单电芯或串联双电芯（只影响监控功率），再启动实时监控。", error=True)
            self.win.edit_capacity()
            return
        self.reset_samples()
        interval = self._interval = self.combo_interval.currentData() or 2
        self.combo_interval.setEnabled(False)
        cells = self.win.current_cells()
        if cells == 2:
            self.sub_h.setText("电池端功率 = |电流| × 单节端电压 × 2（已选串联双电芯），非充电器输入功率。")
        else:
            self.sub_h.setText("电池端功率 = |电流| × 端电压（当前按单电芯），可在「设置 → 容量基准」改选电芯类型。")
        self.worker = MonitorWorker(self.win.adb_exe, self.win.serial, interval, *self.win.overrides(),
                                    cells=cells, server_port=self.win.server_port)
        self.worker.sample.connect(self.on_sample)
        self.worker.failed.connect(self.on_failed)
        self.worker.finished.connect(self._stopped)
        self.worker.start()

        self.btn_toggle.setText("停止")
        self.btn_toggle.set_icon_name("close")
        self.btn_toggle.setObjectName("Ghost")
        self.btn_toggle.setStyleSheet("")
        self.btn_toggle.update()
        self.status.set("采集中", theme.GOOD)
        self.status.start_pulse()
        self.hint.setText("按设定周期采样中，请保持设备连接。停止后数据不写入历史。")

    def reset_samples(self):
        self.samples.clear()
        self._export_samples.clear()
        self._power_estimated = False
        self._render_tiles({})
        self._render_charts()
        self._render_summary()
        self.status.set("未运行", theme.MUT)
        self.combo_interval.setEnabled(True)
        self.btn_toggle.setText("启动监控")
        self.hint.setText("连接设备后启动监控，每次会话最多保留最近 3600 个样本。")

    def active(self) -> bool:
        """实时监控线程仍在采集。已请求停止但尚未退出的线程不再视为冲突。"""
        event = getattr(self.worker, "_stop_event", None)
        return self.worker is not None and not (event is not None and event.is_set())

    def stop(self):
        if self.worker:
            self.worker.stop()
            self.btn_toggle.setEnabled(False)
            self.status.set("停止中", theme.MUT)

    def _stopped(self):
        worker = self.worker
        self.worker = None
        if worker:
            worker.deleteLater()
        self.btn_toggle.setEnabled(True)
        self.combo_interval.setEnabled(True)
        self.hint.setText(f"监控已停止，保留 {len(self._export_samples)} 个样本。重新启动将清空本次数据。")
        self.btn_toggle.setText("启动监控")
        self.btn_toggle.set_icon_name("bolt")
        self.btn_toggle.setObjectName("Primary")
        self.btn_toggle.setStyleSheet("")
        self.btn_toggle.update()
        self.status.set("已停止", theme.MUT)

    def on_failed(self, msg: str):
        self.win.scan_error = msg
        self.win.toast(f"采集失败：{msg}", error=True)

    def on_sample(self, rep: dict):
        if self.worker and self.worker._stop_event.is_set():
            return
        if rep.get("simulated"):
            self.stop()
            self.win.toast("检测到系统模拟电池，监控已停止。", error=True)
            return
        if rep.get("current_estimated"):
            self._power_estimated = True
            est_hint = "该机型未开放瞬时电流：功率按剩余电量计数变化估算（约 30 秒平均），仅供参考；停止后仍可导出曲线。"
            if self.hint.text() != est_hint:
                self.hint.setText(est_hint)
        stamp = datetime.now()
        now = stamp.strftime("%H:%M:%S")
        rec = (
            now,
            rep.get("power_w"),
            rep.get("temp_c"),
            rep.get("current_a"),
            rep.get("level_pct"),
            stamp,
        )
        self.samples.append(rec)
        self._export_samples.append(rec)
        self._render_tiles(rep)
        self._render_charts(animate=False)
        self._render_summary()

    def _render_tiles(self, rep: dict):
        lvl = rep.get("level_pct")
        cur = rep.get("current_a")
        pwr = rep.get("power_w")
        temp = rep.get("temp_c")
        volt = rep.get("voltage_v")
        self.t_level.set(f"{lvl:.0f}%" if lvl is not None else "—", rep.get("status_text", ""))
        self.t_level.set_progress(lvl / 100.0 if lvl is not None else None, theme.GOOD)
        src = (rep.get("sources") or {}).get("current_a", "") or ""
        current_hint = "设备上报方向"
        if cur is None:
            current_hint = "未提供"
        elif "电荷计" in src:
            current_hint = "均流估算 · 约30秒"
        elif "毫安推定" in src:
            current_hint = "均值 · 毫安推定" if "平均电流" in src else "毫安单位推定"
        elif "平均电流" in src or "/current_avg" in src:
            current_hint = "平均电流"
        self.t_current.set(
            charge.format_current_a(cur), current_hint,
        )
        self.t_power.set(charge.format_power_w(pwr), "电池端估算" if pwr is not None else "读数不足")
        if rep.get("current_estimated"):
            self.t_current.setToolTip(src + "（非瞬时读数）")
            self.t_power.setToolTip("由估算平均电流绝对值 × 端电压得到，仅供参考。")
        else:
            self.t_current.setToolTip(src or "手机没有提供有效的电流数据")
            if (rep.get("series_cells") or 1) > 1:
                self.t_power.setToolTip("串联双电芯：按 |电流| × 单节端电压 × 2 估算电池端功率，受电量计精度影响。")
            else:
                self.t_power.setToolTip("按电池端电压与电流估算，受电量计精度和更新频率影响。")
        self.t_temp.set(
            f"{temp:.1f} °C" if temp is not None else "—",
            "",
            theme.BAD if (temp is not None and temp >= 45) else None,
        )
        self.t_volt.set(f"{volt:.3f} V" if volt is not None else "—", "")

    def _render_summary(self):
        rows = list(self._export_samples) if self._export_samples else list(self.samples)
        info = report_mod.monitor_session_summary(rows, self._interval)

        def _tone(value):
            if value is None:
                return theme.INK2
            if value > 0:
                return theme.GOOD
            if value < 0:
                return theme.BAD
            return theme.INK2

        def _apply(label, text, color):
            label.setText(text)
            label.setStyleSheet(f"font-size:12.5px;font-weight:700;color:{color};")

        _apply(self.sum_range, info["range_text"], theme.INK)
        _apply(self.sum_dur, info["duration_text"], theme.INK)
        _apply(self.sum_delta, info["delta_level_text"], _tone(info.get("delta_level")))
        _apply(self.sum_energy, info["energy_text"], _tone(info.get("energy_wh")))

    def _render_charts(self, animate: bool = False):
        xs = [s[0] for s in self.samples]
        pw = [(x, s[1]) for x, s in zip(xs, self.samples)]
        soc = [(x, s[4]) for x, s in zip(xs, self.samples)]
        power_title = "估算平均功率曲线" if self._power_estimated else "电池端功率曲线"
        power_vals = [v for _, v in pw if v is not None]
        self.chart_power.set_series(
            [{"name": "功率", "color": theme.ACCENT, "points": pw}] if pw else [],
            suffix=" W",
            title=power_title,
            animate=animate,
            y_ticks=charts.power_ticks(power_vals),
        )
        self.chart_soc.set_series(
            [{"name": "电量", "color": theme.GOOD, "points": soc}] if soc else [],
            suffix="%",
            title="电量时间曲线",
            animate=animate,
            y_ticks=list(charts.SOC_TICKS),
        )

    def replay_reveal(self):
        if len(self.samples) >= 2:
            self._render_charts(animate=True)

    def populate_demo(self):
        """演示模式：造一段平滑的样本，让实时页有内容可看。"""
        if self.samples:
            return
        self.status.set("演示数据", theme.ACCENT)
        self.btn_toggle.setText("回放曲线")
        self.combo_interval.setCurrentIndex(1)
        self.combo_interval.setEnabled(False)
        self._interval = 2
        base = datetime.now()
        for i in range(48):
            stamp = base - timedelta(seconds=(47 - i) * 2)
            t = stamp.strftime("%H:%M:%S")
            pwr = 3.1 + math.sin(i / 5.0) * 0.8 + math.sin(i / 2.3) * 0.15
            temp = 28.0 + math.sin(i / 7.0) * 1.3 + i * 0.015
            cur = -pwr / 4.312
            lvl = 63 - i * 0.04
            rec = (t, round(pwr, 2), round(temp, 1), round(cur, 3), round(lvl, 1), stamp)
            self.samples.append(rec)
            self._export_samples.append(rec)
        self._render_charts(animate=False)
        self._render_summary()
        last = self.samples[-1]
        self.t_level.set(f"{last[4]:.0f}%", "放电中", theme.GOOD)
        self.t_level.set_progress(last[4] / 100.0, theme.GOOD)
        self.t_current.set(f"{last[3] * 1000:+.0f} mA", "放电为负")
        self.t_power.set(f"{abs(last[1]):.2f} W", "|电流| × 电压")
        self.t_temp.set(f"{last[2]:.1f} °C", "")
        self.t_volt.set("4.312 V", "")

    def export_curves_png(self):
        data = list(self._export_samples) if self._export_samples else list(self.samples)
        _, power_pts, _, levels = report_mod._extract_monitor_series(data)
        if not power_pts and not levels:
            self.win.toast("暂无可导出的监控数据，请先启动监控采集样本。", error=True)
            return

        kind_tag = "功率电量曲线" if power_pts and levels else "功率曲线" if power_pts else "电量曲线"
        dev = (self.win.latest or {}).get("device") or {}
        model_code = self.win.current_model() or dev.get("model", "") or ""
        display_label = (
            dev.get("market")
            or model_code
            or ("演示机型" if self.win.demo else "Android Device")
        )
        safe_name = _safe_export_stem(display_label, "Device")
        default_name = f"BatteryScope_Ultra_{safe_name}_{kind_tag}_{datetime.now():%Y%m%d_%H%M}.png"
        try:
            dest, _ = QFileDialog.getSaveFileName(
                self,
                "导出高清监控曲线 PNG",
                default_name,
                "PNG 图片 (*.png)",
            )
        except Exception as exc:
            self.win.toast(f"导出失败：{exc}", error=True)
            return
        if not dest:
            return
        try:
            if not dest.lower().endswith(".png"):
                dest += ".png"
            interval = self._interval
            report_mod.export_monitor_png(
                dest,
                data,
                model_label=display_label,
                model_code=model_code,
                serial=self.win.serial or (dev.get("serial") or ""),
                interval_sec=interval,
                icon_path=resource_path("assets/app.png"),
                scale=2.5,
                edition="Ultra",
                exe_name="BatteryScope_Ultra.exe",
                power_estimated=self._power_estimated,
            )
            self.win.toast(f"已导出{kind_tag} PNG：{dest}")
        except Exception as exc:
            self.win.toast(f"导出失败：{exc}", error=True)

    def shutdown(self):
        if self.worker:
            self.worker.stop()


class MeasurePage(QWidget):
    """An isolated charging run. No overview report, history row or vendor SOH is reused."""

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.worker = None
        self.session = None
        self.stopping = False
        self._save_on_stop = False
        self.error = ""
        self.records = []
        self._record_key = None
        root = page_layout(self)
        root.setSpacing(10)
        head = heading(root, "充电测容", "电量上升 3 个百分点起可看初估，单次测量即可出结果。")
        self.status = Pill("待开始", theme.MUT, height=30)
        head.addWidget(self.status)
        self.export = button("导出明细", "export", self.export_csv, height=36)
        self.export.setToolTip("导出本轮充电数据为 CSV，不包含设备标识")
        head.addWidget(self.export)
        self.toggle = button("开始测容", "bolt", self.run_or_stop, True, 38)
        head.addWidget(self.toggle)
        root.addWidget(make_rule())

        hero = DeepGlass()
        layout = QHBoxLayout(hero)
        layout.setContentsMargins(16, 15, 25, 16)
        layout.setSpacing(20)
        self.dial = HealthDial()
        self.dial.setMinimumSize(186, 212)
        self.dial.setMaximumSize(254, 250)
        layout.addWidget(self.dial, 3)
        details = QVBoxLayout()
        details.setSpacing(7)
        top = QHBoxLayout()
        self.fields = []
        for title, icon, hue in (("净充入量", "bolt", theme.GOOD), ("估算满充容量", "battery", theme.ACCENT),
                                 ("测容时长", "history", theme.ACCENT_2)):
            col = QVBoxLayout()
            col.setSpacing(3)
            col.addLayout(make_section_header(title, icon, hue))
            value = text_label("")
            value.setTextFormat(Qt.RichText)
            col.addWidget(value)
            self.fields.append(value)
            top.addLayout(col, 1)
        details.addLayout(top)
        details.addWidget(make_rule())
        soc = QHBoxLayout()
        self.start_level = text_label("", "Dim")
        self.end_level = text_label("", "Dim")
        self.gain = text_label("")
        self.gain.setStyleSheet("font-size:14px;font-weight:600;color:#087E6D;")
        soc.addWidget(self.start_level)
        soc.addStretch()
        soc.addWidget(self.gain)
        soc.addStretch()
        soc.addWidget(self.end_level)
        details.addLayout(soc)
        self.range = charts.ChargeRange()
        details.addWidget(self.range)
        self.hint = text_label("", "Muted")
        self.hint.setWordWrap(True)
        self.hint.setMinimumHeight(38)
        details.addWidget(self.hint)
        layout.addLayout(details, 8)
        root.addWidget(hero)

        controls = make_card(radius=17)
        line = QHBoxLayout(controls)
        line.setContentsMargins(16, 9, 12, 10)
        line.addWidget(IconBadge("scale", theme.ACCENT, 22))
        self.basis = text_label("", "Dim")
        self.basis.setWordWrap(True)
        line.addWidget(self.basis)
        line.addStretch()
        self.factor = LiquidComboBox()
        self.factor.addItem("已合计  ×1", 1)
        self.factor.addItem("单芯上报  ×2", 2)
        self.factor.setFixedSize(140, 34)
        self.factor.setToolTip("以主计量来源为准。仅确认其按单芯上报时选 ×2。两路倍率不同会分开校验。")
        line.addWidget(self.factor)
        self.target = LiquidComboBox()
        for pct in (80, 90, 100):
            self.target.addItem(f"测至 {pct}%", pct)
        self.target.setCurrentIndex(2)
        self.target.setFixedSize(116, 34)
        self.target.setToolTip("选择自动结束测容的电量。软件只停止采样，手机会继续充电。")
        line.addWidget(self.target)
        self.edit = button("设置基准", "settings", win.edit_capacity, height=34)
        line.addWidget(self.edit)
        root.addWidget(controls)

        lower = QHBoxLayout()
        lower.setSpacing(10)
        card = make_card(hi=True)
        chart_layout = QVBoxLayout(card)
        chart_layout.setContentsMargins(18, 15, 18, 13)
        self.source = Pill("自动选择", theme.GOOD, height=26)
        chart_layout.addLayout(make_section_header("累计净充入量  ·  mAh", "monitor", theme.GOOD, self.source))
        self.curve = charts.ChargeCurve()
        chart_layout.addWidget(self.curve, 1)
        self.legend = text_label("", "Dim")
        self.legend.setAlignment(Qt.AlignCenter)
        self.legend.setStyleSheet("font-size:11px;color:#576087;")
        chart_layout.addWidget(self.legend)
        lower.addWidget(card, 1)
        panel = make_card(hi=True)
        panel.setFixedWidth(267)
        metrics = QVBoxLayout(panel)
        metrics.setContentsMargins(17, 14, 17, 14)
        metrics.setSpacing(7)
        self.quality = Pill("待采样", theme.MUT, height=25)
        metrics.addLayout(make_section_header("测量质量", "shield", theme.ACCENT, self.quality))
        metrics.addWidget(make_rule())
        self.stats = []
        for title, tip in (
            ("有效采样", "初估至少 10 次采样，保存至少 30 次采样"),
            ("估算区间", "从电量变化的中点构造长区间，采用各区间折算容量的中位数"),
            ("双路差异", "按相同容量口径比较两路读数。若换算过，悬停右侧数值可看原始差异。"),
            ("峰值温度", "40 °C 起标为参考。45 °C 起停止测容，无法控制手机充电"),
            ("近期中位数", "同一设备和口径下最近 1–5 次合格结果。含本次预览，点击保存后才写入本机。"),
        ):
            row = QHBoxLayout()
            key = text_label(title, "Muted")
            key.setToolTip(tip)
            value = text_label("—")
            value.setStyleSheet("color:#253559;font-size:13px;font-weight:600;")
            row.addWidget(key)
            row.addStretch()
            row.addWidget(value)
            self.stats.append(value)
            metrics.addLayout(row, 1)
        metrics.addWidget(make_rule())
        self.save = button("保存本次", "check", self.save_result, height=33)
        self.save.setToolTip("电量上升 10 个百分点、2 分钟、30 次采样且至少 10 个区间。保存无异常结果到本机，复测可选。")
        metrics.addWidget(self.save)
        lower.addWidget(panel)
        root.addLayout(lower, 1)
        guide = make_card(radius=16)
        foot = QHBoxLayout(guide)
        foot.setContentsMargins(15, 10, 15, 11)
        foot.addWidget(IconBadge("info", theme.ACCENT, 22))
        note = text_label("保持电脑唤醒。较长区间有助于减少电量取整误差。达到目标只结束测容，手机仍会充电。", "Dim")
        note.setWordWrap(True)
        foot.addWidget(note, 1)
        root.addWidget(guide)

    def reset(self):
        self.session = None
        self.error = ""
        self.records = []
        self._record_key = None
        self.target.setCurrentIndex(2)
        self.factor.setCurrentIndex(0)
        self.refresh()

    def populate_demo(self):
        self.error = ""
        self.records = []
        self.session = charge.ChargeSession(5400)
        for i in range(721):
            t = i / 720
            progress = 1.32*t - 0.32*t*t + 0.009*math.sin(t*math.tau*3)
            self.session.add({"ts": i*3, "level_pct": round(20 + 60*progress), "status_code": 2,
                              "charge_counter_mah": 940 + 2813.4*progress,
                              "temp_c": round(29.4 + 6.8*math.sin(2.4*t), 1),
                              "current_a": 4.689 * (1.32 - 0.64*t + 0.17*math.cos(t*math.tau*3)) * 0.969})
        self.refresh()

    def export_csv(self):
        session = self.session
        if self.worker or not session or not session.count:
            return
        filename = f"充电测容_{datetime.now():%Y%m%d_%H%M%S}.csv"
        dest, _ = QFileDialog.getSaveFileName(self, "导出本轮采样明细", filename, "CSV 文件 (*.csv)")
        if dest:
            try:
                if not dest.lower().endswith(".csv"):
                    dest += ".csv"
                session.export_csv(dest, demo=self.win.demo, interrupted=bool(self.error))
                self.win.toast("已导出本轮采样明细。")
            except (ValueError, OSError) as exc:
                self.win.toast(f"导出失败：{exc}", True)

    def save_result(self):
        s = self.session
        if self.win.demo or self.stopping or self.error or not s or not s.eligible:
            return
        if self.worker:
            self._save_on_stop = True
            self.stop()
            return
        try:
            self.records = charge.measurement_results(s, save=True)
            self.refresh()
            self.win.toast("已保存本次结果。下次测量时可与本次对照。")
        except (OSError, ValueError) as exc:
            self.win.toast(f"保存失败：{exc}", True)

    def run_or_stop(self):
        if self.worker:
            self.stop()
            return
        w = self.win
        if w.demo or w._busy():
            return
        if not w.serial or not w.adb_exe:
            w.scan_devices()
            return
        if w.page_mon.worker:
            w.toast("请先停止实时监控，再开始测容。", True)
            return
        rated, typical, model = w.overrides()
        basis = charge.to_number(typical or rated)
        if not model or not w.cells_setting() or not basis or not 100 <= basis <= 100000:
            w.edit_capacity()
            return
        self.error = ""
        self.records = []
        self._record_key = None
        self.session = charge.ChargeSession(basis, self.factor.currentData() if w.cells_setting() == 2 else 1,
                                            target=self.target.currentData(), cells=w.cells_setting(),
                                            basis_kind="典型" if typical else "额定")
        self.worker = MonitorWorker(w.adb_exe, w.serial, 3, rated, typical, model,
                                    server_port=w.server_port, measurement=True)
        self.worker.sample.connect(self.on_sample)
        self.worker.failed.connect(self.on_failed)
        self.worker.finished.connect(self.finished)
        w._enable_actions()
        self.worker.start()

    def on_sample(self, rep):
        if not self.worker or self.stopping or self.win._closing:
            return
        dev = rep.get("device") or {}
        if dev.get("serial") != self.win.serial or (dev.get("model") and dev["model"] != self.worker.model):
            self.error = "连接的设备与开始时不一致，请刷新设备后重测。"
            self.stop()
            return
        self.session.add(rep)
        if self.session.stop_reason:
            self.stop()
        else:
            self.refresh()

    def stop(self):
        self.stopping = True
        self.worker.stop()
        self.refresh()

    def on_failed(self, msg):
        if not self.stopping:
            self.error = "采样中断，请检查连接后重测。"
            self.win.toast(msg[:110], True)

    def finished(self):
        self.worker.deleteLater()
        self.worker = None
        self.stopping = False
        save, self._save_on_stop = self._save_on_stop, False
        if not self.win._closing:
            self.win._enable_actions()
            if save:
                self.save_result()

    def refresh(self):
        w, s = self.win, self.session
        running = self.worker is not None
        ready = bool(w.adb_exe and w.serial)
        rated, typical, _ = w.overrides()
        if w.demo:
            typical = 5400
        basis = charge.to_number(typical or rated)
        label = "典型" if typical else "额定"
        channel = "演示" if w.demo else "无线调试" if wireless.is_wifi(w.serial) else "USB 调试"
        self.basis.setText((channel + "  ·  " if ready else "") +
                           (f"{label} {basis:g} mAh" if basis else "尚未设置容量基准"))
        self.factor.setVisible(w.cells_setting() == 2)
        self.factor.setEnabled(not running)
        self.target.setEnabled(not running)
        self.target.setVisible(not w.demo)
        self.export.setEnabled(not running and bool(s and s.count))
        self.edit.setVisible(not w.demo)
        self.edit.setEnabled(ready and not w._busy())
        self.toggle.setVisible(not w.demo)
        self.toggle.setEnabled(not self.stopping and (running or not w._busy()))
        self.toggle.setText("结束测容" if running else "检测设备" if not ready else "重新测容" if s else "开始测容")
        self.toggle.set_icon_name("close" if running else "bolt" if ready else "refresh")
        self.toggle.setObjectName("Ghost" if running else "Primary")
        measured = bool(s and s.first)
        reason = self.error or (s.stop_reason if s else "")
        interrupted = bool(reason and not s.complete)
        if w.demo:
            self.status.set("演示数据", theme.ACCENT)
        elif self.stopping:
            self.status.set("正在结束", theme.MUT)
        elif running:
            if self.status.text() != "测容中":
                self.status.set("测容中", theme.GOOD)
                self.status.start_pulse()
        elif interrupted:
            self.status.set("已中断", theme.WARN_DEEP)
        elif s:
            self.status.set("已结束", theme.ACCENT)
        else:
            self.status.set("待开始" if ready else "待连接", theme.MUT)

        health = s.health if s else None
        preview = bool(s and s.preview)
        sub = "短区间参考" if preview else label + "容量口径" if health is not None else "等待有效区间"
        if health is None and s:
            if interrupted or s.warning:
                sub = "检查读数"
            elif measured:
                sub = f"电量 +{s.gain:g}%"
        self.dial.set_value(health, "初估健康度" if preview else "估算健康度", sub,
                            animated=False, muted=health is None or preview)
        minutes, seconds = divmod(int(s.elapsed if s else 0), 60)
        duration = f"{minutes//60:02d}:{minutes%60:02d}:{seconds:02d}"
        self.fields[0].setText(_split_value_html(f"{s.net:.1f} mAh" if measured else "—", theme.GOOD))
        self.fields[1].setText(_split_value_html(f"{s.capacity:.0f} mAh" if s and s.capacity else "—"))
        self.fields[2].setText(f'<span style="font-weight:600;font-size:22px;color:#354161">{duration}</span>')
        self.range.levels = (s.first["level_pct"], s.last["level_pct"]) if measured else None
        self.range.update()
        self.start_level.setText(f'起始   {s.first["level_pct"]:g}%' if measured else "起始   —")
        self.end_level.setText(f'当前   {s.last["level_pct"]:g}%' if measured else "当前   —")
        self.gain.setText(f"+{s.gain:g} 个百分点" if measured else "充电区间")
        self.curve.points = s.curve() if measured else []
        self.curve.comparison = []
        if measured and s.disagreement is not None:
            self.curve.comparison = s.curve(s.CURRENT)
        if self.curve.comparison:
            self.legend.setText(f"实线  电量计 ×{s.factor}    ·    虚线  电流积分 ×{s.current_factor}")
        else:
            self.legend.setText("时间（分:秒）" if measured else "")
        self.curve.update()
        self._refresh_quality(s, measured, interrupted)
        self.source.set((s.method + f"  ×{s.factor}") if measured else "自动选择", theme.GOOD)
        if measured:
            key = "current_a" if s.method == "电流积分" else "charge_counter_mah"
            self.source.setToolTip(s.last.get("sources", {}).get(key, ""))
        else:
            self.source.setToolTip("优先使用电量计差值，缺失时尝试对电池电流积分。")
        hint = "用 USB 充电，或开启无线调试并接上充电器。电量上升 3 个百分点、满 30 秒且采够 10 次后尝试初估。"
        if s:
            if s.warning:
                hint = s.warning
            elif s.preview:
                hint = "短区间只供参考。"
                hint += (s.remaining or "继续采集更多区间") + "，稳定后可保存。" if running else "延长充电区间可提高稳定性。"
            elif health is not None:
                hint = f"本次满充容量约 {s.capacity:.0f} mAh，单次结果可保存，复测可选。"
            elif running and not measured:
                hint = "正在检查充电状态和电量计，请保持连接。"
            else:
                hint = (s.remaining or "继续充电") + "后尝试初估。"
                if not running or reason:
                    hint = "本轮区间不足，未生成估算。"
            if s.aligned:
                tip = f"双电芯三段校验通过，电流按 ×{s.current_factor} 对照。原始差异 {s.raw_disagreement:.1f}%，换算后 {s.disagreement:.1f}%。"
                hint = tip + (hint if s.warning or s.preview else "容量按电量计估算。")
        if reason:
            hint = reason + (" " + hint if measured and s.quality != "温度过高" else "")
        self.hint.setText(hint)
        self.hint.setStyleSheet("color:" + (theme.WARN_DEEP if interrupted or (s and s.warning) else theme.MUT))


    def _refresh_quality(self, s, measured, interrupted):
        running = self.worker is not None
        grade = s.quality if s else "待采样"
        if interrupted and measured and grade != "温度过高":
            grade = "中断前数据"
        elif not running and grade == "采集中":
            grade = "区间不足"
        positive = grade in ("双路吻合", "单路稳定", "倍率换算")
        color = theme.GOOD if positive else theme.WARN_DEEP if interrupted or (s and s.warning) else theme.ACCENT
        self.quality.set(grade, color)
        self.stats[0].setText(f"{s.count:,} 次" if measured else "—")
        self.stats[0].setToolTip(f"最长间隔 {s.max_gap:.1f} 秒" if measured else "")
        self.stats[1].setText(f"{s.fit_count} 个" if measured and s.fit_count else "—")
        self.stats[1].setToolTip(f"中间 80% 的区间容量跨度占中位数的 {s.spread:.1f}%"
                                 if measured and s.spread is not None else "")
        if measured and s.disagreement is not None:
            raw = f"{s.raw_disagreement:.1f}% → " if s.aligned else ""
            self.stats[2].setText(f"{raw}{s.disagreement:.1f}%")
            self.stats[2].setToolTip(f"电量计 ×{s.factor}  {s.counter_net:.1f} mAh，"
                                     f"电流积分 ×{s.current_factor}  {s.current_net:.1f} mAh")
        else:
            self.stats[2].setText("—")
            self.stats[2].setToolTip("尚无两路可比数据")
        self.stats[3].setText(f"{s.peak_temp:.1f} °C" if s and s.peak_temp is not None else "—")
        self.stats[3].setStyleSheet("font-weight:600;color:" + (
            theme.WARN_DEEP if s and (s.peak_temp or 0) >= 40 else "#253559"))
        if measured and not self.win.demo and self._record_key != (s.run_id, s.method):
            self._record_key = (s.run_id, s.method)
            try:
                self.records = charge.measurement_results(s)
            except (ValueError, OSError):
                self.records = []
                self.win.toast("本机复测记录无法读取，请检查数据目录。", True)
        saved = bool(s and any(r["id"] == s.run_id for r in self.records))
        can_save = bool(not self.win.demo and not self.error and s and s.eligible and not saved)
        results = [float(r["health"]) for r in self.records]
        tips = [f"{r['date']}    {float(r['health']):.1f}%" for r in self.records]
        if can_save:
            results.append(s.health)
            tips.append(f"本次预览    {s.health:.1f}%（未保存）")
        if results:
            recent = results[-5:]
            value = f"{median(recent):.1f}% · {len(recent)} 次"
        else:
            value = "可选" if not self.win.demo else "演示不保存"
        self.stats[4].setText(value)
        self.stats[4].setToolTip("\n".join(tips[-5:]) or "首次合格就能保存，不要求重复测量。")
        self.save.setText("已保存" if saved else "结束并保存" if running and can_save else "保存本次")
        self.save.setEnabled(can_save and not self.stopping)


class SettingsPage(QWidget):
    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 12, 22, 16)
        root.setSpacing(12)

        tcol = QVBoxLayout()
        tcol.setContentsMargins(4, 2, 4, 2)
        tcol.setSpacing(2)
        tcol.addWidget(text_label("设置", "H1"))
        tcol.addWidget(text_label("ADB 调试环境、机型容量基准与健康度计算口径说明", "Muted"))
        heading_row = QHBoxLayout()
        heading_row.addLayout(tcol, 1)
        self.license_button = button("开源许可与第三方组件", "book", self.show_licenses, height=36)
        heading_row.addWidget(self.license_button)
        root.addLayout(heading_row)
        root.addWidget(make_rule())

        # ── 卡片 1：设备与 adb ──
        card = make_card(radius=22, strength=1.06, elevated=True)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(22, 16, 22, 18)
        lay.setSpacing(11)
        lay.addLayout(make_section_header("设备与 adb", "usb", theme.ACCENT))

        self.lbl_adb = text_label("", "Mono")
        self.lbl_adb.setWordWrap(True)
        self.lbl_adb.setStyleSheet(
            f"font-family:{theme.FONT_MONO};font-size:12px;color:{theme.INK2};"
            "background:rgba(255,255,255,0.52);border:1px solid rgba(255,255,255,0.86);"
            "border-radius:11px;padding:8px 12px;"
        )
        lay.addWidget(self.lbl_adb)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.lbl_dev = text_label("", "Dim")
        self.lbl_dev.setWordWrap(True)
        self.lbl_dev.setStyleSheet(f"color:{theme.INK2};font-size:12.8px;font-weight:500;")
        row.addWidget(self.lbl_dev, 1)

        btn = LiquidButton("刷新设备", icon_name="refresh", height=35)
        btn.clicked.connect(win.scan_devices)
        row.addWidget(btn)

        btn_dir = LiquidButton("打开数据目录", icon_name="folder", height=35)
        btn_dir.setObjectName("Ghost")
        btn_dir.clicked.connect(win.open_data_dir)
        row.addWidget(btn_dir)
        lay.addLayout(row)


        card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        root.addWidget(card)

        # ── 卡片 2：容量基准 ──
        card2 = make_card(radius=22, strength=1.06, elevated=True)
        lay2 = QVBoxLayout(card2)
        lay2.setContentsMargins(22, 16, 22, 18)
        lay2.setSpacing(11)
        lay2.addLayout(make_section_header("容量与电芯（按机型保存）", "battery", theme.ACCENT_2))

        tip = text_label(
            "额定容量为出厂保证下限，通常见官网参数页备注，选填；典型容量为标称值。本版本不内置机型库，请按官网规格填写，留空的项不显示、不计该口径 SOH。",
            "Muted",
        )
        tip.setWordWrap(True)
        tip.setStyleSheet(f"color:{theme.MUT};font-size:12.2px;line-height:150%;")
        lay2.addWidget(tip)

        cell_head = QHBoxLayout()
        cell_head.setContentsMargins(0, 2, 0, 0)
        cell_head.setSpacing(8)
        cell_lbl = text_label("电芯类型", "CardTitle")
        cell_lbl.setStyleSheet(f"color:{theme.INK};font-size:12.8px;font-weight:700;")
        cell_head.addWidget(cell_lbl)
        cell_pill = QLabel("用于功率换算")
        cell_pill.setStyleSheet(
            f"color:{theme.ACCENT};background:rgba(90,108,246,0.10);border:1px solid rgba(90,108,246,0.22);"
            "border-radius:9px;padding:2px 9px;font-size:10.5px;font-weight:600;"
        )
        cell_head.addWidget(cell_pill)
        cell_head.addStretch(1)
        lay2.addLayout(cell_head)

        self.cell_selector = CellSelector(compact=True)
        lay2.addWidget(self.cell_selector)
        cell_tip = text_label(
            "系统只上报单节电压、电流却按整包计算时，选「串联双电芯」将电池端功率 ×2；拿不准选单电芯。电芯类型不参与电池健康度计算。",
            "Muted",
        )
        cell_tip.setWordWrap(True)
        cell_tip.setStyleSheet(f"color:{theme.MUT};font-size:11.6px;line-height:150%;")
        lay2.addWidget(cell_tip)

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(0, 0)
        grid.setColumnStretch(1, 0)
        grid.setColumnStretch(2, 1)

        lbl_r = text_label("额定容量 (mAh)（选填）", "Dim")
        lbl_r.setStyleSheet(f"color:{theme.INK2};font-size:12.8px;font-weight:500;")
        grid.addWidget(lbl_r, 0, 0)
        self.in_rated = QLineEdit()
        self.in_rated.setPlaceholderText("例如 5260")
        self.in_rated.setFixedWidth(250)
        self.in_rated.setFixedHeight(38)
        grid.addWidget(self.in_rated, 0, 1)

        lbl_t = text_label("典型容量 (mAh)", "Dim")
        lbl_t.setStyleSheet(f"color:{theme.INK2};font-size:12.8px;font-weight:500;")
        grid.addWidget(lbl_t, 1, 0)
        self.in_typical = QLineEdit()
        self.in_typical.setPlaceholderText("例如 5400")
        self.in_typical.setFixedWidth(250)
        self.in_typical.setFixedHeight(38)
        grid.addWidget(self.in_typical, 1, 1)
        lay2.addLayout(grid)

        lay2.addSpacing(2)
        save = LiquidButton("保存至当前机型", icon_name="check", height=36)
        save.setObjectName("Primary")
        save.clicked.connect(win.save_overrides)
        self.save = save
        lay2.addWidget(save, 0, Qt.AlignLeft)


        card2.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        root.addWidget(card2)

        # ── 卡片 3：关于读数 ──
        card3 = make_card(radius=22, strength=1.02)
        lay3 = QVBoxLayout(card3)
        lay3.setContentsMargins(22, 16, 22, 18)
        lay3.setSpacing(10)
        lay3.addLayout(make_section_header("关于读数", "book", "#149B8C"))

        items_about = (
            ("计算口径", "健康度 = 满充容量 ÷ 容量基准 × 100%。优先显示典型口径，缺失时显示额定口径。"),
            ("评级规则", "加充和息屏静置完成、基准可信且满充状态正常时，90% 及以上为优秀，80% 至不足 90% 为良好，低于 80% 时建议评估更换。超过 105% 暂停评级。"),
            ("参考读数", "刚到 100% 时读数仍可能变化。按概览的建议加充、息屏静置后，重新采集。"),
            ("本地数据", str(charge.DATA_DIR) + ("  ·  " + charge.DATA_WARNING if charge.DATA_WARNING else "")),
        )
        for idx, (tag, body_txt) in enumerate(items_about):
            if idx > 0:
                lay3.addWidget(make_rule())
            r_box = QHBoxLayout()
            r_box.setContentsMargins(0, 2, 0, 2)
            r_box.setSpacing(12)
            pill_tag = QLabel(tag)
            pill_tag.setFixedWidth(78)
            pill_tag.setAlignment(Qt.AlignCenter)
            pill_tag.setStyleSheet(
                f"background:rgba(20,155,140,0.11);color:#0F8275;border:1px solid rgba(20,155,140,0.22);"
                "border-radius:9px;padding:2px 6px;font-size:11px;font-weight:600;"
            )
            lbl_body = QLabel(body_txt)
            lbl_body.setWordWrap(True)
            lbl_body.setStyleSheet(f"color:{theme.INK2};font-size:12.4px;line-height:155%;")
            r_box.addWidget(pill_tag, 0, Qt.AlignTop)
            r_box.addWidget(lbl_body, 1)
            lay3.addLayout(r_box)


        card3.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        root.addWidget(card3)

        # ── 卡片 4：版本与更新 ──
        card4 = make_card(radius=22, strength=1.02)
        lay4 = QVBoxLayout(card4)
        lay4.setContentsMargins(22, 16, 22, 18)
        lay4.setSpacing(10)
        self.update_pill = Pill("未检查", theme.MUT, height=25)
        lay4.addLayout(make_section_header("版本与更新", "refresh", theme.ACCENT, self.update_pill))
        self.lbl_update_info = text_label("", "Dim")
        self.lbl_update_info.setWordWrap(True)
        self.lbl_update_info.setStyleSheet(f"color:{theme.INK2};font-size:12.4px;line-height:155%;")
        lay4.addWidget(self.lbl_update_info)
        self.lbl_update_status = text_label("", "Muted")
        self.lbl_update_status.setWordWrap(True)
        self.lbl_update_status.setStyleSheet(f"color:{theme.MUT};font-size:11.8px;line-height:150%;")
        lay4.addWidget(self.lbl_update_status)
        row4 = QHBoxLayout()
        row4.setSpacing(8)
        self.btn_update_check = button("检查更新", "refresh", lambda: self.win.check_updates(auto=False), height=35)
        row4.addWidget(self.btn_update_check)
        self.btn_update_auto = button("启动时自动检查：开启", "check", lambda: self.win.toggle_auto_update(), height=35)
        row4.addWidget(self.btn_update_auto)
        row4.addStretch(1)
        lay4.addLayout(row4)
        card4.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        root.addWidget(card4)
        root.addStretch(1)

    def license_dialog(self):
        # Read only the local disclosure documents, including nested third-party notices.
        return LicenseDialog(self.win)

    def show_licenses(self):
        dialog = self.license_dialog()
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def refresh(self):
        adb = self.win.adb_exe or "尚未检测到 ADB"
        self.lbl_adb.setToolTip(adb)
        self.lbl_adb.setText(QFontMetrics(self.lbl_adb.font()).elidedText(adb, Qt.ElideMiddle, max(410, self.win.width()-420)))
        model = self.win.current_model()
        self.lbl_dev.setText("演示模式" if self.win.demo else ("当前机型  " + model if model else "未连接设备"))
        entry = self.win.current_entry()
        for field,key in ((self.in_rated,"rated"),(self.in_typical,"typical")):
            n = charge._positive_finite(entry.get(key))
            field.setText(f"{n:g}" if n else "")
            field.setEnabled(bool(model and not self.win.demo))
        self.cell_selector.set_value(entry.get("cells"))
        self.cell_selector.setEnabled(bool(model and not self.win.demo))
        self.save.setEnabled(bool(model and not self.win.demo))
        self.refresh_update()

    def refresh_update(self):
        w = self.win
        state = getattr(w, "update_state", {}) or {}
        auto = bool(state.get("auto_check", True))
        self.btn_update_auto.setText("启动时自动检查：开启" if auto else "启动时自动检查：关闭")
        self.lbl_update_info.setText(
            f"当前版本 BatteryScope Ultra V{getattr(w, 'app_version', APP_VERSION)} · "
            "更新来源：GitHub Releases（内置 CDN / 镜像多线路自动回退，无需代理）。"
            "自动检查只读取发布信息；点「立即更新」后下载校验并原目录覆盖程序文件，data 与本机记录保留。"
        )
        status = getattr(w, "update_status_text", "") or "尚未检查更新。"
        self.lbl_update_status.setText(status)
        checking = bool(getattr(w, "update_checking", False))
        self.btn_update_check.setEnabled(not checking and not getattr(w, "_closing", False))
        self.btn_update_check.setText("正在检查…" if checking else "检查更新")
        pill_text, pill_color = getattr(w, "update_pill", ("未检查", theme.MUT))
        self.update_pill.set(pill_text, pill_color)


# ────────────────────────────── 弹窗与悬浮液态玻璃菜单 ──────────────────────────────


class _CellsGlyph(QWidget):
    """电芯类型插画：单电芯 vs 串联双电芯。"""

    def __init__(self, cells: int, color: str = theme.MUT_SOFT, parent=None):
        super().__init__(parent)
        self.cells = 2 if cells == 2 else 1
        self.color = color
        self.setFixedSize(50, 46)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)

    def set_color(self, color: str) -> None:
        if color != self.color:
            self.color = color
            self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        accent = QColor(self.color)
        if self.cells == 1:
            bw, bh = 23.0, 36.0
            x, y = (w - bw) * 0.5, (h - bh) * 0.5 + 2.0
            cap = QRectF(x + bw * 0.29, y - 4.2, bw * 0.42, 4.4)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(accent.red(), accent.green(), accent.blue(), 190))
            p.drawRoundedRect(cap, 1.8, 1.8)
            body = QRectF(x, y, bw, bh)
            path = QPainterPath()
            path.addRoundedRect(body, 6.5, 6.5)
            grad = QLinearGradient(body.topLeft(), body.bottomRight())
            grad.setColorAt(0.0, QColor(accent.red(), accent.green(), accent.blue(), 46))
            grad.setColorAt(1.0, QColor(accent.red(), accent.green(), accent.blue(), 14))
            p.fillPath(path, grad)
            p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 160), 1.35))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(body, 6.5, 6.5)
            inner = body.adjusted(3.3, 3.3, -3.3, -3.3)
            fill = QRectF(inner.left(), inner.bottom() - inner.height() * 0.64, inner.width(), inner.height() * 0.64)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(accent.red(), accent.green(), accent.blue(), 112))
            p.drawRoundedRect(fill, 3.5, 3.5)
        else:
            bw, bh, gap = 15.0, 35.0, 5.0
            x0 = (w - (bw * 2 + gap)) * 0.5
            y = (h - bh) * 0.5 + 2.0
            for i in range(2):
                x = x0 + i * (bw + gap)
                cap = QRectF(x + bw * 0.28, y - 4.0, bw * 0.44, 4.2)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(accent.red(), accent.green(), accent.blue(), 190))
                p.drawRoundedRect(cap, 1.6, 1.6)
                body = QRectF(x, y, bw, bh)
                path = QPainterPath()
                path.addRoundedRect(body, 4.8, 4.8)
                grad = QLinearGradient(body.topLeft(), body.bottomRight())
                grad.setColorAt(0.0, QColor(accent.red(), accent.green(), accent.blue(), 46))
                grad.setColorAt(1.0, QColor(accent.red(), accent.green(), accent.blue(), 14))
                p.fillPath(path, grad)
                p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 160), 1.35))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(body, 4.8, 4.8)
                inner = body.adjusted(2.7, 2.7, -2.7, -2.7)
                fill = QRectF(inner.left(), inner.bottom() - inner.height() * 0.64, inner.width(), inner.height() * 0.64)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(accent.red(), accent.green(), accent.blue(), 112))
                p.drawRoundedRect(fill, 2.8, 2.8)
            # 串联标记：两节电池顶部以细线相连
            p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 175), 1.5, Qt.SolidLine, Qt.RoundCap))
            mid_y = y - 2.4
            p.drawLine(QPointF(x0 + bw * 0.72, mid_y), QPointF(x0 + bw + gap + bw * 0.28, mid_y))
        p.end()


class _CellCheck(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._checked = False
        self.setFixedSize(20, 20)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)

    def set_checked(self, checked: bool) -> None:
        self._checked = bool(checked)
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(1.2, 1.2, -1.2, -1.2)
        if self._checked:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.ACCENT))
            p.drawEllipse(r)
            pen = QPen(QColor("#FFFFFF"), 1.9, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
            p.setPen(pen)
            path = QPainterPath()
            path.moveTo(r.left() + r.width() * 0.27, r.top() + r.height() * 0.52)
            path.lineTo(r.left() + r.width() * 0.44, r.top() + r.height() * 0.69)
            path.lineTo(r.left() + r.width() * 0.74, r.top() + r.height() * 0.34)
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
        else:
            p.setPen(QPen(QColor(155, 168, 198, 150), 1.25))
            p.setBrush(QColor(255, 255, 255, 150))
            p.drawEllipse(r)
        p.end()


class CellChoiceCard(QFrame):
    """可点击的电芯类型选项卡（自绘玻璃态卡片）。"""

    clicked = Signal(int)

    def __init__(self, cells: int, title: str, subtitle: str, parent=None):
        super().__init__(parent)
        self.cells = 2 if cells == 2 else 1
        self._checked = False
        self._hover = False
        self.setFrameShape(QFrame.NoFrame)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setFixedHeight(88)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setAttribute(Qt.WA_Hover, True)
        self.setAccessibleName(f"{title}：{subtitle}")

        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 11, 13, 11)
        lay.setSpacing(10)
        self.glyph = _CellsGlyph(self.cells, theme.MUT_SOFT)
        lay.addWidget(self.glyph, 0, Qt.AlignVCenter)

        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(3)
        col.addStretch(1)
        self.title_label = QLabel(title)
        self.title_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.title_label.setStyleSheet("background:transparent;border:none;")
        col.addWidget(self.title_label)
        self.sub_label = QLabel(subtitle)
        self.sub_label.setWordWrap(True)
        self.sub_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.sub_label.setStyleSheet("background:transparent;border:none;")
        col.addWidget(self.sub_label)
        col.addStretch(1)
        lay.addLayout(col, 1)

        self.check = _CellCheck()
        lay.addWidget(self.check, 0, Qt.AlignTop)
        self._apply_text_style()

    def _apply_text_style(self) -> None:
        color = theme.ACCENT if self._checked else theme.INK
        self.title_label.setStyleSheet(
            f"background:transparent;border:none;color:{color};font-size:13.2px;font-weight:700;"
            f"font-family:'{theme.ui_font_family()}';"
        )
        sub_color = "#4A55A8" if self._checked else theme.MUT
        self.sub_label.setStyleSheet(
            f"background:transparent;border:none;color:{sub_color};font-size:10.8px;font-weight:500;"
            f"font-family:'{theme.ui_font_family()}';line-height:145%;"
        )

    def set_checked(self, checked: bool) -> None:
        checked = bool(checked)
        if checked == self._checked:
            return
        self._checked = checked
        self.glyph.set_color(theme.ACCENT if checked else theme.MUT_SOFT)
        self.check.set_checked(checked)
        self._apply_text_style()
        self.update()

    def enterEvent(self, event):
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.isEnabled() and self.rect().contains(event.position().toPoint()):
            self.clicked.emit(self.cells)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if self.isEnabled() and event.key() in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter):
            self.clicked.emit(self.cells)
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(0.9, 0.9, -0.9, -0.9)
        path = QPainterPath()
        path.addRoundedRect(r, 15.0, 15.0)
        if self._checked:
            # 选中：淡紫蓝渐变玻璃底 + 强调描边 + 柔和外发光
            glow = QRectF(self.rect()).adjusted(0.2, 0.2, -0.2, -0.2)
            p.setPen(QPen(QColor(90, 108, 246, 34), 3.2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(glow, 15.0, 15.0)
            grad = QLinearGradient(r.topLeft(), r.bottomRight())
            grad.setColorAt(0.0, QColor(90, 108, 246, 44))
            grad.setColorAt(0.55, QColor(142, 109, 247, 26))
            grad.setColorAt(1.0, QColor(103, 169, 255, 34))
            p.fillPath(path, grad)
            p.setPen(QPen(QColor(theme.ACCENT), 1.75))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r, 15.0, 15.0)
        elif self._hover or self.hasFocus():
            p.fillPath(path, QColor(255, 255, 255, 208))
            p.setPen(QPen(QColor(90, 108, 246, 120), 1.25))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r, 15.0, 15.0)
        else:
            p.fillPath(path, QColor(255, 255, 255, 162))
            p.setPen(QPen(QColor(188, 200, 230, 135), 1.0))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r, 15.0, 15.0)
            # 顶部高光细线
            p.setPen(QPen(QColor(255, 255, 255, 185), 0.9))
            p.drawLine(QPointF(r.left() + 14.0, r.top() + 1.6), QPointF(r.right() - 14.0, r.top() + 1.6))
        p.end()


class CellSelector(QWidget):
    """单电芯 / 串联双电芯 二选一。只影响实时监控功率。"""

    changed = Signal(int)

    def __init__(self, parent=None, *, compact: bool = False):
        super().__init__(parent)
        self._value = 0
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.single = CellChoiceCard(1, "单电芯", "系统上报整包电压")
        self.dual = CellChoiceCard(2, "串联双电芯", "单节电压 · 功率 ×2")
        lay.addWidget(self.single, 1)
        lay.addWidget(self.dual, 1)
        if compact:
            self.single.setFixedWidth(276)
            self.dual.setFixedWidth(276)
            lay.addStretch(1)
        self.single.clicked.connect(self._on_pick)
        self.dual.clicked.connect(self._on_pick)

    def _on_pick(self, cells: int) -> None:
        self.set_value(cells, emit=True)

    def set_value(self, cells, *, emit: bool = False) -> None:
        value = charge.normalize_cells(cells)
        self._value = value
        self.single.set_checked(value == 1)
        self.dual.set_checked(value == 2)
        if emit:
            self.changed.emit(value)

    def value(self) -> int:
        return self._value

    def setEnabled(self, enabled: bool) -> None:  # noqa: N802
        super().setEnabled(enabled)
        self.single.setEnabled(enabled)
        self.dual.setEnabled(enabled)


class BatteryGlyph(QWidget):
    """弹窗右上角的 3D 液态玻璃小电池视觉锚点。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(48, 82)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        bw = w * 0.64
        bh = h * 0.80
        x = (w - bw) * 0.5
        y = h - bh - 4.0

        # 底部柔影
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(58, 72, 134, 34))
        p.drawEllipse(QRectF(x - 2, y + bh - 2, bw + 4, 7.0))

        # 电池正极帽（金属玻璃光泽）
        cap = QRectF(x + bw * 0.30, y - 5.5, bw * 0.40, 5.5)
        cap_g = QLinearGradient(cap.left(), 0, cap.right(), 0)
        cap_g.setColorAt(0.0, QColor("#A6B2CF"))
        cap_g.setColorAt(0.45, QColor("#E4EAF8"))
        cap_g.setColorAt(1.0, QColor("#8D9BBD"))
        p.setBrush(cap_g)
        p.drawRoundedRect(cap, 2.2, 2.2)

        # 玻璃外壳
        body_r = QRectF(x, y, bw, bh)
        body_p = QPainterPath()
        body_p.addRoundedRect(body_r, 8.5, 8.5)
        shell_g = QLinearGradient(body_r.left(), body_r.top(), body_r.right(), body_r.bottom())
        shell_g.setColorAt(0.0, QColor(255, 255, 255, 215))
        shell_g.setColorAt(1.0, QColor(228, 236, 255, 145))
        p.fillPath(body_p, shell_g)

        # 内部液态能量柱
        inner = body_r.adjusted(3.6, 3.8, -3.6, -3.8)
        level = inner.height() * 0.72
        liq_r = QRectF(inner.left(), inner.bottom() - level, inner.width(), level)
        grad = QLinearGradient(liq_r.left(), liq_r.top(), liq_r.right(), liq_r.bottom())
        grad.setColorAt(0.0, QColor(theme.ACCENT_2))
        grad.setColorAt(0.55, QColor(theme.ACCENT))
        grad.setColorAt(1.0, QColor("#4A90F7"))
        p.setPen(Qt.NoPen)
        p.setBrush(grad)
        p.drawRoundedRect(liq_r, 5.0, 5.0)

        # 液面顶部亮斑
        p.setBrush(QColor(255, 255, 255, 115))
        p.drawRoundedRect(QRectF(liq_r.left() + 2.0, liq_r.top() + 1.5, liq_r.width() - 4.0, 3.0), 1.5, 1.5)

        # 刻度细线
        p.setPen(QPen(QColor(255, 255, 255, 125), 0.9))
        for frac in (0.34, 0.67):
            yy = inner.bottom() - inner.height() * frac
            p.drawLine(QPointF(inner.left() + 2, yy), QPointF(inner.right() - 2, yy))

        # 左侧竖向圆柱高光带
        p.save()
        p.setClipPath(body_p)
        gl = QLinearGradient(body_r.left(), 0, body_r.left() + bw * 0.42, 0)
        gl.setColorAt(0.0, QColor(255, 255, 255, 145))
        gl.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillRect(QRectF(body_r.left(), body_r.top(), bw * 0.42, bh), gl)
        p.restore()

        # 外壳镜面双层边框
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(68, 84, 132, 62), 1.0))
        p.drawRoundedRect(body_r, 8.5, 8.5)
        p.setPen(QPen(QColor(255, 255, 255, 235), 1.1))
        p.drawRoundedRect(body_r.adjusted(0.8, 0.8, -0.8, -0.8), 7.7, 7.7)
        p.end()


class GlassSurface(QFrame):
    """弹窗与弹出菜单的 iOS 26 液态玻璃面板：极光底、柔光斑、多层折射亮边、可拖动。"""

    def __init__(self, parent=None, radius: int = 24, draggable: bool = True):
        super().__init__(parent)
        self._radius = radius
        self._draggable = draggable
        self._drag: QPoint | None = None
        self.setAttribute(Qt.WA_StyledBackground, False)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(0.8, 0.8, -0.8, -0.8)
        path = QPainterPath()
        path.addRoundedRect(r, self._radius, self._radius)

        p.save()
        p.setClipPath(path)
        theme.draw_aurora_backdrop(p, r, phase=0.55, intensity=0.82)
        p.restore()

        theme.draw_liquid_glass(
            p,
            r,
            radius=self._radius,
            strength=1.18,
            shadow=False,
            rim_boost=1.12,
        )
        p.end()

    def mousePressEvent(self, event):
        if self._draggable and event.button() == Qt.LeftButton:
            self._drag = event.globalPosition().toPoint() - self.window().frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._draggable and self._drag is not None and (event.buttons() & Qt.LeftButton):
            self.window().move(event.globalPosition().toPoint() - self._drag)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag = None
        super().mouseReleaseEvent(event)


class _MenuRowButton(QPushButton):
    """液态玻璃导出下拉菜单行按钮（带图标徽章、主标题、微副标题）。"""

    def __init__(self, title: str, subtitle: str, icon_name: str, accent: str, parent=None):
        super().__init__(title, parent)
        self._title = title
        self._subtitle = subtitle
        self._icon = icon_name
        self._accent = QColor(accent)
        self._hover = 0.0
        self.setFixedHeight(48)
        self.setCursor(Qt.PointingHandCursor)
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(140)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self._anim.valueChanged.connect(lambda v: (setattr(self, "_hover", float(v)), self.update()))

    def enterEvent(self, ev):
        self._anim.stop()
        self._anim.setStartValue(self._hover)
        self._anim.setEndValue(1.0)
        self._anim.start()
        super().enterEvent(ev)

    def leaveEvent(self, ev):
        self._anim.stop()
        self._anim.setStartValue(self._hover)
        self._anim.setEndValue(0.0)
        self._anim.start()
        super().leaveEvent(ev)

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        r = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)

        if self._hover > 0.01:
            c = self._accent
            bg = QLinearGradient(r.topLeft(), r.bottomRight())
            bg.setColorAt(0.0, QColor(255, 255, 255, int(165 * self._hover)))
            bg.setColorAt(1.0, QColor(c.red(), c.green(), c.blue(), int(32 * self._hover)))
            p.setPen(QPen(QColor(255, 255, 255, int(225 * self._hover)), 0.9))
            p.setBrush(bg)
            p.drawRoundedRect(r, 12.0, 12.0)

        ic = self._accent
        box = QRectF(r.left() + 10.0, r.center().y() - 15.0, 30.0, 30.0)
        p.setPen(QPen(QColor(ic.red(), ic.green(), ic.blue(), int(60 + 50 * self._hover)), 0.8))
        p.setBrush(QColor(ic.red(), ic.green(), ic.blue(), int(24 + 18 * self._hover)))
        p.drawRoundedRect(box, 9.0, 9.0)
        theme.draw_icon(p, self._icon, box.adjusted(6.5, 6.5, -6.5, -6.5), ic, pen_w=1.55)

        p.setFont(theme.make_font(12.5, QFont.DemiBold))
        p.setPen(QColor(theme.INK))
        p.drawText(QRectF(box.right() + 10.0, r.top() + 7.0, r.width() - 56.0, 18.0), Qt.AlignLeft | Qt.AlignVCenter, self._title)

        p.setFont(theme.make_font(10.2, QFont.Normal))
        p.setPen(QColor(theme.MUT))
        p.drawText(QRectF(box.right() + 10.0, r.top() + 25.0, r.width() - 56.0, 15.0), Qt.AlignLeft | Qt.AlignVCenter, self._subtitle)
        p.end()


class ExportMenu(QWidget):
    """自绘 液态玻璃导出下拉菜单（带投影与平滑滑入动效）。"""

    def __init__(self, parent=None):
        super().__init__(parent, Qt.Popup | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setFixedWidth(244)
        self._pop_anim = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 8, 10, 14)

        surface = GlassSurface(self, radius=17, draggable=False)
        shadow = QGraphicsDropShadowEffect(surface)
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 6)
        shadow.setColor(QColor(42, 56, 104, 62))
        surface.setGraphicsEffect(shadow)
        outer.addWidget(surface)

        lay = QVBoxLayout(surface)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(3)
        self.btn_png = self._row("导出 PNG 图片", "2.5× 液态玻璃长图报告", "image", theme.ACCENT)
        self.btn_pdf = self._row("导出 PDF 报告", "最新版高清检测报告", "pdf", theme.GOOD)
        lay.addWidget(self.btn_png)
        lay.addWidget(make_rule())
        lay.addWidget(self.btn_pdf)

    def _row(self, text: str, sub: str = "", icon: str = "image", accent: str = theme.ACCENT) -> QPushButton:
        return _MenuRowButton(text, sub, icon, accent, self)

    def popup_animated(self):
        self.setWindowOpacity(0.0)
        end_pos = self.pos()
        self.move(end_pos.x(), end_pos.y() - 6)
        self.show()
        anim = QVariantAnimation(self)
        anim.setDuration(175)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.OutCubic)
        anim.valueChanged.connect(
            lambda v: (
                self.setWindowOpacity(float(v)),
                self.move(end_pos.x(), int(round(end_pos.y() - 6.0 * (1.0 - float(v))))),
            )
        )
        anim.start()
        self._pop_anim = anim


class _CloseCircleButton(QPushButton):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(28, 28)
        self.setCursor(Qt.PointingHandCursor)
        self._hov = False

    def enterEvent(self, ev):
        self._hov = True
        self.update()

    def leaveEvent(self, ev):
        self._hov = False
        self.update()

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setPen(QPen(QColor(255, 255, 255, 215 if self._hov else 150), 0.9))
        p.setBrush(QColor(255, 255, 255, 190 if self._hov else 105))
        p.drawEllipse(r)
        theme.draw_icon(p, "close", r.adjusted(7, 7, -7, -7), theme.INK if self._hov else theme.MUT, pen_w=1.65)
        p.end()


class GlassDialog(QDialog):
    """与主界面同款的 iOS 26 液态玻璃弹窗：无边框、大圆角、柔光底、投影、可拖动。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setModal(True)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 22, 24, 28)
        outer.setSpacing(0)

        self.surface = GlassSurface(self, radius=26)
        outer.addWidget(self.surface)

        shadow = QGraphicsDropShadowEffect(self.surface)
        shadow.setBlurRadius(40)
        shadow.setOffset(0, 10)
        shadow.setColor(QColor(46, 58, 106, 76))
        self.surface.setGraphicsEffect(shadow)

        self.body = QVBoxLayout(self.surface)
        self.body.setContentsMargins(28, 24, 28, 24)
        self.body.setSpacing(11)

        self.btn_close = _CloseCircleButton(self.surface)
        self.btn_close.clicked.connect(self.reject)
        self._faded = False
        self._fade_anim = None

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "btn_close"):
            self.btn_close.move(self.surface.width() - 42, 14)

    def showEvent(self, event):
        super().showEvent(event)
        parent = self.parentWidget()
        if parent is not None:
            geo = parent.window().geometry()
            self.move(geo.center() - self.rect().center())
        if not self._faded:
            self._faded = True
            end_pos = self.pos()
            self.setWindowOpacity(0.0)
            self.move(end_pos.x(), end_pos.y() + 10)
            anim = QVariantAnimation(self)
            anim.setDuration(220)
            anim.setStartValue(0.0)
            anim.setEndValue(1.0)
            anim.setEasingCurve(QEasingCurve.OutCubic)
            anim.valueChanged.connect(
                lambda v: (
                    self.setWindowOpacity(float(v)),
                    self.move(end_pos.x(), int(round(end_pos.y() + 10.0 * (1.0 - float(v))))),
                )
            )
            anim.start()
            self._fade_anim = anim


def markdown_css() -> str:
    """Readable rich-text styles shared by the license and update-changelog viewers."""
    mono = theme.mono_font_family()
    return f"""
        body {{ color: #33415F; font-size: 12.5px; }}
        h1 {{ color: #172343; font-size: 19px; font-weight: 700; margin-top: 2px; margin-bottom: 10px; }}
        h2 {{ color: #22325A; font-size: 14.5px; font-weight: 700; margin-top: 15px; margin-bottom: 7px; }}
        h3 {{ color: #2D3D66; font-size: 13px; font-weight: 700; margin-top: 11px; margin-bottom: 5px; }}
        p {{ color: #33415F; font-size: 12.5px; margin-top: 4px; margin-bottom: 8px; }}
        li {{ color: #33415F; font-size: 12.5px; margin-top: 2px; margin-bottom: 1px; }}
        a {{ color: #4B5EE8; text-decoration: none; }}
        code {{ font-family: '{mono}'; font-size: 11.3px; color: #35456D; background-color: #EEF2FF; }}
        pre {{ font-family: '{mono}'; font-size: 11.3px; color: #33415F; background-color: #F3F6FF; padding: 8px; }}
        th {{ color: #1F2D50; font-size: 11.8px; font-weight: 700; background-color: #E9EEFF; padding: 5px 6px; border: 1px solid #D6DEF7; }}
        td {{ color: #33415F; font-size: 11.5px; padding: 5px 6px; border: 1px solid #DCE3F7; }}
        blockquote {{ color: #4C5B7A; margin-left: 10px; }}
    """


def style_markdown_viewer(viewer: QTextBrowser, object_name: str = "LicenseText") -> None:
    viewer.setObjectName(object_name)
    viewer.setReadOnly(True)
    viewer.setOpenLinks(False)
    viewer.setOpenExternalLinks(False)
    viewer.setFrameShape(QFrame.NoFrame)
    viewer.setMinimumHeight(260)
    viewer.setStyleSheet(
        f"QTextBrowser#{object_name} {{ background: transparent; border: none; padding: 2px 8px 6px 2px; "
        "color: #33415F; selection-background-color: rgba(90, 108, 246, 0.22); selection-color: #172343; }"
    )
    viewer.viewport().setAutoFillBackground(False)
    viewer.document().setDocumentMargin(4)


class LicenseDialog(GlassDialog):
    """与主界面同款的液态玻璃许可查看器：只读预览本地 Markdown / 纯文本文档。"""

    _DOC_HINTS = {
        "THIRD_PARTY_NOTICES.md": "第三方组件、开源许可与对应源码说明",
        "SOURCE_CODE.md": "源码获取、构建与 Qt / PySide6 替换说明",
        "LICENSE": "GPL-3.0-only 主许可证全文",
        "docs/THIRD_PARTY_INVENTORY.md": "Windows onedir 发布包第三方组件清单",
        "LICENSES/LGPL-3.0.txt": "GNU Lesser General Public License v3.0 全文",
        "LICENSES/GPL-3.0.txt": "GNU General Public License v3.0 全文",
    }

    @staticmethod
    def _md_css() -> str:
        return markdown_css()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("开源许可与第三方组件")
        self.resize(900, 660)
        self.setMinimumSize(780, 560)
        self.body.setContentsMargins(25, 21, 25, 21)
        self.body.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(12)
        header.addWidget(IconBadge("book", theme.ACCENT, 44))
        names = QVBoxLayout()
        names.setSpacing(1)
        title = text_label("开源许可与第三方组件")
        title.setStyleSheet("color:#172343;font-size:21px;font-weight:700;background:transparent;")
        names.addWidget(title)
        subtitle = text_label("BatteryScope Ultra  ·  GPL-3.0-only     /     Qt、PySide6 与 Shiboken6  ·  LGPLv3")
        subtitle.setWordWrap(True)
        subtitle.setStyleSheet(f"color:{theme.MUT};font-size:11.8px;background:transparent;")
        names.addWidget(subtitle)
        header.addLayout(names, 1)
        header.addWidget(Pill("只读", theme.GOOD, height=26))
        header.addSpacing(30)
        self.body.addLayout(header)

        selector_card = make_card(radius=16, strength=0.95)
        sel = QHBoxLayout(selector_card)
        sel.setContentsMargins(15, 9, 12, 10)
        sel.setSpacing(10)
        sel.addWidget(IconBadge("book", theme.ACCENT_2, 24))
        sel_names = QVBoxLayout()
        sel_names.setSpacing(1)
        sel_title = text_label("随包许可与源码文档", "CardTitle")
        sel_title.setStyleSheet(f"color:{theme.INK};font-size:12.8px;font-weight:700;background:transparent;")
        sel_names.addWidget(sel_title)
        sel_hint = text_label("仅读取本地原始文档，不联网获取", "Muted")
        sel_hint.setStyleSheet(f"color:{theme.MUT};font-size:11px;background:transparent;")
        sel_names.addWidget(sel_hint)
        sel.addLayout(sel_names, 1)
        self.menu = LiquidComboBox()
        self.menu.setObjectName("LicenseMenu")
        self.menu.setFixedSize(340, 35)
        self.menu.setToolTip("切换要查看的许可或源码说明文档")
        sel.addWidget(self.menu)
        self.body.addWidget(selector_card)

        viewer_card = make_card(radius=18, strength=0.98)
        frame = QVBoxLayout(viewer_card)
        frame.setContentsMargins(16, 10, 12, 12)
        frame.setSpacing(6)
        meta = QHBoxLayout()
        meta.setSpacing(10)
        self.file_label = text_label("", "Mono")
        self.file_label.setStyleSheet(
            f"color:{theme.INK};font-family:'{theme.mono_font_family()}';font-size:11.8px;font-weight:600;"
        )
        meta.addWidget(self.file_label, 1)
        self.hint_label = text_label("", "Muted")
        self.hint_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.hint_label.setWordWrap(True)
        self.hint_label.setStyleSheet(f"color:{theme.MUT};font-size:11px;")
        meta.addWidget(self.hint_label, 1)
        frame.addLayout(meta)
        frame.addWidget(make_rule())
        self.viewer = QTextBrowser()
        self.viewer.setObjectName("LicenseText")
        self.viewer.setReadOnly(True)
        self.viewer.setOpenLinks(False)
        self.viewer.setOpenExternalLinks(False)
        self.viewer.setFrameShape(QFrame.NoFrame)
        self.viewer.setMinimumHeight(280)
        self.viewer.setStyleSheet(
            "QTextBrowser#LicenseText { background: transparent; border: none; padding: 2px 8px 6px 2px; "
            "color: #33415F; selection-background-color: rgba(90, 108, 246, 0.22); selection-color: #172343; }"
        )
        self.viewer.viewport().setAutoFillBackground(False)
        self.viewer.document().setDocumentMargin(4)
        frame.addWidget(self.viewer, 1)
        self.body.addWidget(viewer_card, 1)

        footer = QHBoxLayout()
        footer.setContentsMargins(2, 2, 0, 0)
        note = text_label("文档随发布包提供；如与最新仓库文本不一致，以对应版本标签中的文件为准。", "Muted")
        note.setWordWrap(True)
        note.setStyleSheet(f"color:{theme.MUT};font-size:11px;")
        footer.addWidget(note, 1)
        footer.addWidget(button("关闭", "check", self.accept, True, 36))
        self.body.addLayout(footer)

        directory = charge.APP_DIR
        files = [directory / name for name in (
            "THIRD_PARTY_NOTICES.md", "SOURCE_CODE.md", "LICENSE", "docs/THIRD_PARTY_INVENTORY.md",
            "LICENSES/LGPL-3.0.txt", "LICENSES/GPL-3.0.txt")]
        files.extend(p for p in sorted((directory / "LICENSES").rglob("*"))
                     if p.is_file() and p not in files and p.suffix.lower() in (".txt", ".md", ".json"))
        self.files = files
        self._rel_names = [p.relative_to(directory).as_posix() for p in files]
        self.menu.addItems(self._rel_names)
        self.menu.currentIndexChanged.connect(self._display)
        self._display(0)

    def _display(self, index):
        if not 0 <= index < len(self.files):
            return
        path = self.files[index]
        rel = self._rel_names[index]
        self.file_label.setText(rel)
        self.hint_label.setText(self._DOC_HINTS.get(rel, "第三方组件许可文本"))
        try:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            text = ""
        if not text:
            self.viewer.setHtml(
                '<div style="color:#4B5A78;font-size:13px;padding:18px 6px;">无法读取本地文档，请完整解压发布包后再试。</div>'
            )
            return
        if path.suffix.lower() == ".md":
            self.viewer.document().setDefaultStyleSheet(self._md_css())
            self.viewer.setMarkdown(text)
        else:
            mono = theme.mono_font_family()
            self.viewer.setHtml(
                f'<pre style="font-family:\'{mono}\'; font-size:11.5px; color:#33415F; '
                'white-space:pre-wrap; margin:0;">' + escape(text) + "</pre>"
            )
        self.viewer.verticalScrollBar().setValue(0)


class UpdateDialog(GlassDialog):
    """玻璃更新弹窗：发现新版本、已是最新版本、或更新后首次启动的完整更新日志。"""

    def __init__(self, *, mode: str, current_version: str, target: dict | None = None,
                 info: dict | None = None, parent=None):
        super().__init__(parent)
        self.mode = mode
        self.choice = "later"
        self.target = target or {}
        self.info = info or {}
        notes = []
        self.is_delta = False
        reason = str(self.info.get("reason") or "")
        old_ver = None
        size_bytes = 0
        if mode == "prompt":
            ver = str(self.target.get("version") or "")
            self.version = ver
            old_ver = str(current_version)
            notes = list(self.target.get("notes") or [])
            if not notes and self.target.get("body"):
                notes = [{"version": ver, "text": str(self.target.get("body"))}]
            heading = f"发现新版本 · BatteryScope Ultra V{ver}"
            pkg = self.target.get("package") or {}
            self.is_delta = pkg.get("kind") == "delta"
            size_bytes = int(pkg.get("size") or (self.target.get("zip_asset") or {}).get("size") or 0)
            subtitle = "完整更新日志已就绪；确认后自动下载、校验并原位覆盖安装，保留 data 与本机记录。"
            pill_text, pill_color = "发现新版本", theme.ACCENT
            badge_icon, badge_c1, badge_c2 = "spark", "#5A6CF6", "#9A6DF7"
            meta_hint = ("完整更新日志 · 增量更新仅下载变化文件，无需访问 GitHub 或配置代理"
                         if self.is_delta else "完整更新日志 · 无需访问 GitHub 或配置代理")
            footer_note = ("点击「立即更新」后仅下载变化的文件并校验，更新助手只替换这些文件，保留其余运行库与 data/；失败自动回滚旧版本。"
                           if self.is_delta else
                           "点击「立即更新」后会自动下载并校验安装包，退出并通过更新助手在原目录覆盖程序文件；失败会自动恢复旧版本。")
            self.release_url = str(self.target.get("html_url") or
                                   f"https://github.com/Komorebi-Luna/BatteryScope_Ultra/releases/tag/v{ver}")
            win_title = f"发现新版本 · BatteryScope Ultra V{ver}"
        elif mode == "updated":
            from_ver = self.info.get("from_version")
            to_ver = str(self.info.get("to_version") or current_version)
            self.version = to_ver
            old_ver = str(from_ver) if from_ver else None
            notes = list(self.info.get("notes") or [])
            if reason == "first_run":
                heading = f"欢迎使用 · BatteryScope Ultra V{to_ver}"
                subtitle = "首次启动  ·  以下是本版本的完整更新日志"
                pill_text, pill_color = "首次启动", theme.ACCENT
                badge_icon, badge_c1, badge_c2 = "spark", "#5A6CF6", "#9A6DF7"
                meta_hint = "完整更新日志 · 首次启动显示一次"
                footer_note = "首次启动显示完整更新日志；关闭后不再重复弹出，后续新版本可在左下角「检查更新」查看。"
                win_title = f"新版本更新日志 · V{to_ver}"
            else:
                heading = f"已更新至 BatteryScope Ultra V{to_ver}"
                subtitle = (f"从 V{old_ver} 升级到 V{to_ver}  ·  以下是本次完整更新日志" if old_ver
                            else f"当前版本 V{to_ver}  ·  以下是本次完整更新日志")
                pill_text, pill_color = "更新完成", theme.GOOD
                badge_icon, badge_c1, badge_c2 = "check", "#1CA48E", "#58C9AF"
                meta_hint = "完整更新日志 · 仅更新后首次启动显示"
                footer_note = "更新日志已保存在安装包 docs 目录；关闭后不再重复弹出，后续可在左下角「检查更新」查看。"
                win_title = f"已更新至 V{to_ver}"
            self.release_url = f"https://github.com/Komorebi-Luna/BatteryScope_Ultra/releases/tag/v{to_ver}"
        else:
            self.version = str(current_version)
            heading = f"已是最新版本 · BatteryScope Ultra V{self.version}"
            subtitle = "当前已安装最新正式版本，无需更新。"
            pill_text, pill_color = "已是最新", theme.GOOD
            badge_icon, badge_c1, badge_c2 = "check", "#1CA48E", "#58C9AF"
            meta_hint = "版本信息"
            footer_note = "更新来源：GitHub Releases（内置 CDN 与镜像线路）；可在设置中关闭启动时自动检查。"
            self.release_url = "https://github.com/Komorebi-Luna/BatteryScope_Ultra/releases"
            win_title = "已是最新版本"

        self.notes_text = updater.combine_notes(notes) if notes else ""
        if mode == "latest":
            self.notes_text = f"# 已是最新版本\n\n当前版本：**BatteryScope Ultra V{self.version}**\n\n未发现可用的新版本。"
        if not self.notes_text:
            self.notes_text = f"# BatteryScope Ultra V{self.version} 更新日志\n\n未获取到更新说明文本。"

        self.setWindowTitle(win_title)
        self.resize(940, 700)
        self.setMinimumSize(830, 590)
        self.body.setContentsMargins(25, 20, 25, 20)
        self.body.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(13)
        header.addWidget(UpdateSparkBadge(badge_icon, badge_c1, badge_c2, 52))
        names = QVBoxLayout()
        names.setSpacing(2)
        title = text_label(heading)
        title.setWordWrap(True)
        title.setStyleSheet("color:#172343;font-size:21px;font-weight:700;background:transparent;")
        names.addWidget(title)
        sub = text_label(subtitle, "Muted")
        sub.setWordWrap(True)
        sub.setStyleSheet(f"color:{theme.MUT};font-size:11.8px;background:transparent;")
        names.addWidget(sub)
        header.addLayout(names, 1)
        header.addWidget(Pill(pill_text, pill_color, height=26))
        header.addSpacing(30)
        self.body.addLayout(header)

        version_card = make_card(radius=18, strength=1.05, elevated=True)
        vb = QVBoxLayout(version_card)
        vb.setContentsMargins(16, 11, 16, 12)
        vb.setSpacing(8)

        def ver_chip(text: str, primary: bool = False) -> QLabel:
            lbl = QLabel(text)
            if primary:
                lbl.setStyleSheet(
                    "color:#FFFFFF;background:qlineargradient(x1:0,y1:0,x2:1,y2:1,"
                    "stop:0 #5A6CF6,stop:1 #8E6DF7);border:1px solid rgba(255,255,255,0.58);"
                    "border-radius:10px;padding:4px 13px;font-size:13px;font-weight:700;"
                )
            else:
                lbl.setStyleSheet(
                    f"color:{theme.INK2};background:rgba(255,255,255,0.64);"
                    "border:1px solid rgba(255,255,255,0.95);border-radius:10px;"
                    "padding:4px 11px;font-size:12.5px;font-weight:600;"
                )
            return lbl

        vrow = QHBoxLayout()
        vrow.setSpacing(8)
        if old_ver and old_ver != self.version:
            vrow.addWidget(ver_chip(f"V{old_ver}", False))
            arrow = QLabel("→")
            arrow.setStyleSheet("color:#6B78A8;font-size:15px;font-weight:700;padding:0 2px;background:transparent;")
            vrow.addWidget(arrow)
        vrow.addWidget(ver_chip(f"V{self.version}", True))
        vrow.addStretch(1)
        if mode == "prompt" and size_bytes:
            size_lbl = QLabel((f"增量更新 {size_bytes / 1048576:.1f} MB" if self.is_delta
                               else f"安装包 {size_bytes / 1048576:.1f} MB"))
            size_lbl.setStyleSheet(
                f"color:{theme.ACCENT};background:rgba(90,108,246,0.10);"
                "border:1px solid rgba(90,108,246,0.24);border-radius:10px;"
                "padding:4px 10px;font-size:11px;font-weight:600;"
            )
            vrow.addWidget(size_lbl)
        elif mode == "latest":
            l_lbl = QLabel("已是最新正式版")
            l_lbl.setStyleSheet(
                f"color:{theme.GOOD};background:rgba(20,155,140,0.11);"
                "border:1px solid rgba(20,155,140,0.22);border-radius:10px;"
                "padding:4px 10px;font-size:11px;font-weight:600;"
            )
            vrow.addWidget(l_lbl)
        else:
            is_first = reason == "first_run"
            d_lbl = QLabel("完整更新日志" if is_first else "已原位覆盖")
            tone = theme.ACCENT if is_first else theme.GOOD
            bg = "rgba(90,108,246,0.10)" if is_first else "rgba(20,155,140,0.11)"
            bd = "rgba(90,108,246,0.24)" if is_first else "rgba(20,155,140,0.22)"
            d_lbl.setStyleSheet(
                f"color:{tone};background:{bg};border:1px solid {bd};border-radius:10px;"
                "padding:4px 10px;font-size:11px;font-weight:600;"
            )
            vrow.addWidget(d_lbl)
        vb.addLayout(vrow)
        info_hint = text_label(meta_hint, "Muted")
        info_hint.setWordWrap(True)
        info_hint.setStyleSheet(f"color:{theme.MUT};font-size:11.2px;background:transparent;")
        vb.addWidget(info_hint)
        self.body.addWidget(version_card)

        viewer_card = make_card(radius=18, strength=0.98)
        frame = QVBoxLayout(viewer_card)
        frame.setContentsMargins(16, 10, 12, 12)
        frame.setSpacing(6)
        meta = QHBoxLayout()
        meta.setSpacing(9)
        meta.addWidget(IconBadge("book", theme.ACCENT_2, 22))
        self.log_label = text_label("完整更新日志", "CardTitle")
        self.log_label.setStyleSheet(f"color:{theme.INK};font-size:12.8px;font-weight:700;background:transparent;")
        meta.addWidget(self.log_label, 0)
        meta.addStretch(1)
        self.version_count = text_label("", "Muted")
        self.version_count.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.version_count.setStyleSheet(f"color:{theme.MUT};font-size:11px;")
        meta.addWidget(self.version_count)
        frame.addLayout(meta)
        frame.addWidget(make_rule())
        self.viewer = QTextBrowser()
        style_markdown_viewer(self.viewer, "UpdateChangelog")
        self.viewer.setMinimumHeight(270)
        self.viewer.document().setDefaultStyleSheet(markdown_css())
        self.viewer.setMarkdown(self.notes_text)
        names_in_notes = [n for n in (notes or []) if str(n.get("version") or "")]
        if len(names_in_notes) > 1:
            self.version_count.setText(f"共 {len(names_in_notes)} 个版本 · 只读 · 可滚动")
        else:
            self.version_count.setText("只读 · 可滚动")
        frame.addWidget(self.viewer, 1)
        self.body.addWidget(viewer_card, 1)

        footer = QHBoxLayout()
        footer.setContentsMargins(2, 2, 0, 0)
        footer.setSpacing(8)
        note = text_label(footer_note, "Muted")
        note.setWordWrap(True)
        note.setStyleSheet(f"color:{theme.MUT};font-size:11px;")
        footer.addWidget(note, 1)
        if mode == "prompt":
            self.btn_later = button("稍后", "info", lambda: self._choose("later"), height=36)
            self.btn_skip = button("跳过此版本", "close", lambda: self._choose("skip"), height=36)
            self.btn_update = button("立即更新", "bolt", lambda: self._choose("update"), True, 36)
            footer.addWidget(self.btn_later)
            footer.addWidget(self.btn_skip)
            footer.addWidget(self.btn_update)
        else:
            self.btn_page = button("查看发布页", "export", self._open_release_page, height=36)
            self.btn_ok = button("知道了", "check", lambda: self._choose("ok"), True, 36)
            footer.addWidget(self.btn_page)
            footer.addWidget(self.btn_ok)
        self.body.addLayout(footer)

    def _choose(self, choice: str):
        self.choice = choice
        self.accept()

    def _open_release_page(self):
        if self.release_url:
            QDesktopServices.openUrl(QUrl(self.release_url))


class UpdateProgressDialog(GlassDialog):
    """Download / verify / staging progress with cancel support."""

    cancelled = Signal()

    def __init__(self, version: str, parent=None):
        super().__init__(parent)
        self.version = str(version)
        self._running = True
        self._cancelled = False
        self.setWindowTitle(f"正在更新 · BatteryScope Ultra V{self.version}")
        self.resize(580, 350)
        self.setMinimumWidth(540)
        self.body.setContentsMargins(25, 21, 25, 21)
        self.body.setSpacing(12)

        header = QHBoxLayout()
        header.setSpacing(12)
        header.addWidget(UpdateSparkBadge("refresh", "#5A6CF6", "#9A6DF7", 50))
        names = QVBoxLayout()
        names.setSpacing(1)
        title = text_label(f"正在更新到 BatteryScope Ultra V{self.version}")
        title.setWordWrap(True)
        title.setStyleSheet("color:#172343;font-size:20px;font-weight:700;background:transparent;")
        names.addWidget(title)
        sub = text_label("下载并校验安装包，完成后自动退出、覆盖程序文件并重启。", "Muted")
        sub.setWordWrap(True)
        sub.setStyleSheet(f"color:{theme.MUT};font-size:11.8px;background:transparent;")
        names.addWidget(sub)
        header.addLayout(names, 1)
        header.addSpacing(30)
        self.body.addLayout(header)

        card = make_card(radius=18, strength=0.98)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)
        self.status = text_label("准备中…", "Dim")
        self.status.setWordWrap(True)
        self.status.setStyleSheet(f"color:{theme.INK};font-size:13px;font-weight:600;")
        lay.addWidget(self.status)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(10)
        self.bar.setStyleSheet(
            "QProgressBar { background: rgba(255,255,255,0.55); border: 1px solid rgba(255,255,255,0.92); "
            "border-radius: 6px; }"
            "QProgressBar::chunk { background: qlineargradient(x1:0, y1:0, x2:1, y2:0, "
            "stop:0 #5A6CF6, stop:1 #8E6DF7); border-radius: 5px; }"
        )
        lay.addWidget(self.bar)
        self.detail = text_label("", "Muted")
        self.detail.setStyleSheet(f"color:{theme.MUT};font-size:11.5px;")
        lay.addWidget(self.detail)
        note = text_label("更新期间请保持网络连接，支持断点续传。校验或自检失败时会自动恢复旧版本；data 目录不会删除。", "Muted")
        note.setWordWrap(True)
        note.setStyleSheet(f"color:{theme.MUT};font-size:11.2px;line-height:150%;")
        lay.addWidget(note)
        self.body.addWidget(card, 1)

        footer = QHBoxLayout()
        footer.setContentsMargins(2, 2, 0, 0)
        footer.addStretch(1)
        self.btn_cancel = button("取消", "close", self._cancel, height=34)
        footer.addWidget(self.btn_cancel)
        self.body.addLayout(footer)

    def on_progress(self, data):
        if not isinstance(data, dict) or self._cancelled:
            return
        label = str(data.get("label") or "")
        if label:
            self.status.setText(label)
        done, total = data.get("done"), data.get("total")
        if isinstance(done, int) and done >= 0 and isinstance(total, int) and total > 0:
            self.bar.setRange(0, 100)
            self.bar.setValue(min(100, int(done * 100 / total)))
            self.detail.setText(f"{done / 1048576:.1f} / {total / 1048576:.1f} MB")
        else:
            self.bar.setRange(0, 0)
            self.detail.setText("")

    def _cancel(self):
        if self._cancelled:
            return
        self._cancelled = True
        self.btn_cancel.setEnabled(False)
        self.status.setText("正在取消…")
        self.bar.setRange(0, 0)
        self.cancelled.emit()

    def finish(self):
        self._running = False
        self.accept()

    def closeEvent(self, event):
        if self._running:
            self._cancel()
            event.ignore()
            return
        super().closeEvent(event)


class WirelessDialog(GlassDialog):
    """Wireless operations run on one cancellable worker, including mDNS polling."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"无线调试 · BatteryScope Ultra V{APP_VERSION}")
        self.setFixedWidth(730)
        self.body.setContentsMargins(25, 19, 25, 19)
        self.body.setSpacing(9)
        self.target = ""
        self.changed = False
        self.worker = None
        self.pending = None
        self.closing = False
        self.mode = -1
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self._tick)

        header = QHBoxLayout()
        header.setSpacing(12)
        header.addWidget(IconBadge("wifi", theme.ACCENT, 44))
        names = QVBoxLayout()
        names.setSpacing(1)
        title = text_label("无线调试")
        title.setStyleSheet("color:#172343;font-size:21px;font-weight:700")
        names.addWidget(title)
        subtitle = text_label("让手机和电脑接入同一可信网络，在开发者选项中开启无线调试。")
        subtitle.setStyleSheet("color:#485977;font-size:12px;")
        names.addWidget(subtitle)
        header.addLayout(names, 1)
        self.state = Pill("正在查找", theme.ACCENT)
        header.addWidget(self.state)
        header.addSpacing(28)
        self.body.addLayout(header)
        self.body.addSpacing(4)
        self.tabs = WirelessTabs()
        self.tabs.selected.connect(self.switch)
        self.body.addWidget(self.tabs)
        self.stack = QStackedWidget()
        panel = make_card(radius=23, strength=.93)
        frame = QVBoxLayout(panel)
        frame.setContentsMargins(16, 14, 18, 17)
        frame.setSpacing(3)
        frame.addWidget(self.stack)
        self.body.addWidget(panel)
        self.qr = PairingImage()
        page = QWidget()
        row = QHBoxLayout(page)
        row.setContentsMargins(6, 5, 6, 5)
        row.setSpacing(27)
        row.addWidget(self.qr)
        steps = QVBoxLayout()
        steps.addStretch()
        steps.setSpacing(10)
        steps.addWidget(text_label("用手机扫描二维码", "H2"))
        hint = text_label("在「无线调试」中点「使用二维码配对设备」，用系统扫码框扫描左侧二维码。", "Dim")
        hint.setWordWrap(True)
        steps.addWidget(hint)
        self.countdown = text_label("", "Muted")
        steps.addWidget(self.countdown)
        self.regenerate = button("刷新二维码", "refresh", lambda: self.switch(0), height=36)
        steps.addWidget(self.regenerate, 0, Qt.AlignLeft)
        steps.addStretch()
        row.addLayout(steps, 1)
        self.stack.addWidget(page)
        self.code = QLineEdit()
        self.code.setMaxLength(6)
        self.code.setEchoMode(QLineEdit.Password)
        self.code.setPlaceholderText("六位配对码")
        self.code.setFixedWidth(115)
        self.code.returnPressed.connect(self._submit)
        self.fields = {}
        self.lists = {}
        for index, caption, tip in (
                (1, "输入六位配对码", "在手机上点「使用配对码配对设备」，保持弹窗开启并核对配对地址。"),
                (2, "连接你的手机", "从列表中选择设备，或输入「无线调试」主页的 IP 地址和端口。")):
            page = QWidget()
            group = QHBoxLayout(page)
            group.setContentsMargins(0, 0, 2, 0)
            group.setSpacing(13)
            group.addWidget(RadioArt(index == 1))
            box = QVBoxLayout()
            group.addLayout(box, 1)
            box.setContentsMargins(0, 4, 2, 4)
            box.setSpacing(9)
            box.addStretch()
            box.addWidget(text_label(caption, "H2"))
            help_text = text_label(tip, "Dim")
            help_text.setWordWrap(True)
            box.addWidget(help_text)
            box.addSpacing(5)
            top = QHBoxLayout()
            combo = self.lists[index] = LiquidComboBox()
            combo.setFixedHeight(39)
            combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.activated.connect(self._select)
            top.addWidget(combo, 1)
            top.addWidget(button("刷新列表", "refresh", self._discover, height=37))
            box.addLayout(top)
            line = QHBoxLayout()
            addr = self.fields[index] = QLineEdit()
            addr.setPlaceholderText("配对 IP:端口" if index == 1 else "连接 IP:端口")
            addr.setMinimumWidth(159)
            addr.returnPressed.connect(self._submit)
            line.addWidget(addr, 1)
            if index == 1:
                line.addWidget(self.code)
            else:
                self.drop = button("断开", "close", self._disconnect, height=39)
                self.drop.setToolTip("只断开选中的无线连接，保留手机配对授权")
                line.addWidget(self.drop)
                addr.textEdited.connect(self._manual)
            submit = button("配对并连接" if index == 1 else "连接设备", "wifi", self._submit, True, 39)
            if index == 2:
                self.use = submit
            line.addWidget(submit)
            box.addLayout(line)
            box.addStretch()
            self.stack.addWidget(page)

        self.status = text_label("")
        self.status.setWordWrap(True)
        self.status.setFixedHeight(40)
        frame.addWidget(self.status)
        support = QHBoxLayout()
        support.setContentsMargins(6, 0, 5, 0)
        support.setSpacing(10)
        support.addWidget(IconBadge("info", "#5471D6", 26))
        compat = text_label("Android 11 及以上手机支持系统无线配对，需厂商开放入口。Android 10 及以下请用 USB。\n关闭软件不会撤销授权。用完请关闭无线调试，或在手机的「已配对的设备」中选择忘记。")
        compat.setWordWrap(True)
        compat.setStyleSheet("font-size:12px;color:#465671;")
        support.addWidget(compat, 1)
        self.body.addLayout(support)
        for b in self.findChildren(QPushButton):
            b.setAutoDefault(False)
            b.setDefault(False)
        self.drop.setEnabled(False)
        self.stack.setCurrentIndex(2)
        self.tabs.choose(2)
        self.mode = 2

    def showEvent(self, event):
        super().showEvent(event)
        self._discover()

    def _notice(self, message, color=theme.INK2):
        self.status.setStyleSheet(f"font-size:12px;color:{color};padding:1px 12px;"
                                  "background:rgba(110,128,225,0.09);border:1px solid rgba(255,255,255,0.8);border-radius:12px;")
        self.status.setText(message)

    def _tick(self):
        remaining = max(0, int(math.ceil(self.expiry - time.monotonic())))
        self.countdown.setText(f"二维码有效期  {remaining // 60:02d}:{remaining % 60:02d}")
        if not remaining:
            self.qr.setText("已过期")
            self.timer.stop()

    def switch(self, index):
        self.tabs.choose(index)
        if self.worker:
            self.pending = index
            self.worker.stop()
            return
        self.code.clear()
        self.mode = index
        self.stack.setCurrentIndex(index)
        if index == 0:
            name, secret = wireless.qr_credentials()
            self.qr.render_code(name, secret)
            self.expiry = time.monotonic() + 120
            self._tick()
            self.timer.start()
            self._start("pair_qr", "等待手机扫码。若扫码后无响应，请改用「配对码」。", name, secret)
        else:
            self._discover()

    def _discover(self):
        self._start("discover", "正在查找局域网内的无线调试设备…")

    def _start(self, action, message, *args):
        if self.worker or self.closing:
            return
        self._notice(message)
        self.state.set("等待扫码" if action == "pair_qr" else "处理中", theme.ACCENT)
        self.state.start_pulse()
        self.tabs.setEnabled(action in ("pair_qr", "discover"))
        self.stack.setEnabled(action == "pair_qr")
        self.worker = WirelessWorker(action, *args)
        self.worker.progress.connect(self._progress)
        self.worker.finished.connect(self._finish)
        self.worker.start()

    def _progress(self, message):
        self.timer.stop()
        self.tabs.setEnabled(False)
        self.stack.setEnabled(False)
        self.qr.setText("已扫码")
        self.countdown.clear()
        self._notice(message, theme.GOOD)

    def _populate(self, services, devices):
        combo = self.lists[self.mode]
        combo.clear()
        seen = set()
        if self.mode == 2:
            for d in devices:
                serial = d["serial"]
                addr = next((s.endpoint for s in services if not s.pairing and
                             serial.rstrip(".") == s.name + wireless.TLS), "")
                if not addr and ":" in serial:
                    addr = serial
                if addr:
                    seen.add(addr)
                online = d["state"] == "device"
                label = "已连接" if online else "离线"
                identity = addr or serial.split(wireless.TLS)[0]
                combo.addItem(f"{label}  ·  {d['model'] or 'Android'}  ·  {identity}", (addr, serial, online))
        for s in services:
            if s.pairing == (self.mode == 1) and s.endpoint not in seen:
                seen.add(s.endpoint)
                label = "配对端口" if s.pairing else "连接端口"
                combo.addItem(f"{label}  ·  {s.endpoint}  ·  {s.name[:28]}", (s.endpoint, "", False))
        count = combo.count()
        if not count:
            combo.addItem("暂未发现设备，可手动填写下方地址")
        combo.setEnabled(count > 0)
        self._select(0)
        online = sum(d["state"] == "device" for d in devices) if self.mode == 2 else 0
        status = f"{online} 台在线" if online else f"发现 {count} 台" if count else "手动连接"
        self.state.set(status, theme.GOOD if count else theme.MUT)
        if self.mode == 1:
            self._notice("核对配对地址并输入六位配对码。" if count else "手机点「使用配对码配对设备」后刷新列表，也可以手动填写弹窗里的地址。")
        elif count:
            self._notice("首次连接请先扫码或输入配对码。已连接的手机可直接使用，断开后会保留配对授权。")
        else:
            self._notice("首次使用请切换到「扫码配对」或「配对码」。已配对时可手动输入连接地址。")

    def _select(self, idx):
        item = self.lists[self.mode].itemData(idx)
        self.fields[self.mode].setText(item[0] if item else "")
        self.drop.setEnabled(bool(item and item[1]))
        self.use.setText("使用设备" if item and item[2] else "连接设备")

    def _manual(self):
        self.lists[2].setCurrentIndex(-1)
        self.use.setText("连接设备")
        self.drop.setEnabled(False)

    def _submit(self):
        if self.worker or self.mode == 0:
            return
        item = self.lists[self.mode].currentData()
        if self.mode == 2 and item and item[2]:
            self.target = item[1]
            self.accept()
            return
        try:
            endpoint = wireless.address(self.fields[self.mode].text())
        except wireless.WirelessError as exc:
            self._notice(str(exc), theme.WARN_DEEP)
            return
        if self.mode == 1:
            code = self.code.text()
            if not re.fullmatch(r"[0-9]{6}", code):
                self._notice("请输入手机配对弹窗中的六位数字。", theme.WARN_DEEP)
                self.code.setFocus()
                return
            self.code.clear()
            self._start("pair_code", "正在配对，请保持手机配对窗口开启…", endpoint, code)
        else:
            self._start("connect", "正在连接并核对设备状态…", endpoint)

    def _disconnect(self):
        item = self.lists[2].currentData()
        if item and item[1]:
            self._start("disconnect", "正在断开选中的无线连接…", item[1])

    def _finish(self):
        worker, self.worker = self.worker, None
        worker.deleteLater()
        self.timer.stop()
        self.countdown.clear()
        self.state.stop_pulse()
        self.stack.setEnabled(True)
        self.tabs.setEnabled(True)
        if self.closing:
            super().reject()
            return
        if self.pending is not None:
            index, self.pending = self.pending, None
            self.qr.clear()
            self.switch(index)
            return
        if worker.error:
            if worker.paired:
                self.mode = 2
                self.stack.setCurrentIndex(2)
                self.tabs.choose(2)
                self.fields[2].clear()
                self._manual()
            self.qr.setText("请刷新二维码")
            self.state.set("已配对" if worker.paired else "请重试", theme.WARN_DEEP)
            self._notice(worker.error, theme.WARN_DEEP)
        elif worker.action == "discover":
            self._populate(*worker.result)
        elif worker.action == "disconnect":
            self.changed = True
            self._discover()
        else:
            self.target = worker.result
            self.accept()

    def reject(self):
        if self.worker:
            self.closing = True
            self.worker.stop()
            self._notice("正在取消本次操作…")
            return
        super().reject()


class CapacityDialog(GlassDialog):
    """两层弹窗：先给代号与搜索入口，查到后再选电芯类型并填容量。"""

    def __init__(self, model: str, parent=None, *, rated=None, typical=None, cells=0):
        super().__init__(parent)
        self.model = model or "未知机型"
        self.query = f"{self.model} 电池 典型容量 额定容量 mAh 单电芯还是双电芯"
        self.ai_prompt = f"帮我查询 {self.model} 的原厂电池规格，典型容量和额定容量分别是多少？电池是单电芯还是双电芯？"
        self.setWindowTitle("补充容量基准")
        self.setFixedWidth(576)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_lookup_page())
        self.stack.addWidget(self._build_input_page())
        self.body.addWidget(self.stack)

        rv = charge._positive_finite(rated)
        tv = charge._positive_finite(typical)
        if rv:
            self.in_rated.setText(f"{rv:g}")
        if tv:
            self.in_typical.setText(f"{tv:g}")
        self.cell_selector.set_value(cells)

    def _steps(self, active: int) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        for i, text in enumerate(("1  查规格", "2  填容量与电芯"), 1):
            is_act = i == active
            lbl = QLabel(text)
            if is_act:
                lbl.setStyleSheet(
                    f"color:{theme.ACCENT};background:rgba(90,108,246,0.13);"
                    "border:1px solid rgba(90,108,246,0.32);border-radius:11px;"
                    "padding:3px 11px;font-size:11px;font-weight:700;"
                )
            else:
                lbl.setStyleSheet(
                    f"color:{theme.MUT};background:rgba(255,255,255,0.45);"
                    "border:1px solid rgba(255,255,255,0.80);border-radius:11px;"
                    "padding:3px 11px;font-size:11px;font-weight:500;"
                )
            row.addWidget(lbl)
            if i == 1:
                sep = QLabel("›")
                sep.setStyleSheet(f"color:{theme.MUT_SOFT};font-size:13px;font-weight:600;")
                row.addWidget(sep)
        row.addStretch(1)
        return row

    def _hairline(self) -> QFrame:
        return make_rule()

    def _build_lookup_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        lay.addLayout(self._steps(1))
        lay.addSpacing(1)

        # 机型代号展示玻璃卡
        hero_box = GlassCard(radius=18, strength=0.98, interactive=False, pad=(1, 1, 1, 2))
        head = QHBoxLayout(hero_box)
        head.setContentsMargins(18, 11, 16, 10)
        head.setSpacing(12)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(text_label("机型代号", "CardTitle"))
        code = text_label(self.model[:22], "H1")
        code.setToolTip(self.model)
        code.setStyleSheet(
            f"color:{theme.ACCENT};font-family:'{theme.mono_font_family()}';"
            "font-size:26px;font-weight:700;letter-spacing:0.6px;"
        )
        col.addWidget(code)
        sub_m = text_label("本版本不内置机型库，先核对官网规格", "Muted")
        sub_m.setStyleSheet(f"color:{theme.MUT};font-size:11.2px;")
        col.addWidget(sub_m)
        head.addLayout(col, 1)
        head.addWidget(BatteryGlyph(), 0, Qt.AlignVCenter)
        lay.addWidget(hero_box)

        # 特色 AI 搜索卡片：醒目点击图标 + 靛紫渐变主按钮 + 复制提示
        ai_card = GlassCard(radius=20, strength=1.14, tint=theme.ACCENT, tint_alpha=16,
                            interactive=False, pad=(1, 1, 1, 3))
        ac = QVBoxLayout(ai_card)
        ac.setContentsMargins(16, 13, 16, 14)
        ac.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(11)
        top.addWidget(ClickBadge(44), 0, Qt.AlignVCenter)
        tcol = QVBoxLayout()
        tcol.setSpacing(3)
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        title = text_label("AI 一键查电池规格", "CardTitle")
        title.setStyleSheet(
            f"color:{theme.INK};font-size:14.2px;font-weight:800;background:transparent;"
            f"font-family:'{theme.ui_font_family()}';"
        )
        title_row.addWidget(title)
        chip = QLabel("自动复制 + 跳转")
        chip.setStyleSheet(
            f"color:{theme.ACCENT};background:rgba(90,108,246,0.12);"
            "border:1px solid rgba(90,108,246,0.26);border-radius:9px;"
            "padding:2px 8px;font-size:10px;font-weight:700;"
        )
        title_row.addWidget(chip)
        title_row.addStretch(1)
        tcol.addLayout(title_row)
        sub = text_label("一次查清：典型容量 · 额定容量 · 单电芯还是双电芯", "Muted")
        sub.setWordWrap(True)
        sub.setStyleSheet(
            f"color:{theme.MUT};font-size:11.4px;background:transparent;"
            f"font-family:'{theme.ui_font_family()}';"
        )
        tcol.addWidget(sub)
        top.addLayout(tcol, 1)
        ac.addLayout(top)

        ai_help = text_label("将覆盖剪贴板并打开第三方网页，需自行粘贴发送。请以厂商官方规格为准。", "Muted")
        ai_help.setWordWrap(True)
        ai_help.setStyleSheet(
            f"color:{theme.INK2};font-size:11.4px;line-height:150%;background:transparent;"
            f"font-family:'{theme.ui_font_family()}';"
        )
        ac.addWidget(ai_help)

        self._ai_btn = AISearchButton("使用千问网页版搜索")
        self._ai_btn.setToolTip("点击跳转到千问网页版，自动复制搜索词；粘贴到千问输入框发送即可。")
        self._ai_btn.clicked.connect(self._ai_search)
        ac.addWidget(self._ai_btn)

        self.copy_hint = text_label("", "Muted")
        self.copy_hint.setWordWrap(True)
        self.copy_hint.hide()
        ac.addWidget(self.copy_hint)
        lay.addWidget(ai_card)

        # 次要入口：手动复制搜索词
        manual_head = QHBoxLayout()
        manual_head.setSpacing(8)
        manual_lbl = text_label("或者手动复制搜索词", "Muted")
        manual_lbl.setStyleSheet(f"color:{theme.MUT};font-size:11.3px;font-weight:600;margin-left:2px;")
        manual_head.addWidget(manual_lbl)
        manual_head.addStretch(1)
        lay.addLayout(manual_head)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.query_edit = QLineEdit(self.query)
        self.query_edit.setReadOnly(True)
        self.query_edit.setCursorPosition(0)
        self.query_edit.setFixedHeight(36)
        row.addWidget(self.query_edit, 1)

        self._copy_btn = LiquidButton("复制", icon_name="copy", height=36)
        self._copy_btn.setObjectName("Ghost")
        self._copy_btn.clicked.connect(self._copy_query)
        row.addWidget(self._copy_btn)
        lay.addLayout(row)

        lay.addSpacing(2)
        actions = QHBoxLayout()
        skip = LiquidButton("暂时跳过", height=36)
        skip.setObjectName("Ghost")
        skip.clicked.connect(self.reject)
        actions.addWidget(skip)
        actions.addStretch(1)
        go = LiquidButton("我已查到，去填写", icon_name="bolt", height=36)
        go.setObjectName("Primary")
        go.clicked.connect(self._to_input)
        actions.addWidget(go)
        lay.addLayout(actions)
        return page

    def _build_input_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        lay.addLayout(self._steps(2))
        lay.addSpacing(2)
        lay.addWidget(text_label(f"填写容量与电芯 · {self.model}", "H2"))
        lay.addWidget(self._hairline())

        cell_head = QHBoxLayout()
        cell_head.setContentsMargins(0, 2, 0, 0)
        cell_head.setSpacing(8)
        cell_title = text_label("电芯类型", "CardTitle")
        cell_title.setStyleSheet(f"color:{theme.INK};font-size:13.2px;font-weight:700;")
        cell_head.addWidget(cell_title)
        req = QLabel("必选")
        req.setStyleSheet(
            f"color:{theme.ACCENT};background:rgba(90,108,246,0.12);"
            "border:1px solid rgba(90,108,246,0.28);border-radius:9px;"
            "padding:2px 9px;font-size:10.5px;font-weight:700;"
        )
        cell_head.addWidget(req)
        cell_head.addStretch(1)
        lay.addLayout(cell_head)

        self.cell_selector = CellSelector()
        lay.addWidget(self.cell_selector)
        cell_hint = text_label(
            "影响按单节电压换算的电压和功率，不影响电池健康度。拿不准请用「使用千问网页版搜索」查询。",
            "Muted",
        )
        cell_hint.setWordWrap(True)
        cell_hint.setStyleSheet(f"color:{theme.MUT};font-size:11.2px;line-height:145%;")
        lay.addWidget(cell_hint)

        lay.addSpacing(2)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(9)
        grid.addWidget(text_label("典型容量 (mAh)", "Dim"), 0, 0)
        self.in_typical = QLineEdit()
        self.in_typical.setPlaceholderText("宣传标称值")
        self.in_typical.setFixedHeight(38)
        grid.addWidget(self.in_typical, 0, 1)
        grid.addWidget(text_label("额定容量 (mAh)（选填）", "Dim"), 1, 0)
        self.in_rated = QLineEdit()
        self.in_rated.setPlaceholderText("官网参数页备注里的最低值")
        self.in_rated.setFixedHeight(38)
        grid.addWidget(self.in_rated, 1, 1)
        QWidget.setTabOrder(self.in_typical, self.in_rated)
        self.in_typical.returnPressed.connect(self._on_save)
        self.in_rated.returnPressed.connect(self._on_save)
        lay.addLayout(grid)

        hint = self.validation = text_label(
            "电芯类型必选；容量两项至少填一项，额定容量选填。保存后按机型记住，可在设置中修改。",
            "Muted",
        )
        hint.setWordWrap(True)
        lay.addWidget(hint)

        lay.addStretch(1)
        lay.addSpacing(4)
        actions = QHBoxLayout()
        back = LiquidButton("返回查规格", height=36)
        back.setObjectName("Ghost")
        back.clicked.connect(self._to_lookup)
        actions.addWidget(back)
        actions.addStretch(1)
        save = LiquidButton("保存并采集", icon_name="check", height=36)
        save.setObjectName("Primary")
        save.clicked.connect(self._on_save)
        actions.addWidget(save)
        lay.addLayout(actions)
        return page

    def _to_input(self):
        self.stack.setCurrentIndex(1)
        fade_in(self.stack.currentWidget(), 190)
        self.in_typical.setFocus()

    def _to_lookup(self):
        self.stack.setCurrentIndex(0)
        fade_in(self.stack.currentWidget(), 190)

    def _copy_query(self):
        QApplication.clipboard().setText(self.query)
        self.copy_hint.setText("已复制搜索词，可粘贴到千问网页版或浏览器搜索框。")
        self.copy_hint.setStyleSheet(
            "color:#0B6B4D;background:rgba(7,133,95,0.10);border:1px solid rgba(7,133,95,0.28);"
            "border-radius:10px;padding:8px 12px;font-size:11.8px;font-weight:600;"
        )
        self.copy_hint.show()
        self._copy_btn.setText("已复制")
        self._copy_btn.set_icon_name("check")

    def _ai_search(self):
        # 先把完整提问写入剪贴板，再打开千问网页版，让用户直接粘贴发送。
        QApplication.clipboard().setText(self.ai_prompt)
        opened = False
        try:
            opened = bool(QDesktopServices.openUrl(QUrl(AI_SEARCH_ENDPOINT)))
        except Exception:
            opened = False
        if not opened:
            try:
                opened = bool(webbrowser.open(AI_SEARCH_ENDPOINT, new=2))
            except Exception:
                opened = False
        if opened:
            self.copy_hint.setText("已复制搜索词并打开千问网页版，粘贴（Ctrl+V）到输入框发送即可。")
        else:
            self.copy_hint.setText("已复制搜索词，但浏览器未自动打开；请手动访问 www.qianwen.com 粘贴发送。")
        self.copy_hint.setStyleSheet(
            "color:#0B6B4D;background:rgba(7,133,95,0.10);border:1px solid rgba(7,133,95,0.28);"
            "border-radius:10px;padding:8px 12px;font-size:11.8px;font-weight:600;"
        )
        self.copy_hint.setWordWrap(True)
        self.copy_hint.show()
        self.copy_hint.updateGeometry()
        self.adjustSize()
        QTimer.singleShot(0, self.adjustSize)
        self._ai_btn.setText("已复制，去千问粘贴")
        self._ai_btn.set_icon_name("check")

    def _on_save(self):
        if self.cell_selector.value() not in (1, 2):
            self.validation.setText("请先选择电芯类型：单电芯或串联双电芯（只影响实时监控功率，不影响健康度）。")
            return
        rated, typical = self.values()
        if (not (rated or typical) or any(edit.text().strip() and not (v is not None and 100 <= v <= 100000)
                                          for edit,v in ((self.in_rated,rated),(self.in_typical,typical)))):
            self.validation.setText("请至少填写一项容量，每项为 100 至 100000 mAh 之间的数字。")
            return
        if rated and typical and rated > typical:
            self.validation.setText("额定容量不能大于典型容量，请核对两项的填写顺序。")
            return
        self.accept()

    def cells(self) -> int:
        return self.cell_selector.value()

    def values(self) -> tuple[float | None, float | None]:
        def parse(edit):
            text = edit.text().strip()
            if not text:
                return None
            try:
                value = float(text)
            except ValueError:
                return None
            return value if (math.isfinite(value) and value > 0) else None

        return (parse(self.in_rated), parse(self.in_typical))


# ────────────────────────────── 主窗口 ──────────────────────────────


class MainWindow(QMainWindow):
    def __init__(self, demo: bool = False):
        super().__init__()
        self.demo = demo
        self.adb_exe = ""
        self.serial = ""
        self.devices: list[dict] = []
        self.server_port = None
        self._wifi_target = ""
        self.latest: dict | None = None
        self._collecting = False
        self._scanning = False
        self._config = charge.load_config() if not demo else {}
        self.app_version = APP_VERSION
        self.update_state = updater.load_state() if not demo else {
            "auto_check": True, "skipped_version": "", "last_run_version": "", "last_check_at": ""}
        self.update_latest = None
        self.update_checking = False
        self.update_status_text = ""
        self.update_pill = ("未检查", theme.MUT)
        self._update_bridge = None
        self._download_bridge = None
        self._download_cancel = None
        self._update_dialog = None
        self._update_progress = None
        self._update_download_result = None
        self._update_download_error = ""
        self._updating = False
        self._legacy_data_before_start = False if demo else bool(
            charge.CONFIG_JSON.exists() or charge.HISTORY_CSV.exists()
            or (charge.DATA_DIR / "measurements").exists() or (charge.DATA_DIR / "snapshots").exists()
        )
        self.scan_error = ""
        self._closing = False
        self._shown = False
        self._capacity_auto_prompted: set[str] = set()
        # 退出时保守释放本实例使用的 ADB 服务：
        # 5037 仅在启动前未监听（由本实例拉起）时关闭；15037 仅在本实例打开无线调试
        # 且打开前端口未监听（由本实例拉起）时关闭。无法确认归属时保持不动。
        self._owned_default_adb = False if demo else not charge.server_running(5037)
        self._owned_wireless_adb = False
        self._last_adb_exe = ""
        self._adb_released = False

        self.setWindowTitle("BatteryScope Ultra")
        init_w, init_h = 1220, 780
        scr = QApplication.primaryScreen()
        if scr is not None:
            avail = scr.availableGeometry()
            init_w = min(init_w, max(880, avail.width() - 32))
            init_h = min(init_h, max(540, avail.height() - 42))
        self.resize(init_w, init_h)
        self.setMinimumSize(880, 540)

        rootw = BackgroundWidget()
        rootw.setObjectName("Root")
        self.setCentralWidget(rootw)

        outer = QHBoxLayout(rootw)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(9)

        side = DeepGlass(sidebar=True)
        side.setFixedWidth(200)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(13, 25, 13, 23)
        sl.setSpacing(8)
        brand = QHBoxLayout()
        brand.setContentsMargins(6, 0, 0, 0)
        brand.setSpacing(9)
        brand.addWidget(AppLogoBadge(41))
        names = QVBoxLayout()
        names.setSpacing(4)
        logo = text_label("BatteryScope", "Brand")
        logo.setStyleSheet("color:#151E35;font:700 16px 'Segoe UI';")
        names.addWidget(logo)
        labels = QHBoxLayout()
        edition = text_label("ULTRA")
        edition.setStyleSheet("color:#087456;font:700 11px 'Segoe UI';letter-spacing:1.8px;")
        labels.addWidget(edition)
        ver = text_label(f"V{APP_VERSION}", "VersionBadge")
        ver.setStyleSheet("color:#5A46D6;background:rgba(142,109,247,0.18);border:1px solid rgba(124,92,240,0.48);border-radius:6px;font:700 12px 'Segoe UI';padding:0 7px;")
        labels.addWidget(ver)
        labels.addStretch()
        names.addLayout(labels)
        brand.addLayout(names, 1)
        sl.addLayout(brand)
        sl.addSpacing(14)
        sl.addWidget(make_rule())
        sl.addSpacing(11)
        self.nav = LiquidSidebarNav([
            ("电池概览","overview"), ("实时监控","monitor"), ("充电测容","bolt"),
            ("历史记录","history"), ("读取诊断","gauge"), ("设置","settings")])
        self.nav.currentRowChanged.connect(self._on_nav)
        sl.addWidget(self.nav)
        sl.addStretch()
        self.btn_update_side = SidebarUpdateButton("检查更新", self)
        self.btn_update_side.clicked.connect(self._check_updates_from_sidebar)
        sl.addWidget(self.btn_update_side)
        sl.addSpacing(2)
        self.btn_wifi = button("无线调试", "wifi", self.open_wireless, height=38)
        self.btn_wifi.setToolTip("扫码配对、配对码连接或管理无线设备")
        sl.addWidget(self.btn_wifi)
        self.device_select = LiquidComboBox()
        self.device_select.setFixedSize(171, 38)
        self.device_select.setToolTip("切换已授权的手机")
        self.device_select.activated.connect(self.select_device)
        self.device_select.hide()
        sl.addWidget(self.device_select)
        self.exit_demo = button("退出演示", "close", self.scan_devices)
        self.exit_demo.hide()
        sl.addWidget(self.exit_demo)
        foot = QFrame()
        foot.setStyleSheet("QFrame#Status{background:rgba(255,255,255,0.41);border:1px solid rgba(255,255,255,0.85);border-radius:16px;}")
        foot.setObjectName("Status")
        fl = QHBoxLayout(foot)
        fl.setContentsMargins(12, 13, 10, 13)
        self._foot_dot = _StatusDot("#B6CBD9", size=12)
        fl.addWidget(self._foot_dot)
        self.lbl_footer = text_label("未连接设备")
        self.lbl_footer.setStyleSheet("color:#374567;font-size:12px;")
        self.lbl_footer.setWordWrap(True)
        fl.addWidget(self.lbl_footer,1)
        sl.addWidget(foot)
        outer.addWidget(side)
        self.stack = QStackedWidget()
        self.stack.setAutoFillBackground(False)
        self.page_dash = DashboardPage(self)
        self.page_mon = MonitorPage(self)
        self.page_measure = MeasurePage(self)
        self.page_hist = HistoryPage(self)
        self.page_diag = DiagnosticsPage(self)
        self.page_set = SettingsPage(self)
        self.page_connect = ConnectPage(self)

        def scroll(page):
            pane = QScrollArea()
            pane.setWidgetResizable(True)
            pane.setFrameShape(QFrame.NoFrame)
            pane.setStyleSheet("QScrollArea{background:transparent;border:none;}QScrollArea>QWidget>QWidget{background:transparent;}")
            pane.setWidget(page)
            return pane

        self.home = QStackedWidget()
        self.home.addWidget(scroll(self.page_connect))
        self.dash_scroll = scroll(self.page_dash)
        self.home.addWidget(self.dash_scroll)
        self.stack.addWidget(self.home)
        for page in (self.page_mon, self.page_measure, self.page_hist, self.page_diag, self.page_set):
            self.stack.addWidget(scroll(page))
        outer.addWidget(self.stack,1)

        # 悬浮 Toast 提示层
        self._toast_banner = FloatingToast(rootw)

        self.page_set.refresh()
        self._sync_sidebar_update()
        self._shortcut_refresh = QShortcut(QKeySequence("F5"), self)
        self._shortcut_refresh.activated.connect(self.scan_devices)

        theme.apply_windows_titlebar(self)

        if demo:
            self._enter_demo()
        else:
            QTimer.singleShot(60, self.scan_devices)
            if not os.environ.get("BATTERYSCOPE_NO_UPDATE_CHECK"):
                QTimer.singleShot(900, self._startup_post_update)
                QTimer.singleShot(3000, self._auto_update_check)

    def _set_footer_status(self, text: str, color: str = theme.MUT):
        self.lbl_footer.setText(text)
        self._foot_dot.set_color(color)

    # ── 更新检查、原位覆盖安装与更新日志 ──
    def _sync_sidebar_update(self):
        if not hasattr(self, "btn_update_side"):
            return
        target = self.update_latest
        ver = str(target.get("version") or "") if isinstance(target, dict) else ""
        skipped = str(self.update_state.get("skipped_version") or "")
        has_update = bool(ver) and skipped != ver
        self.btn_update_side.set_state(busy=self.update_checking, has_update=has_update, version=self.app_version)
        self.btn_update_side.setEnabled(not (self._closing or self._updating))
        if has_update:
            self.btn_update_side.setToolTip(f"发现新版本 V{ver}，点击检查并查看完整更新日志")
        else:
            self.btn_update_side.setToolTip("检查 BatteryScope Ultra 最新版本（无需访问 GitHub）")

    def _check_updates_from_sidebar(self):
        if self._closing or self._updating:
            return
        self.check_updates(auto=False)

    def _set_update_ui(self, text: str | None = None, pill: tuple | None = None):
        if text is not None:
            self.update_status_text = text
        if pill is not None:
            self.update_pill = pill
        if hasattr(self, "page_set"):
            self.page_set.refresh_update()
        self._sync_sidebar_update()

    def toggle_auto_update(self):
        if self._closing or self._updating:
            return
        new = not bool(self.update_state.get("auto_check", True))
        if self.demo:
            self.update_state = dict(self.update_state, auto_check=new)
        else:
            self.update_state = updater.save_state({"auto_check": new})
        self.page_set.refresh_update()
        self._sync_sidebar_update()
        self.toast("已开启启动时自动检查更新。" if new else "已关闭启动时自动检查更新。")

    def _auto_update_check(self):
        if self._closing or self.demo or self._updating:
            return
        if not bool(self.update_state.get("auto_check", True)):
            return
        if QApplication.activeModalWidget() is not None:
            QTimer.singleShot(1600, self._auto_update_check)
            return
        self.check_updates(auto=True)

    def check_updates(self, auto: bool = False):
        if self._closing or self._updating:
            return
        if self.update_checking:
            if not auto:
                self.toast("正在检查更新，请稍候。")
            return
        if auto and QApplication.activeModalWidget() is not None:
            QTimer.singleShot(1600, self._auto_update_check)
            return
        self.update_checking = True
        self._set_update_ui("正在检查更新…", ("检查中", theme.ACCENT))
        bridge = UpdateSignals(self)
        self._update_bridge = bridge
        bridge.checked.connect(lambda res, a=auto, b=bridge: self._on_update_checked(res, auto=a, bridge=b))
        threading.Thread(target=_run_update_check, args=(bridge, self.app_version), daemon=True).start()

    def _on_update_checked(self, res: dict, *, auto: bool, bridge):
        self.update_checking = False
        if self._update_bridge is bridge:
            self._update_bridge = None
        try:
            bridge.deleteLater()
        except RuntimeError:
            pass
        if self._closing or self._updating:
            return
        now = datetime.now().isoformat(timespec="seconds")
        if not res or not res.get("ok"):
            err = str((res or {}).get("error") or "检查更新失败")
            if not self.demo:
                self.update_state = updater.save_state({"last_check_at": now})
            self._set_update_ui(f"检查失败：{err}", ("检查失败", theme.WARN_DEEP))
            if not auto:
                self.toast(f"检查更新失败：{err}", True)
            return
        if not self.demo:
            self.update_state = updater.save_state({"last_check_at": now})
        else:
            self.update_state = dict(self.update_state, last_check_at=now)
        target = res.get("target")
        if not target:
            self.update_latest = None
            self._set_update_ui(f"已是最新版本 V{self.app_version}。", ("已是最新", theme.GOOD))
            if not auto:
                self._show_update_dialog("latest")
            return
        ver = str(target.get("version") or "")
        self.update_latest = target
        self._set_update_ui(f"发现新版本 V{ver}。点击「检查更新」可再次查看完整更新日志。", ("发现新版本", theme.ACCENT))
        if auto and str(self.update_state.get("skipped_version") or "") == ver:
            return
        self._show_update_dialog("prompt", target=target)

    def _show_update_dialog(self, mode: str, target: dict | None = None, info: dict | None = None):
        if self._closing or self._updating or self._update_dialog is not None:
            return
        try:
            dlg = UpdateDialog(mode=mode, current_version=self.app_version, target=target, info=info, parent=self)
        except Exception as exc:
            self.toast(f"无法打开更新窗口：{exc}", True)
            return
        self._update_dialog = dlg
        try:
            dlg.exec()
        finally:
            choice = dlg.choice
            self._update_dialog = None
            dlg.deleteLater()
        if self._closing or self._updating:
            return
        if mode == "prompt" and target:
            ver = str(target.get("version") or "")
            if choice == "skip":
                if self.demo:
                    self.update_state = dict(self.update_state, skipped_version=ver)
                else:
                    self.update_state = updater.save_state({"skipped_version": ver})
                self._set_update_ui(f"已跳过 V{ver}，可在设置中手动检查更新。", ("已跳过", theme.MUT))
            elif choice == "update":
                self.start_update(target)
            else:
                self._set_update_ui(f"发现新版本 V{ver}，稍后可在设置中检查更新。", ("发现新版本", theme.ACCENT))

    def _startup_post_update(self):
        if self._closing or self.demo:
            return
        if QApplication.activeModalWidget() is not None:
            QTimer.singleShot(900, self._startup_post_update)
            return
        try:
            info = updater.startup_changelog(charge.APP_DIR / "docs", self.app_version,
                                             legacy_data_exists=self._legacy_data_before_start)
        except Exception:
            info = None
        if not info:
            try:
                updater.mark_version_seen(self.app_version)
            except Exception:
                pass
            updater.cleanup_stale_updates()
            return
        try:
            self._show_update_dialog("updated", info=info)
        finally:
            try:
                updater.mark_version_seen(self.app_version)
            except Exception:
                pass
            updater.cleanup_stale_updates()

    def start_update(self, target: dict | None = None):
        target = target or self.update_latest
        if not target or self._closing or self._updating or self._update_progress is not None:
            return
        ver = str(target.get("version") or "")
        if self.demo:
            self.toast("演示模式不执行更新。", True)
            return
        if not getattr(sys, "frozen", False):
            self.toast("源码运行模式不执行覆盖更新，请使用正式发布包。", True)
            return
        helper_src = Path(getattr(sys, "_MEIPASS", charge.APP_DIR)) / updater.HELPER_NAME
        if not helper_src.is_file():
            helper_src = charge.APP_DIR / "_internal" / updater.HELPER_NAME
        if not helper_src.is_file():
            self.toast("更新组件缺失，请重新下载完整发布包。", True)
            return
        dlg = UpdateProgressDialog(ver, self)
        bridge = UpdateSignals(self)
        cancel = threading.Event()
        self._download_bridge = bridge
        self._download_cancel = cancel
        self._update_progress = dlg
        self._update_download_result = None
        self._update_download_error = ""
        bridge.progress.connect(dlg.on_progress)
        bridge.downloaded.connect(self._on_update_downloaded)
        bridge.failed.connect(self._on_update_download_failed)
        dlg.cancelled.connect(cancel.set)
        threading.Thread(target=_run_update_download,
                         args=(bridge, target, self.app_version, cancel), daemon=True).start()
        dlg.exec()
        self._update_progress = None
        self._download_cancel = None
        if self._download_bridge is bridge:
            self._download_bridge = None
        try:
            bridge.deleteLater()
        except RuntimeError:
            pass
        if self._closing or self._updating:
            return
        prep = self._update_download_result
        err = self._update_download_error
        if prep is not None:
            self.apply_update(prep)
        elif err:
            if "取消" in err:
                self._set_update_ui("已取消更新。", ("已取消", theme.MUT))
                self.toast("已取消更新。")
            else:
                self._set_update_ui(f"更新失败：{err}", ("更新失败", theme.WARN_DEEP))
                self.toast(f"更新失败：{err}", True)

    def _on_update_downloaded(self, prep: dict):
        self._update_download_result = prep
        if self._update_progress is not None:
            self._update_progress.finish()

    def _on_update_download_failed(self, msg: str):
        self._update_download_error = str(msg or "更新失败")
        if self._update_progress is not None:
            self._update_progress.finish()

    def apply_update(self, prep: dict):
        if self._closing or self._updating or not prep:
            return
        target_dir = charge.APP_DIR
        helper_src = Path(getattr(sys, "_MEIPASS", charge.APP_DIR)) / updater.HELPER_NAME
        if not helper_src.is_file():
            helper_src = target_dir / "_internal" / updater.HELPER_NAME
        try:
            helper = updater.stage_helper(helper_src)
            updater.write_pending_update(self.app_version, prep["version"])
            backup = target_dir.parent / f"{target_dir.name}.update-backup-{prep['version']}-{int(time.time())}"
            log = updater.app_state_dir() / "updates" / "update.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            updater.launch_helper(helper, pid=os.getpid(), staging=Path(prep["staging"]),
                                  target=target_dir, backup=backup, log=log,
                                  old_version=self.app_version, new_version=prep["version"],
                                  mode=str(prep.get("mode") or "full"))
        except Exception as exc:
            updater.clear_pending_update()
            self._set_update_ui(f"启动更新失败：{exc}", ("更新失败", theme.WARN_DEEP))
            self.toast(f"启动更新失败：{exc}", True)
            return
        self._updating = True
        self._set_update_ui(f"正在更新到 V{prep['version']}，程序即将自动重启…", ("正在更新", theme.ACCENT))
        self.toast(f"正在更新到 V{prep['version']}，即将自动重启。")
        QTimer.singleShot(150, self.close)

    def history(self, model=None):
        if self.demo:
            return demo_history()
        try:
            return charge.load_history(model)
        except (OSError, charge.HistoryError) as exc:
            self.toast(f"历史读取失败：{exc}", error=True)
            return []

    def _stack_rect(self) -> QRect:
        top_left = self.stack.mapTo(self, QPoint(0, 0))
        return QRect(top_left, self.stack.size())

    def _on_nav(self, idx: int):
        old_idx = self.stack.currentIndex()
        if idx == old_idx:
            return
        direction = 1 if idx > old_idx else -1
        rect = self._stack_rect()
        previous = getattr(self.stack, "_overlay", None)
        old_pix = self.grab(rect)
        if previous is not None:
            previous.hide()
        self.stack.setCurrentIndex(idx)
        self._refresh_page()
        new_pix = self.grab(rect)
        if not old_pix.isNull() and not new_pix.isNull():
            crossfade_stack(self.stack, old_pix, new_pix, ms=435, direction=direction)
        if idx == 1 and self.demo:
            QTimer.singleShot(450, self._reveal_demo_monitor)

    def _reveal_demo_monitor(self):
        if self.demo and self.stack.currentIndex() == 1 and self.stack._overlay is None:
            self.page_mon.replay_reveal()

    def _refresh_page(self):
        idx = self.stack.currentIndex()
        if idx in (2,3,4,5):
            (self.page_measure, self.page_hist, self.page_diag, self.page_set)[idx-2].refresh()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "nav"):
            self.nav.fit_height(self.height())
        overlay = getattr(getattr(self, "stack", None), "_overlay", None)
        if overlay is not None:
            overlay.hide()
        if hasattr(self, "_toast_banner") and self._toast_banner.isVisible():
            self._toast_banner._reposition()

    def showEvent(self, event):
        super().showEvent(event)
        theme.apply_windows_titlebar(self)
        if not getattr(self, "_shown", False):
            self._shown = True
            self.setWindowOpacity(0.0)
            anim = QPropertyAnimation(self, b"windowOpacity", self)
            anim.setDuration(290)
            anim.setStartValue(0.0)
            anim.setEndValue(1.0)
            anim.setEasingCurve(QEasingCurve.OutCubic)
            anim.start()
            self._win_fade_anim = anim

    def _busy(self):
        return self._closing or self._scanning or self._collecting or self.page_measure.worker is not None

    def _enable_actions(self):
        ready = not self._busy()
        self.page_dash.btn_scan.setEnabled(ready)
        self.page_dash.btn_collect.setEnabled(ready)
        self.page_connect.refresh.setEnabled(ready)
        self.page_connect.preview.setEnabled(ready)
        self.btn_wifi.setEnabled(ready)
        self.device_select.setEnabled(ready)
        self.page_measure.refresh()

    def open_wireless(self):
        if self._busy() or self.demo:
            return
        if self.page_mon.worker:
            self.toast("请先停止实时监控，再管理无线连接。", True)
            return
        before_wireless_active = wireless.active()
        dlg = WirelessDialog(self)
        dlg.exec()
        if not before_wireless_active and wireless.active():
            self._owned_wireless_adb = True
        target, changed = dlg.target, dlg.changed
        dlg.deleteLater()
        if target or changed:
            self._wifi_target = target
            self.nav.setCurrentRow(0)
            self.scan_devices()

    def start_demo(self):
        if self._busy() or self.page_mon.worker:
            return
        self._enter_demo()
        self.nav.setCurrentRow(0)

    def scan_devices(self):
        if self._busy():
            return
        if self.demo:
            self.demo = False
            self._config = charge.load_config()
            self.exit_demo.hide()
            self.btn_wifi.show()
            self._clear_results()
            self.serial = self.adb_exe = ""
            self.nav.setCurrentRow(0)
        self._scanning = True
        self._enable_actions()
        charge.clear_device_cache()
        self.page_connect.status.set("正在检测", theme.ACCENT)
        self.page_connect.status.start_pulse()
        self.page_dash.pill_conn.set("正在检测", theme.ACCENT)
        self.worker_scan = DeviceScanWorker()
        self.worker_scan.done.connect(self._on_scanned)
        self.worker_scan.start()

    def _stop_monitor_for_disconnect(self):
        """刷新设备后发现当前手机已下线：先结束实时监控线程，再清理结果。"""
        if self.page_mon.worker is not None:
            self.page_mon.stop()

    def _clear_results(self):
        self.latest = None
        self.page_dash.pill_conn.stop_pulse()
        self.home.setCurrentIndex(0)
        self.page_mon.reset_samples()
        self.page_measure.reset()
        self.page_dash.gauge.set_value(None)

    def _on_scanned(self, devices, adb, error=""):
        if self._closing:
            return
        self._scanning = False
        if adb and os.path.isfile(adb):
            self._last_adb_exe = adb
        self.devices = devices or []
        self.adb_exe = adb or ""
        self.scan_error = error
        self._enable_actions()
        usable = [d for d in self.devices if d.get("state") == "device"]
        self.device_select.clear()
        for dev in usable:
            serial = dev["serial"]
            suffix = serial[-5:]
            if wireless.is_wifi(serial):
                suffix = "Wi-Fi " + serial.split(wireless.TLS)[0][-5:]
            self.device_select.addItem(f"{dev.get('model') or 'Android'} · {suffix}", serial)
        self.device_select.setVisible(len(usable) > 1)
        target, self._wifi_target = self._wifi_target, ""
        if target and self.device_select.findData(target) < 0:
            # A disappearing target must never trigger collection from an unrelated phone.
            self._stop_monitor_for_disconnect()
            self.serial = ""
            self.server_port = None
            self._clear_results()
            self.device_select.setVisible(bool(usable))
            self.device_select.setCurrentIndex(-1)
            self.page_connect.status.stop_pulse()
            self.page_connect.status.set("无线连接中断", theme.WARN_DEEP)
            self.page_connect.head.setText("无线设备未上线")
            self.page_connect.info.setText("请打开「无线调试」，核对手机连接端口后重试。")
            self._set_footer_status("无线连接中断", theme.WARN)
            return
        if usable:
            if self.page_mon.worker is not None and not any(d["serial"] == self.serial for d in usable):
                # 正在监控的手机已不在线：先结束监控线程，避免继续使用旧设备或把结果写到别的设备。
                self._stop_monitor_for_disconnect()
            idx = self.device_select.findData(target or self.serial)
            self.device_select.setCurrentIndex(max(0,idx))
            self.select_device(max(0,idx))
        else:
            self._stop_monitor_for_disconnect()
            self.serial = ""
            self.server_port = None
            self._capacity_auto_prompted.clear()
            self._clear_results()
            denied = any(d["state"] in ("unauthorized","authorizing") for d in self.devices)
            self.page_connect.status.set("等待授权" if denied else "连接异常" if error else "等待连接", theme.WARN_DEEP if error else theme.MUT)
            self.page_connect.head.setText("请在手机上授权" if denied else "检查设备连接" if error else "连接你的手机")
            self.page_connect.info.setText(error or "用数据线连接并允许 USB 调试，或点击左侧「无线调试」扫码/配对码连接。")
            self._set_footer_status("等待手机授权" if denied else "连接异常" if error else "未连接设备", theme.WARN if error else theme.MUT)
            self._refresh_page()

    def select_device(self, idx):
        serial = self.device_select.itemData(idx)
        switching = serial != self.serial
        monitoring = self.page_mon.active()
        if self._busy() or (monitoring and switching):
            self.device_select.setCurrentIndex(self.device_select.findData(self.serial))
            self.toast("请先停止实时监控再切换设备。" if monitoring and switching
                       else "请先完成采集或停止监控再切换。", True)
            return
        if not serial:
            return
        if switching:
            self._clear_results()
        self.serial = serial
        self.server_port = next((d.get("server_port") for d in self.devices if d["serial"] == serial and d["state"] == "device"), None)
        self._set_footer_status(("无线已连接\n" if wireless.is_wifi(self.serial) else "已连接\n") + (self.current_model() or "Android")[:18], theme.GOOD)
        self._refresh_page()
        self.refresh()

    def edit_capacity(self):
        model = self.current_model()
        if self.demo or not model or self._busy():
            self.toast("请先完成真实设备采集后再设置。", True)
            return
        self._capacity_auto_prompted.add(f"{self.serial or ''}|{model}")
        entry = self.current_entry()
        dlg = CapacityDialog(model, self, rated=entry.get("rated"), typical=entry.get("typical"),
                             cells=entry.get("cells"))
        if dlg.exec() == QDialog.Accepted and model == self.current_model():
            self._save_basis(model, *dlg.values(), cells=dlg.cells())

    def _schedule_capacity_prompt(self, rep: dict) -> None:
        """Unknown model without trusted capacities: prompt once per connection."""
        if self.demo or rep.get("simulated") or not rep.get("capacity_basis_missing"):
            return
        dev = rep.get("device") or {}
        model = str(dev.get("model") or "").strip()
        if not model:
            return
        key = f"{dev.get('serial') or ''}|{model}"
        if key in self._capacity_auto_prompted:
            return
        QTimer.singleShot(420, lambda r=rep, k=key: self._auto_prompt_capacity(r, k))

    def _auto_prompt_capacity(self, rep: dict, key: str) -> None:
        if self._closing or self.demo or self._busy():
            return
        if self.latest is not rep or not self.isVisible():
            return
        if QApplication.activeModalWidget() is not None:
            return
        if not rep.get("capacity_basis_missing"):
            return
        dev = rep.get("device") or {}
        if dev.get("serial") and dev.get("serial") != self.serial:
            return
        if dev.get("model") and dev.get("model") != self.current_model():
            return
        if key in self._capacity_auto_prompted:
            return
        self.raise_()
        self.activateWindow()
        self.edit_capacity()

    def _save_basis(self, model, rated, typical, cells=None):
        if rated and typical and rated > typical:
            self.toast("额定容量不能大于典型容量，请核对。", True)
            return
        if any(v is not None and not 100 <= v <= 100000 for v in (rated, typical)):
            self.toast("请填写 100 至 100000 mAh 之间的容量。", True)
            return
        if cells is None:
            selected = self.cells_setting()
            if selected not in (1, 2):
                self.toast("请先选择单电芯或串联双电芯，再保存。", True)
                return
        else:
            selected = charge.normalize_cells(cells)
            if selected not in (1, 2):
                self.toast("请先选择单电芯或串联双电芯，再保存。", True)
                return
        new_config = copy.deepcopy(self._config)
        charge.update_device_config(new_config, model, rated=rated, typical=typical, cells=selected)
        try:
            charge.save_config(new_config)
        except OSError as exc:
            self.toast(f"未能保存容量基准：{exc}", True)
            return
        self.page_measure.reset()
        self._config = new_config
        self.toast("已保存容量基准与电芯类型，正在重新采集。")
        self.refresh()

    def current_model(self) -> str:
        """按当前连接的 serial 找机型，避免换机后沿用上一台的容量。"""
        if self.latest:
            dev = self.latest.get("device") or {}
            if (dev.get("serial") or "") == (self.serial or "") and dev.get("model"):
                return dev["model"]
        for dev in self.devices:
            if dev.get("serial") == self.serial and dev.get("model"):
                return dev["model"]
        return ""

    def current_entry(self) -> dict:
        if self.demo:
            return {}
        model = self.current_model()
        if not model:
            return {}
        return charge.device_config(self._config, model) or {}

    def overrides(self):
        entry = self.current_entry()
        return (entry.get("rated"), entry.get("typical"), self.current_model())

    def cells_setting(self) -> int:
        """当前机型已保存的电芯选择：1=单电芯，2=串联双电芯，0=尚未选择。"""
        if self.demo:
            return 1
        return charge.normalize_cells(self.current_entry().get("cells"))

    def current_cells(self) -> int:
        return self.cells_setting() or 1

    def save_overrides(self):
        if self.demo or self._busy():
            self.toast("请在真实设备采集结束后保存。", True)
            return
        model = self.current_model()
        if not model:
            self.toast("请先采集一次以确定机型。", error=True)
            return
        rated = self.page_set.in_rated.text().strip()
        typical = self.page_set.in_typical.text().strip()
        cells = self.page_set.cell_selector.value()
        if cells not in (1, 2):
            self.toast("请先勾选电芯类型：单电芯或串联双电芯，再保存。", error=True)
            return
        values = {}
        if rated:
            try:
                rv = float(rated)
            except ValueError:
                self.toast("额定容量必须是数字", error=True)
                return
            if not math.isfinite(rv) or rv <= 0:
                self.toast("额定容量必须是大于 0 的有效数字", error=True)
                return
            values["rated"] = rv
        else:
            values["rated"] = None
        if typical:
            try:
                tv = float(typical)
            except ValueError:
                self.toast("典型容量必须是数字", error=True)
                return
            if not math.isfinite(tv) or tv <= 0:
                self.toast("典型容量必须是大于 0 的有效数字", error=True)
                return
            values["typical"] = tv
        else:
            values["typical"] = None
        self._save_basis(model, cells=cells, **values)

    def refresh(self):
        if self._busy():
            return
        if self.demo:
            self.page_dash.gauge.set_value(None)
            self._enter_demo()
            return
        if not self.adb_exe or not self.serial:
            self.scan_devices()
            return
        # UI 不再放勾选确认；完成测试步骤后直接采集，后端仍保留显式确认参数。
        prepared = True
        self._collecting = True
        self._enable_actions()
        self.page_dash.btn_collect.setText("采集中…")
        for pill in (self.page_dash.pill_conn, self.page_connect.status):
            pill.set("采集中", theme.ACCENT)
            pill.start_pulse()
        self.page_connect.head.setText("已连接手机")
        self.page_connect.info.setText("正在读取系统电池信息，请保持设备连接。")
        self.worker_collect = CollectWorker(
            self.adb_exe, self.serial, *self.overrides(), test_conditions_confirmed=prepared,
            cells=self.current_cells(), server_port=self.server_port
        )
        self.worker_collect.ok.connect(self._on_collected)
        self.worker_collect.failed.connect(self._on_collect_failed)
        self.worker_collect.start()

    def _finish_read(self):
        self._collecting = False
        self._enable_actions()
        self.page_dash.btn_collect.setText("重新采集")
        self.page_connect.status.stop_pulse()
        self.page_dash.pill_conn.stop_pulse()

    def _on_collected(self, payload):
        if self._closing:
            return
        self._finish_read()
        rep = payload["report"]
        dev = rep.get("device") or {}
        if dev.get("serial") and dev["serial"] != self.serial:
            return
        if dev.get("model") != self.current_model() and dev.get("model"):
            entry = charge.device_config(self._config, dev["model"])
            rep = charge.derive(payload["record"], entry.get("rated"), entry.get("typical"),
                                test_conditions_confirmed=rep.get("test_conditions_confirmed", False),
                                cells=entry.get("cells") or 1)
        self.latest = rep
        self.scan_error = ""
        self._set_footer_status(("无线已连接\n" if wireless.is_wifi(self.serial) else "已连接\n") + (self.current_model() or "Android")[:18], theme.GOOD)
        if not rep.get("simulated"):
            try:
                charge.save_history(rep)
            except Exception as exc:
                self.toast(f"历史未写入：{exc}", True)
        self.home.setCurrentIndex(1)
        self.page_dash.update_report(rep)
        self._refresh_page()
        self._schedule_capacity_prompt(rep)

    def _on_collect_failed(self, msg):
        if self._closing:
            return
        self._finish_read()
        self.scan_error = msg
        self.latest = None
        self.home.setCurrentIndex(0)
        self.page_connect.status.set("读取失败", theme.WARN_DEEP)
        self.page_connect.head.setText("无法读取电池")
        self.page_connect.info.setText(msg[:160])
        self._set_footer_status("读取失败", theme.WARN)
        self._refresh_page()

    def export_csv(self):
        dest, _ = QFileDialog.getSaveFileName(
            self,
            "导出历史 CSV",
            f"battery_history_{datetime.now():%Y%m%d}.csv",
            "CSV 文件 (*.csv)",
        )
        if not dest:
            return
        try:
            report_mod.export_csv(dest)
            self.toast(f"已导出到 {dest}")
        except Exception as exc:
            self.toast(f"导出失败：{exc}", error=True)

    def export_png(self):
        if not self.latest:
            self.toast("请先采集一次再导出。", error=True)
            return
        rep = self.latest
        dev = rep.get("device") or {}
        model = dev.get("model", "") or ""
        raw_name = dev.get("market") or model or "电池"
        name = _safe_export_stem(raw_name, "电池")
        try:
            dest, _ = QFileDialog.getSaveFileName(
                self,
                "导出 PNG 图片",
                f"{name}_电池界面_{datetime.now():%Y%m%d}.png",
                "PNG 图片 (*.png)",
            )
        except Exception as exc:
            self.toast(f"导出失败：{exc}", error=True)
            return
        if not dest:
            return
        try:
            if not dest.lower().endswith(".png"):
                dest += ".png"
            display_label = dev.get("market") or model or "未知设备"
            report_mod.export_png(
                dest,
                rep,
                model_label=display_label,
                icon_path=resource_path("assets/app.png"),
                scale=2.5,
            )
            self.toast(f"已导出到 {dest}")
        except Exception as exc:
            self.toast(f"导出失败：{exc}", error=True)

    def export_pdf(self):
        if not self.latest:
            self.toast("请先采集一次再导出。", error=True)
            return
        model = (self.latest.get("device") or {}).get("model", "")
        display_name = model or "报告"
        safe_name = _safe_export_stem(display_name, "报告")
        dest, _ = QFileDialog.getSaveFileName(
            self,
            "导出 PDF 报告",
            f"{safe_name}_电池报告_{datetime.now():%Y%m%d}.pdf",
            "PDF 文件 (*.pdf)",
        )
        if not dest:
            return
        try:
            if not dest.lower().endswith(".pdf"):
                dest += ".pdf"
            # Ultra 优化：export_pdf 内部直接以 2.5× 光学渲染表盘与评级尺，省去 2 次冗余离屏 grab
            report_mod.export_pdf(dest, self.latest, [], None, display_name, None, None)
            self.toast(f"已导出到 {dest}")
        except Exception as exc:
            self.toast(f"导出失败：{exc}", error=True)

    def open_data_dir(self):
        try:
            charge.DATA_DIR.mkdir(parents=True, exist_ok=True)
            os.startfile(str(charge.DATA_DIR))
        except OSError as exc:
            self.toast(f"无法打开数据目录：{exc}", True)

    def toast(self, msg, error=False):
        self._toast_banner.show_message(msg, error=error)

    def _enter_demo(self):
        self.demo = True
        self.scan_error = ""
        self.devices = []
        self.btn_wifi.hide()
        self.exit_demo.show()
        self.device_select.hide()
        self.latest = demo_report()
        if self.adb_exe and os.path.isfile(self.adb_exe):
            self._last_adb_exe = self.adb_exe
        self.adb_exe = "演示模式 · 未调用 ADB"
        self.serial = "DEMO"
        self._set_footer_status("演示模式\n未连接真实设备", theme.ACCENT)
        self.home.setCurrentIndex(1)
        self.page_dash.update_report(self.latest)
        self.page_mon.populate_demo()
        self.page_measure.populate_demo()
        self.page_set.refresh()
        self.page_mon.hint.setText("演示曲线仅供预览。退出演示并连接手机后可启动实时监控。")

    def _release_adb_services(self):
        """退出时关闭本程序启动的 ADB 服务，释放被独占的 USB 设备让其它工具接管。"""
        if self._adb_released:
            return
        self._adb_released = True
        exe = self._last_adb_exe
        if not exe and self.adb_exe and os.path.isfile(self.adb_exe):
            exe = self.adb_exe
        if not exe or not os.path.isfile(exe):
            return
        try:
            if self._owned_wireless_adb and wireless.active():
                charge.stop_adb_server(exe, wireless.PORT)
            if self._owned_default_adb and charge.server_running(5037):
                charge.stop_adb_server(exe)
        except Exception:
            pass

    def closeEvent(self, event):
        self._closing = True
        running = False
        for worker in (self.page_mon.worker, self.page_measure.worker, getattr(self, "worker_scan", None), getattr(self, "worker_collect", None)):
            if worker and worker.isRunning():
                worker.stop()
                running = True
        if running:
            # Never terminate a QThread while Python or Qt owns locks.
            event.ignore()
            self.setEnabled(False)
            QTimer.singleShot(70, self.close)
            return
        self._release_adb_services()
        super().closeEvent(event)


def demo_report() -> dict:
    return {
        "demo": True,
        "sources": {"level_pct":"系统框架", "temp_c":"系统框架", "voltage_v":"内核节点 battery/voltage_now",
                    "current_a":"电池属性", "power_w":"电流绝对值 × 电压", "cycles":"系统广播",
                    "charge_counter_mah":"系统框架", "charge_full_mah":"内核节点 battery/charge_full",
                    "system_soh":"厂商电量计", "rated_mah":"本机设置", "typical_mah":"本机设置"},
        "sysfs_status": {"battery":"readable", "bms":"partial"},
        "device": {
            "serial": "DEMO",
            "brand": "OnePlus",
            "model": "PJD110",
            "android": "16",
            "sdk": "36",
        },
        "collected_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "level_pct": 100.0,
        "status_code": 5,
        "status_text": "系统报满",
        "health_code": 2,
        "health_text": "良好",
        "temp_c": 27.4,
        "voltage_v": 4.352,
        "current_a": 0.0,
        "power_w": 0.0,
        "charge_counter_mah": 4688.0,
        "charge_full_mah": 4688.9,
        "rated_mah": 5260.0,
        "rated_source": "本机设置",
        "typical_mah": 5400.0,
        "typical_source": "本机设置",
        "series_cells": 1,
        "design_mah": 5260.0,
        "capacity_source": "sysfs",
        "capacity_node": "battery",
        "health_pct": 89.1,
        "health_typical": 86.8,
        "is_full": True,
        "test_conditions_confirmed": True,
        "health_grade_allowed": True,
        "system_soh": 92.5,
        "health_source": "实测",
        "cycles": 396,
        "cycles_source": "系统广播",
        "notes": [
            "厂商健康度为 92.5%，与按典型容量计算的结果相差 5.7 个百分点。建议用同一口径比较。",
        ],
        "errors": [],
        "sysfs_nodes": ["battery"],
    }


def demo_history() -> list[dict]:
    base = datetime.now() - timedelta(days=55)
    rows: list[dict] = []
    values = [92.1, 91.8, 91.6, 91.2, 90.9, 90.4, 90.1, 89.7, 89.1, 88.6, 87.9, 86.8]
    for i, hv in enumerate(values):
        stamp = (base + timedelta(days=i * 5)).strftime("%Y-%m-%dT%H:%M:%S")
        rows.append({
            "collected_at": stamp,
            "brand": "OnePlus",
            "model": "PJD110",
            "android": "16",
            "sdk": "36",
            "level_pct": "100",
            "status_text": "已充满",
            "temp_c": "27.4",
            "voltage_v": "4.35",
            "current_a": "",
            "power_w": "",
            "charge_full_mah": "4688.9" if i==len(values)-1 else f"{5400 * hv / 100:.1f}",
            "design_mah": "5260",
            "capacity_source": "sysfs",
            "health_pct": f"{hv * 5400 / 5260:.1f}",
            "cycles": str(198 + i * 18),
            "cycles_source": "系统广播",
            "rated_mah": "5260",
            "typical_mah": "5400",
            "health_typical": f"{hv:.1f}",
        })
    return rows


def main() -> int:
    check = "--self-test" in sys.argv
    demo = check or ("--demo" in sys.argv) or (os.environ.get("CHARGE_DEMO") == "1")
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setApplicationName("BatteryScope Ultra")
    app.setApplicationVersion(f"{APP_VERSION}.0")
    font_ok = theme.load_fallback_font(resource_path("assets/BatteryScopeUI.ttf"), verify=check)
    icon_file = resource_path("assets/app.png")
    if icon_file.exists():
        app.setWindowIcon(QIcon(str(icon_file)))
    app.setStyleSheet(theme.STYLESHEET)
    font = QFont(theme.ui_font_family())
    font.setPointSize(10)
    font.setHintingPreference(QFont.PreferNoHinting)
    app.setFont(font)
    win = MainWindow(demo=demo)
    if check:
        # Exercise the native platform plugin and the packaged ADB without connecting a phone.
        win.setAttribute(Qt.WA_DontShowOnScreen, True)
        win.show()
        app.processEvents()
        adb = charge.find_adb()
        wifi_check = WirelessDialog(win)
        wifi_check.qr.render_code(*wireless.qr_credentials())
        valid = (not wifi_check.qr.pixmap().isNull() and wifi_check.stack.count() == 3
                 and win.page_measure.session.health is not None
                 and not win.page_measure.grab().isNull()
                 and font_ok and adb and charge.Adb(adb).run(["version"], timeout=10)[0] == 0
                 and win.findChild(QLabel, "VersionBadge").text() == f"V{APP_VERSION}"
                 and not win.grab().isNull() and not app.windowIcon().isNull()
                 and win.page_set.btn_update_check.text() in ("检查更新", "正在检查…"))
        wifi_check.close()
        licenses = win.page_set.license_dialog()
        valid = valid and "GPL-3.0-only" in licenses.findChild(QTextBrowser, "LicenseText").toPlainText()
        licenses.close()
        latest_dlg = UpdateDialog(mode="latest", current_version=APP_VERSION)
        valid = valid and "已是最新版本" in latest_dlg.viewer.toPlainText()
        latest_dlg.close()
        helper_ok = True
        if getattr(sys, "frozen", False):
            helper_ok = (Path(getattr(sys, "_MEIPASS", charge.APP_DIR)) / updater.HELPER_NAME).is_file()
        valid = valid and helper_ok and updater.parse_version(APP_VERSION) is not None
        if valid:
            import tempfile
            with tempfile.TemporaryDirectory(prefix="BatteryScope_") as directory:
                root = Path(directory)
                pdf = report_mod.export_pdf(root / "sample.pdf", win.latest, [], None, "一加 12")
                png = report_mod.export_png(root / "sample.png", win.latest, "一加 12", scale=1.0)
                win.page_measure.session.export_csv(root / "demo.csv", demo=True)
                valid = (pdf.stat().st_size > 10000 and not QImage(str(png)).isNull()
                         and (root / "demo.csv").stat().st_size > 1000)
        win.close()
        return 0 if valid else 2
    win.show()
    code = app.exec()
    win._release_adb_services()
    return code


if __name__ == "__main__":
    sys.exit(main())
