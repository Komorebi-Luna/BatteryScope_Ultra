# SPDX-License-Identifier: GPL-3.0-only
"""报告导出：CSV 复制、最新版液态玻璃 PNG 长图与高清单页 PDF 报告生成。"""

from __future__ import annotations

import csv
import math
import os
import shutil
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from html import escape
from pathlib import Path

from PySide6.QtCore import QMarginsF, QPointF, QRect, QRectF, QSizeF, Qt, QUrl
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QLinearGradient,
    QPageLayout,
    QPageSize,
    QPainter,
    QPainterPath,
    QPdfWriter,
    QPen,
    QPixmap,
    QTextDocument,
)
from PySide6.QtPrintSupport import QPrinter

import charge
from . import charts, theme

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

BRAND = "BatteryScope Ultra V4.3.4"


def _find_icon_path(icon_path: str | Path | None = None) -> Path | None:
    if icon_path:
        p = Path(icon_path)
        if p.exists():
            return p
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    cand = base / "assets" / "app.png"
    return cand if cand.exists() else None


def _tmp_export_path(dest: Path) -> Path:
    tok = f"{os.getpid()}.{threading.get_ident()}.{time.monotonic_ns()}.{os.urandom(3).hex()}"
    # Do not repeat a potentially long destination name in the temporary file.
    return dest.with_name(f".battery-{tok}.tmp")


def _atomic_swap(tmp: Path, dest: Path) -> None:
    delay = 0.02
    for attempt in range(4):
        try:
            os.replace(tmp, dest)
            return
        except PermissionError:
            if os.name != "nt" or attempt >= 3:
                raise
            time.sleep(delay)
            delay *= 2.0


@contextmanager
def _export_target(dest: Path):
    """Only replace an existing file after the renderer has finished successfully."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = _tmp_export_path(dest)
    try:
        yield tmp
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise OSError("导出文件为空，请检查目录权限和可用空间")
        _atomic_swap(tmp, dest)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def export_csv(dest: str | Path) -> Path:
    dest = Path(dest)
    src = charge.HISTORY_CSV
    if src.is_file() and dest.exists() and src.samefile(dest):
        return dest
    with _export_target(dest) as tmp:
        if src.is_file() and src.stat().st_size:
            # Keep existing schema and encoding, but not the source read-only flag.
            shutil.copyfile(src, tmp)
        else:
            with tmp.open("w", encoding="utf-8-sig", newline="") as stream:
                csv.writer(stream).writerow(charge.CSV_FIELDS)
    return dest


def _png_canvas(width: float, height: float, scale: float) -> QImage:
    scale = _finite_float(scale)
    if scale is None or scale <= 0 or width * height * scale * scale > 48_000_000:
        raise ValueError("图片尺寸无效或过大，请降低导出倍率")
    img = QImage(round(width * scale), round(height * scale), QImage.Format_ARGB32_Premultiplied)
    if img.isNull():
        raise ValueError("无法创建画布，请检查导出倍率和可用内存")
    img.fill(Qt.transparent)
    return img


def _save_png(img: QImage, dest: Path) -> Path:
    with _export_target(dest) as tmp:
        if not img.save(str(tmp), "PNG"):
            raise OSError("PNG 写入失败")
    return dest


def _ellipsize(font: QFont, text: str, width: float) -> str:
    return QFontMetrics(font).elidedText(" ".join(text.split()), Qt.ElideRight, max(0, int(width - 3)))


def _kv_rows(report: dict) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    if report.get("level_pct") is not None:
        rows.append(("SOC", f"{report['level_pct']:.0f}%  {report.get('status_text', '')}"))
    if report.get("voltage_v"):
        rows.append(("端电压", f"{report['voltage_v']:.3f} V"))
    if report.get("current_a") is not None:
        rows.append(("电流", f"{report['current_a'] * 1000:+.0f} mA"))
    if report.get("power_w") is not None:
        rows.append(("功率", charge.format_power_w(report["power_w"])))
    if report.get("temp_c") is not None:
        rows.append(("电池温度", f"{report['temp_c']:.1f} °C"))
    if report.get("charge_full_mah"):
        rows.append(("满充容量 FCC", f"{report['charge_full_mah']:.0f} mAh"))
    if report.get("rated_mah"):
        rows.append((f"额定容量（{report.get('rated_source', '')}）", f"{report['rated_mah']:.0f} mAh"))
    if report.get("typical_mah"):
        rows.append((f"典型容量（{report.get('typical_source', '')}）", f"{report['typical_mah']:.0f} mAh"))
    if report.get("health_pct") is not None:
        rows.append(("SOH（额定值）", f"{report['health_pct']:.1f}%"))
    if report.get("health_typical") is not None:
        rows.append(("SOH（典型值）", f"{report['health_typical']:.1f}%"))
    if report.get("health_typical_pred") is not None:
        rows.append(("SOH（未满充预测，不评级）", f"{report['health_typical_pred']:.1f}%"))
    elif report.get("health_pct_pred") is not None:
        rows.append(("SOH（未满充预测，不评级）", f"{report['health_pct_pred']:.1f}%"))
    if report.get("system_soh") is not None:
        src = (report.get("system_soh_source") or "").split(":")[-1][:16]
        tail = f"（{src}）" if src else ""
        rows.append((f"厂商口径 SOH{tail}", f"{report['system_soh']:.1f}%"))
    if report.get("cycles") is not None:
        rows.append(("循环次数", f"{report['cycles']} 次（{report.get('cycles_source', '')}）"))
    else:
        rows.append(("循环次数", "不可读"))
    return rows


def _card(label: str, value: str, sub: str = "") -> str:
    sub_html = f'<div style="font-size:8.5px;color:{theme.MUT};margin-top:2px;">{escape(sub)}</div>' if sub else ""
    return (
        f'<td width="33%" bgcolor="#F5F8FF" style="padding:9px 12px;border:1px solid #E3E9F7;">'
        f'<div style="font-size:8.5px;color:{theme.MUT};">{escape(label)}</div>'
        f'<div style="font-size:15px;font-weight:700;color:{theme.INK};margin-top:2px;">{escape(value)}</div>'
        f"{sub_html}</td>"
    )


def _display_report(raw: dict) -> dict:
    """Normalize old snapshots and optional fields without mutating the saved record."""
    report = dict(raw)
    for field, high in (
        ("current_a", 100), ("power_w", 2000),
        ("level_pct", 100), ("cycles", 1_000_000),
        ("temp_c", 200), ("voltage_v", 100),
        ("rated_mah", 10_000_000), ("typical_mah", 10_000_000),
        ("charge_full_mah", 10_000_000), ("predicted_fcc", 10_000_000),
        ("health_pct", 999), ("health_typical", 999), ("system_soh", 999),
        ("health_pct_pred", 999), ("health_typical_pred", 999),
    ):
        value = _finite_float(raw.get(field))
        low = -100 if field in ("temp_c", "current_a") else 0
        if value is None or not low <= value <= high:
            value = None
        elif field == "cycles":
            value = int(value) if value.is_integer() else None
        elif field.endswith("_mah") or field in ("voltage_v", "predicted_fcc"):
            value = value or None
        report[field] = value
    if not isinstance(report.get("device"), dict):
        report["device"] = {}
    if not isinstance(report.get("sources"), dict):
        report["sources"] = {}
    notes = raw.get("notes") or []
    if isinstance(notes, str):
        notes = [notes]
    report["notes"] = [str(n) for n in notes if n]
    states = raw.get("sysfs_status") or {}
    if isinstance(states, dict) and any(s in ("partial", "denied") for s in states.values()):
        report["notes"].append("系统限制了部分电池节点的读取。缺失项以横线标记，其他项目仍显示可用来源的读数。")
    return report


def _extract_report_ctx(report: dict, model_label: str = "") -> dict:
    report = _display_report(report)
    dev = report["device"]
    missing_basis = bool(report.get("capacity_basis_missing", False))
    model = str(dev.get("model") or "")
    simulated = bool(report.get("simulated"))
    demo = bool(report.get("demo") or dev.get("serial") == "DEMO")

    base = report.get("health_typical")
    base_label = "SOH · 典型值"
    predicted = False
    if base is None:
        base = report.get("health_pct")
        base_label = "SOH · 额定值"
    if base is None:
        pred = report.get("health_typical_pred")
        if pred is None:
            pred = report.get("health_pct_pred")
        if pred is not None:
            base = pred
            base_label = "SOH · 未满充预测"
            predicted = True

    is_full = bool(report.get("is_full"))
    prepared = bool(is_full and report.get("test_conditions_confirmed") and not simulated)
    grade_allowed = bool(
        report.get("health_grade_allowed") and prepared
        and not missing_basis and not predicted and base is not None
        and base <= 105 and report.get("capacity_source") != "stats"
    )
    if grade_allowed:
        verdict, _ = charge.health_level(base)
        gauge_sub = verdict
    elif base is not None:
        if simulated:
            verdict = "系统模拟"
            gauge_sub = "模拟 · 仅参考"
        elif predicted:
            verdict = "未满充预测"
            gauge_sub = "参考 · 不评级"
        elif not prepared:
            verdict = "参考" if is_full else "未满充参考"
            gauge_sub = "参考 · 不评级"
        else:
            verdict = "暂停评级"
            gauge_sub = "参考 · 不评级"
    else:
        verdict = "无法评级"
        gauge_sub = "请填写容量基准" if missing_basis else "不可测定"
        if missing_basis:
            base_label = "SOH"

    rating_pct = base if base is not None and 0 <= base <= 105 and not simulated else None
    health = base

    hcolor = (
        theme.health_color(base)
        if (base is not None and is_full and grade_allowed)
        else (theme.WARN if base is not None else theme.MUT)
    )
    danger = bool(is_full and grade_allowed and base is not None and base < 80)

    cap_src_label = SOURCE_LABEL.get(report.get("capacity_source", "none"), "未获取")
    fcc_src = str(report["sources"].get("charge_full_mah") or report.get("health_source") or cap_src_label)

    title = str(
        model_label
        or dev.get("market")
        or model
        or "未知设备"
    )
    meta_bits = [
        model,
        f"Android {dev.get('android') or '?'} (API {dev.get('sdk') or '?'})",
        str(report.get("collected_at") or "").replace("T", " ")[:19],
    ]
    meta_short_bits = [
        model,
        meta_bits[1],
        meta_bits[2][:16],
    ]

    advice = ""
    if grade_allowed:
        if health >= 90:
            advice = "容量保持良好，按日常习惯使用即可。"
        elif health >= 80:
            advice = "属正常衰减区间，注意避免高温和深度放电。"
        else:
            advice = "SOH 低于 80%，若读数准确，续航会明显缩短，高负载下也更容易降频，建议考虑更换电池。"
    if simulated:
        warn_title, warn_body = "系统模拟电池", "系统报告的电池状态为模拟值。请在手机恢复真实电池读数后重新采集。"
    elif missing_basis:
        warn_title, warn_body = "缺少容量基准", "请在设置中核对本机型公布的额定或典型容量，保存后重新采集。"
    elif base is not None and base > 105:
        warn_title, warn_body = "SOH 超过 105%", "本次暂停评级。请核对容量基准与双电芯折算方式，再复测。"
    elif not prepared and (is_full or report["level_pct"] is not None or predicted):
        warn_title = "刚到 100% 时，读数误差仍可能很大。" if is_full else "未满充，误差很大。"
        if is_full and report.get("level_pct") is None:
            warn_title = "系统报满，建议加充静置后复测。"
        warn_body = charge.RETEST_GUIDANCE
    elif base is None:
        warn_title, warn_body = "数据不足", "未取得可用的健康度。请检查 USB 或无线调试授权和容量基准，部分机型会限制电池数据读取。"
    elif not grade_allowed:
        warn_title, warn_body = "暂停评级", "本次读数仅供参考，请核对数据来源及诊断说明。"
    else:
        warn_title, warn_body = "", ""
    if warn_body and warn_title in ("缺少容量基准", "SOH 超过 105%") and not prepared:
        warn_body += " " + charge.RETEST_GUIDANCE
    caliber = "典型口径" if report["health_typical"] is not None else "额定口径"
    if grade_allowed:
        status = f"满充 · {verdict}"
    elif not prepared and not simulated and (is_full or report["level_pct"] is not None):
        status = "参考 · 不评级" if is_full else "未满充 · 不评级"
    else:
        status = warn_title
    data_note = "演示数据" if demo else ("系统模拟电池" if simulated else "设备电池读数")
    if demo:
        status = f"演示数据 · {verdict}"

    return {
        "report": report,
        "demo": demo,
        "data_note": data_note,
        "status": status,
        "warn_title": warn_title,
        "warn_body": warn_body,
        "dev": dev,
        "model": model,
        "title": title,
        "meta": "  ·  ".join(b for b in meta_bits if b),
        "meta_short": "  ·  ".join(b for b in meta_short_bits if b),
        "missing_basis": missing_basis,
        "base": base,
        "base_label": base_label,
        "predicted": predicted,
        "is_full": is_full,
        "test_conditions_confirmed": prepared,
        "grade_allowed": grade_allowed,
        "verdict": verdict,
        "gauge_sub": gauge_sub,
        "rating_pct": rating_pct,
        "health": health,
        "hcolor": hcolor,
        "danger": danger,
        "cap_src_label": cap_src_label,
        "fcc_src": fcc_src,
        "advice": advice,
        "caliber": caliber,
    }


_NO_LINE_START = set("。，、；：！？）」】》.,;:!?)]}%°℃")


def _wrap_text_height(font: QFont, text: str, max_width: float, line_mult: float = 1.45) -> tuple[list[str], float]:
    """按字符宽度精确折行（兼容中英文混排 + 行首避头点，避免孤立标点与跨 DPI 误差）。"""
    fm = QFontMetrics(font)
    lines: list[str] = []
    avail = max(40.0, max_width - 4.0)
    for para in text.split("\n"):
        if not para:
            lines.append("")
            continue
        cur = ""
        for ch in para:
            cand = cur + ch
            if cur and fm.horizontalAdvance(cand) > avail:
                # 避头点：不让句号/逗号等右标点孤立出现在新行首
                if ch in _NO_LINE_START and fm.horizontalAdvance(cand) <= avail + font.pixelSize() * 0.9:
                    cur = cand
                    continue
                if ch in _NO_LINE_START and len(cur) >= 2:
                    lines.append(cur[:-1])
                    cur = cur[-1] + ch
                else:
                    lines.append(cur)
                    cur = ch
            else:
                cur = cand
        if cur:
            lines.append(cur)
    line_h = font.pixelSize() * line_mult
    return lines, max(line_h, len(lines) * line_h)


def _draw_wrapped_lines(
    p: QPainter,
    font: QFont,
    color: str | QColor,
    x: float,
    y: float,
    w: float,
    lines: list[str],
    line_mult: float = 1.45,
) -> float:
    p.setFont(font)
    p.setPen(QColor(color))
    lh = font.pixelSize() * line_mult
    for ln in lines:
        p.drawText(QRectF(x, y, w, lh + 1.5), Qt.AlignLeft | Qt.AlignVCenter, ln)
        y += lh
    return y


def _draw_section_header(
    p: QPainter,
    x: float,
    y: float,
    icon_name: str,
    title: str,
    accent: str | QColor,
    font_px: int = 11,
) -> None:
    ic = QColor(accent)
    box_s = font_px + 8.0
    box = QRectF(x, y, box_s, box_s)
    p.setPen(QPen(QColor(ic.red(), ic.green(), ic.blue(), 60), 0.75))
    p.setBrush(QColor(ic.red(), ic.green(), ic.blue(), 24))
    p.drawRoundedRect(box, 6.0, 6.0)
    theme.draw_icon(p, icon_name, box.adjusted(3.2, 3.2, -3.2, -3.2), ic, pen_w=1.35)

    p.setFont(theme.make_font(font_px, QFont.DemiBold, letter_spacing=0.4))
    p.setPen(QColor("#48536B"))
    p.drawText(QRectF(x + box_s + 7.0, y, 260.0, box_s), Qt.AlignLeft | Qt.AlignVCenter, title)


def _draw_pill_badge(
    p: QPainter,
    rect: QRectF,
    text: str,
    color: str | QColor,
    font_px: int = 10,
    with_dot: bool = True,
    filled_alpha: int = 28,
) -> None:
    c = QColor(color)
    r = rect.height() * 0.5
    p.save()
    p.setPen(QPen(QColor(c.red(), c.green(), c.blue(), 92), 0.9))
    p.setBrush(QColor(c.red(), c.green(), c.blue(), filled_alpha))
    p.drawRoundedRect(rect, r, r)
    p.setPen(QPen(QColor(255, 255, 255, 190), 0.75))
    p.setBrush(Qt.NoBrush)
    p.drawRoundedRect(rect.adjusted(0.75, 0.75, -0.75, -0.75), r - 0.75, r - 0.75)

    f = theme.make_font(font_px, QFont.DemiBold)
    p.setFont(f)
    if with_dot:
        dot_x = rect.left() + 11.5
        dot_y = rect.center().y()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(c.red(), c.green(), c.blue(), 64))
        p.drawEllipse(QPointF(dot_x, dot_y), 4.8, 4.8)
        p.setBrush(c)
        p.drawEllipse(QPointF(dot_x, dot_y), 2.7, 2.7)
        tr = QRectF(rect.left() + 18.0, rect.top(), rect.width() - 25.0, rect.height())
    else:
        tr = rect
    p.setPen(c)
    p.drawText(tr, Qt.AlignCenter, text)
    p.restore()


def _draw_split_value(
    p: QPainter,
    x: float,
    baseline_y: float,
    num_text: str,
    unit_text: str,
    num_px: int,
    unit_px: int,
    color: str | QColor,
    unit_color: str | QColor | None = None,
) -> None:
    fn = theme.make_font(num_px, QFont.Bold, numeric=True, letter_spacing=-0.4)
    fu = theme.make_font(unit_px, QFont.DemiBold, numeric=(unit_text.isascii()))
    p.setFont(fn)
    p.setPen(QColor(color))
    p.drawText(QPointF(x, baseline_y), num_text)
    if unit_text:
        nw = QFontMetrics(fn).horizontalAdvance(num_text)
        p.setFont(fu)
        uc = QColor(unit_color) if unit_color else QColor(theme.MUT)
        p.setPen(uc)
        gap = 2.0 if unit_text == "%" else 4.0
        p.drawText(QPointF(x + nw + gap, baseline_y - (num_px * 0.02)), unit_text)


def _draw_app_emblem(p: QPainter, rect: QRectF, icon_path: Path | None) -> None:
    rad = rect.width() * 0.27
    p.save()
    # 柔影
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(56, 72, 130, 30))
    p.drawRoundedRect(rect.adjusted(-1, 2, 1, 3.2), rad + 1, rad + 1)

    path = QPainterPath()
    path.addRoundedRect(rect, rad, rad)
    loaded = False
    if icon_path and icon_path.exists():
        img = QImage(str(icon_path))
        if not img.isNull():
            p.save()
            p.setClipPath(path)
            p.setRenderHint(QPainter.SmoothPixmapTransform, True)
            p.drawImage(rect, img)
            p.restore()
            loaded = True
    if not loaded:
        bg = QLinearGradient(rect.topLeft(), rect.bottomRight())
        bg.setColorAt(0.0, QColor("#E4EAFF"))
        bg.setColorAt(0.5, QColor("#F0E6FF"))
        bg.setColorAt(1.0, QColor("#DDF4EC"))
        p.fillPath(path, bg)
        ring = rect.adjusted(rect.width() * 0.24, rect.height() * 0.24, -rect.width() * 0.24, -rect.height() * 0.24)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 210), rect.width() * 0.09, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(ring, 0, 360 * 16)
        p.setPen(QPen(QColor(theme.ACCENT), rect.width() * 0.09, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(ring, 90 * 16, -260 * 16)

    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QColor(255, 255, 255, 240), 1.25))
    p.drawPath(path)
    p.restore()


def _draw_metric_tile(
    p: QPainter,
    rect: QRectF,
    label: str,
    num_text: str,
    unit_text: str,
    sub: str,
    icon_name: str,
    icon_color: str,
    value_color: str | None = None,
    compact: bool = False,
    progress_frac: float | None = None,
    draw_shell: bool = True,
) -> None:
    if draw_shell:
        theme.draw_liquid_glass(
            p,
            rect,
            radius=15.0 if compact else 18.0,
            strength=1.08,
            shadow=True,
            shadow_alpha=0.72 if compact else 0.85,
        )
    pad_x = 13.0 if compact else 18.0
    pad_y = 10.0 if compact else 13.0
    ic = QColor(icon_color)

    # 左上小标题 + 右上极简图标徽章
    badge_s = 19.0 if compact else 23.0
    badge_r = QRectF(rect.right() - pad_x - badge_s, rect.top() + pad_y - 1.0, badge_s, badge_s)
    p.setPen(QPen(QColor(ic.red(), ic.green(), ic.blue(), 54), 0.7))
    p.setBrush(QColor(ic.red(), ic.green(), ic.blue(), 22))
    p.drawRoundedRect(badge_r, 6.5 if compact else 7.5, 6.5 if compact else 7.5)
    inset = 3.6 if compact else 4.4
    theme.draw_icon(p, icon_name, badge_r.adjusted(inset, inset, -inset, -inset), ic, pen_w=1.35)

    f_lbl = theme.make_font(9.5 if compact else 11.0, QFont.DemiBold, letter_spacing=0.3)
    p.setFont(f_lbl)
    p.setPen(QColor(theme.MUT))
    p.drawText(
        QRectF(rect.left() + pad_x, rect.top() + pad_y, rect.width() - pad_x * 2 - badge_s - 6, badge_s),
        Qt.AlignLeft | Qt.AlignVCenter,
        label,
    )

    num_px = 19 if compact else 27
    unit_px = 10 if compact else 13
    base_y = rect.top() + (pad_y + 39.0 if compact else pad_y + 52.0)
    vc = value_color or theme.INK
    uc = value_color if (value_color and unit_text == "%") else theme.MUT
    if not num_text.replace(".", "").replace("+", "").replace("-", "").isdigit():
        fn = theme.make_font(16 if compact else 22, QFont.DemiBold)
        p.setFont(fn)
        p.setPen(QColor(theme.MUT if num_text in ("—", "不可读") else vc))
        p.drawText(QPointF(rect.left() + pad_x, base_y - 1.0), num_text)
    else:
        _draw_split_value(p, rect.left() + pad_x, base_y, num_text, unit_text, num_px, unit_px, vc, uc)

    if sub:
        f_sub = theme.make_font(8.5 if compact else 10.5, QFont.Normal)
        p.setFont(f_sub)
        p.setPen(QColor(theme.MUT_SOFT))
        p.drawText(
            QRectF(rect.left() + pad_x, base_y + (4.0 if compact else 6.0), rect.width() - pad_x * 2, 15.0),
            Qt.AlignLeft | Qt.AlignVCenter,
            _ellipsize(f_sub, str(sub), rect.width() - pad_x * 2),
        )

    if progress_frac is not None:
        bar_w = rect.width() - pad_x * 2
        bar_y = rect.bottom() - (7.0 if compact else 8.5)
        bar_h = 3.0 if compact else 3.4
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(96, 112, 152, 26))
        p.drawRoundedRect(QRectF(rect.left() + pad_x, bar_y, bar_w, bar_h), bar_h * 0.5, bar_h * 0.5)
        fw = max(bar_h, bar_w * max(0.0, min(1.0, progress_frac)))
        pg = QLinearGradient(rect.left() + pad_x, 0, rect.left() + pad_x + fw, 0)
        pg.setColorAt(0.0, ic)
        pg.setColorAt(1.0, ic.lighter(124))
        p.setBrush(pg)
        p.drawRoundedRect(QRectF(rect.left() + pad_x, bar_y, fw, bar_h), bar_h * 0.5, bar_h * 0.5)


def build_html(
    report: dict,
    rows: list[dict],
    chart_image,
    model_label: str,
    gauge_image=None,
    rating_image=None,
) -> str:
    """保留兼容的 HTML 报告构建接口（实际 PDF 导出已升级为原生高清矢量排版）。"""
    ctx = _extract_report_ctx(report, model_label)
    report = ctx["report"]
    fcc = report.get("charge_full_mah")
    health = ctx["health"]
    hcolor = ctx["hcolor"]
    verdict = ctx["verdict"]
    src = ctx["fcc_src"]

    p: list[str] = []
    p.append('<div style="font-family:\'Microsoft YaHei UI\',\'Segoe UI\',sans-serif;">')
    p.append(
        '<table width="100%" cellspacing="0" cellpadding="0"><tr>'
        f'<td style="font-size:19px;font-weight:700;color:{theme.INK};">电池健康报告</td>'
        f'<td align="right" style="font-size:9px;color:{theme.MUT};">{BRAND}</td>'
        "</tr></table>"
    )
    p.append(f'<div style="font-size:12.5px;font-weight:600;color:{theme.INK2};margin-top:3px;">{escape(ctx["title"])}</div>')
    p.append(f'<div style="font-size:9px;color:{theme.MUT};margin-top:2px;">{escape(ctx["meta_short"])}</div>')
    p.append(f'<div style="border-top:2px solid {theme.ACCENT};margin:10px 0 14px 0;"></div>')

    if ctx["warn_title"]:
        p.append(
            '<table width="100%" cellspacing="0" cellpadding="0" style="margin-bottom:10px;"><tr>'
            f'<td width="4" bgcolor="{theme.WARN}"></td>'
            f'<td bgcolor="{theme.WARN_SOFT}" style="padding:8px 12px;">'
            f'<div style="font-size:10px;font-weight:700;color:{theme.WARN_DEEP};">{escape(ctx["warn_title"])}</div>'
            f'<div style="font-size:9px;color:{theme.WARN_TEXT};margin-top:3px;line-height:145%;">'
            f"{ctx['warn_body']}"
            "</div></td></tr></table>"
        )

    p.append('<table width="100%" cellspacing="0" cellpadding="0"><tr><td width="40%" align="center" valign="middle">')
    if gauge_image is not None:
        p.append('<img src="gauge.png" width="176">')
    else:
        htxt = "—" if health is None else f"{health:.1f}%"
        p.append(f'<div style="font-size:38px;font-weight:700;color:{hcolor};text-align:center;">{htxt}</div>')
    p.append(f'<div style="font-size:8.5px;color:{theme.MUT};text-align:center;margin-top:2px;">FCC 来源：{escape(src or "未知")}</div></td>')
    p.append('<td width="60%" valign="middle" style="padding-left:14px;">')
    p.append(f'<div style="font-size:9px;color:{theme.MUT};">满充容量 FCC</div>')
    if fcc:
        p.append(f'<div style="font-size:30px;font-weight:700;color:{theme.INK};margin-top:1px;">{fcc:.0f}<span style="font-size:11px;color:{theme.MUT};"> mAh</span></div>')
    else:
        p.append(f'<div style="font-size:26px;font-weight:700;color:{theme.MUT};">—</div>')

    soft = theme.mix_color("#FFFFFF", hcolor, 0.14) if health is not None else QColor(241, 243, 251)
    p.append(
        f'<table cellspacing="0" cellpadding="3"><tr><td bgcolor="{soft.name()}" '
        f'style="font-size:9px;color:{hcolor};font-weight:600;">{escape(verdict)}</td></tr></table>'
    )
    soh_bits = []
    if report.get("health_pct") is not None:
        soh_bits.append(f"额定 {report['health_pct']:.1f}%")
    if report.get("health_typical") is not None:
        soh_bits.append(f"典型 {report['health_typical']:.1f}%")
    if soh_bits:
        p.append(f'<div style="font-size:9px;color:{theme.INK2};margin-top:4px;">{escape(" · ".join(soh_bits))}</div>')
    if report.get("system_soh") is not None:
        p.append(f'<div style="font-size:9px;color:{theme.MUT};margin-top:2px;">厂商口径 SOH {report["system_soh"]:.1f}%</div>')
    p.append("</td></tr></table>")

    level = report.get("level_pct")
    cyc = report.get("cycles")
    volt = report.get("voltage_v")
    temp = report.get("temp_c")
    rated = report.get("rated_mah")
    typ = report.get("typical_mah")

    p.append('<div style="margin-top:14px;"></div><table width="100%" cellspacing="8" cellpadding="0"><tr>')
    p.append(_card("循环次数", "不可读" if cyc is None else f"{cyc} 次", report.get("cycles_source", "")))
    p.append(_card("荷电状态 SOC", "—" if level is None else f"{level:.0f}%", report.get("status_text", "")))
    p.append(_card("电池温度", "—" if temp is None else f"{temp:.1f} °C", ""))
    p.append("</tr><tr>")
    p.append(_card("额定容量", f"{rated:.0f} mAh" if rated else "—", report.get("rated_source", "")))
    p.append(_card("典型容量", f"{typ:.0f} mAh" if typ else "—", report.get("typical_source", "")))
    p.append(_card("端电压", "—" if volt is None else f"{volt:.3f} V", ""))
    p.append("</tr></table>")

    notes = report.get("notes") or []
    if notes:
        p.append(f'<div style="font-size:8.5px;font-weight:600;color:{theme.INK2};margin:14px 0 5px 0;">说明</div>')
        p.append('<table width="100%" cellspacing="0" cellpadding="6" bgcolor="#F5F8FF"><tr><td>')
        for n in notes:
            p.append(f'<div style="font-size:9px;color:{theme.INK2};margin-bottom:4px;line-height:140%;">· {escape(n)}</div>')
        p.append("</td></tr></table>")

    p.append(
        f'<div style="font-size:8px;color:{theme.MUT};margin-top:12px;border-top:1px solid {theme.RULE};padding-top:6px;">'
        f"{ctx['data_note']}  ·  {datetime.now():%Y-%m-%d %H:%M}  ·  仅供参考，不能作为售后结论。"
        "</div></div>"
    )
    return "".join(p)


def export_pdf(
    dest: str | Path,
    report: dict,
    rows: list[dict] | None = None,
    chart_image=None,
    model_label: str = "",
    gauge_image=None,
    rating_image=None,
) -> Path:
    """导出最新版高清单页 PDF 报告：与 PNG/当前 V4.3.4 版式同源。"""
    dest = Path(dest)
    img = _render_report_image(report, model_label, None, scale=3.0)
    if img.isNull() or img.width() <= 0 or img.height() <= 0:
        raise OSError("PDF 报告画布创建失败")
    width_mm = 190.0
    height_mm = width_mm * img.height() / float(img.width())
    with _export_target(dest) as tmp_pdf:
        writer = QPdfWriter(str(tmp_pdf))
        writer.setResolution(300)
        writer.setPageSize(QPageSize(QSizeF(width_mm, height_mm), QPageSize.Millimeter))
        writer.setPageMargins(QMarginsF(0, 0, 0, 0), QPageLayout.Millimeter)
        writer.setTitle(f"{BRAND} 电池健康报告")
        painter = QPainter(writer)
        if not painter.isActive():
            raise OSError("PDF 写入器初始化失败")
        try:
            painter.setRenderHint(QPainter.Antialiasing, True)
            painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
            painter.drawImage(QRectF(0, 0, writer.width(), writer.height()), img)
        finally:
            painter.end()
        with tmp_pdf.open("rb") as stream:
            stream.seek(max(0, tmp_pdf.stat().st_size - 128))
            if b"%%EOF" not in stream.read():
                raise OSError("PDF 写入不完整，请检查可用空间")
    return dest


def _render_pdf(tmp_pdf: Path, report: dict, model_label: str) -> None:
    ctx = _extract_report_ctx(report, model_label)
    report = ctx["report"]
    icon_path = _find_icon_path()

    # 逻辑 A4 画布（96dpi 等比尺寸 794 x 1123），映射到 300dpi 高分辨率 PDF 矢量输出
    PW, PH = 794.0, 1123.0
    MX = 38.0
    CW = PW - MX * 2.0


    printer = QPrinter(QPrinter.HighResolution)
    printer.setOutputFormat(QPrinter.PdfFormat)
    printer.setOutputFileName(str(tmp_pdf))
    printer.setDocName(f"{BRAND} · 电池健康报告")
    printer.setPageSize(QPageSize(QPageSize.A4))
    printer.setFullPage(True)
    printer.setPageMargins(QMarginsF(0, 0, 0, 0), QPageLayout.Millimeter)
    printer.setResolution(300)

    # 预先准备数据与各区块高度，自动适配单页呼吸感
    notes: list[str] = list(report.get("notes") or [])
    fcc = report.get("charge_full_mah")
    pred_fcc = report.get("predicted_fcc")
    src_rows: list[tuple[str, str]] = []
    if fcc:
        src_rows.append(("满充容量 FCC", ctx["fcc_src"]))
    elif pred_fcc:
        src_rows.append(("满充容量 FCC（预测）", f"{ctx['cap_src_label']}（未满充预测）"))
    if report.get("rated_mah"):
        src_rows.append(("额定容量", report.get("rated_source") or "未知"))
    if report.get("typical_mah"):
        src_rows.append(("典型容量", report.get("typical_source") or "未知"))
    if report.get("cycles") is not None:
        src_rows.append(("循环次数", report.get("cycles_source") or "未知"))
    if report.get("system_soh") is not None:
        src_rows.append(("厂商口径 SOH", report.get("system_soh_source") or "厂商 BMS 上报"))

    f_note = theme.make_font(10.0, QFont.Normal)
    wrapped_notes = [_wrap_text_height(f_note, n, CW - 48.0, 1.48) for n in notes]
    notes_body_h = sum(h + 4.5 for _, h in wrapped_notes) - (4.5 if wrapped_notes else 0.0)
    h_notes = (36.0 + notes_body_h + 12.0) if notes else 0.0

    row_h_src = 21.5
    h_src = (36.0 + len(src_rows) * row_h_src + 10.0) if src_rows else 0.0

    show_warn = bool(ctx["warn_title"])
    warning_font = theme.make_font(9.5, QFont.Normal)
    warning_lines, warning_height = _wrap_text_height(warning_font, ctx["warn_body"], CW - 68.0)
    h_warn = max(54.0, 34.0 + warning_height) if show_warn else 0.0
    show_conclusion = ctx["grade_allowed"]
    concl_text = (
        f"当前 SOH 为 {ctx['health']:.1f}%（{ctx['caliber']}），评级「{ctx['verdict']}」。{ctx['advice']}"
        if show_conclusion
        else ""
    )
    f_concl = theme.make_font(10.2, QFont.Normal)
    concl_lines, concl_th = _wrap_text_height(f_concl, concl_text, CW - 44.0, 1.48) if show_conclusion else ([], 0.0)
    h_concl = (29.0 + concl_th + 13.0) if show_conclusion else 0.0

    h_header = 84.0
    h_hero = 200.0
    h_grid = 160.0
    h_rating = 152.0
    h_guide = 142.0
    h_footer = 30.0

    fixed_blocks = [h for h in (h_header, h_warn, h_hero, h_grid, h_notes, h_src, h_rating, h_guide, h_concl) if h > 0]
    n_gaps = len(fixed_blocks) - 1
    top_pad = 30.0
    bot_pad = 24.0
    avail_h = PH - top_pad - bot_pad - h_footer - 12.0
    sum_h = sum(fixed_blocks)

    # 根据实际内容量自动计算最佳间距与缩放
    raw_gap = (avail_h - sum_h) / max(1, n_gaps)
    gap = max(9.0, min(16.0, raw_gap))
    total_needed = sum_h + gap * n_gaps
    v_scale = min(1.0, avail_h / total_needed) if total_needed > avail_h else 1.0

    # 预计算所有卡片逻辑矩形（光学玻璃底层与矢量前景共用同一坐标）
    cy = top_pad
    hdr_r = QRectF(MX, cy, CW, h_header)
    cy += h_header + gap
    wr = QRectF(MX, cy, CW, h_warn) if show_warn else None
    if show_warn:
        cy += h_warn + gap
    hero_gap = 14.0
    gauge_w = 248.0
    right_w = CW - gauge_w - hero_gap
    g_card = QRectF(MX, cy, gauge_w, h_hero)
    r_card = QRectF(MX + gauge_w + hero_gap, cy, right_w, h_hero)
    cy += h_hero + gap
    tg = 10.0
    tw = (CW - tg * 2.0) / 3.0
    th = (h_grid - tg) / 2.0
    grid_y = cy
    cy += h_grid + gap
    nr = QRectF(MX, cy, CW, h_notes) if notes else None
    if notes:
        cy += h_notes + gap
    sr = QRectF(MX, cy, CW, h_src) if src_rows else None
    if src_rows:
        cy += h_src + gap
    rr = QRectF(MX, cy, CW, h_rating)
    cy += h_rating + gap
    gw = (CW - 12.0) * 0.5
    lc = QRectF(MX, cy, gw, h_guide)
    rc = QRectF(MX + gw + 12.0, cy, gw, h_guide)
    cy += h_guide + gap
    cr_concl = QRectF(MX, cy, CW, h_concl) if show_conclusion else None
    ccol_concl = (
        theme.BAD if ctx["danger"] else (theme.GOOD if (ctx["health"] or 0) >= 90 else theme.ACCENT)
    ) if show_conclusion else theme.ACCENT

    # Pass 1: 高分辨率光栅化光学液态玻璃底层（极光网格 + 7层玻璃卡壳 + 徽章 + 表盘 + 评级尺）
    # 彻底规避 Qt QPdfEngine 在多段透明渐变 / 锥形渐变上的 /SMask 暗带兼容性问题，
    # 同时所有正文、数字、表格、图标、胶囊与页脚保持 100% 原生可选中矢量！
    bg_scale = 2.5
    bg_img = QImage(int(round(PW * bg_scale)), int(round(PH * bg_scale)), QImage.Format_RGB32)
    bg_img.fill(QColor("#F3F6FD"))
    bp = QPainter(bg_img)
    bp.setRenderHint(QPainter.Antialiasing, True)
    bp.setRenderHint(QPainter.TextAntialiasing, True)
    bp.setRenderHint(QPainter.SmoothPixmapTransform, True)
    bp.scale(bg_scale, bg_scale)

    theme.draw_aurora_backdrop(bp, QRectF(0, 0, PW, PH), phase=0.25, intensity=0.72, for_print=True)
    bp.save()
    if v_scale < 0.999:
        dx_scale = PW * (1.0 - v_scale) * 0.5
        bp.translate(dx_scale, top_pad * (1.0 - v_scale))
        bp.scale(v_scale, v_scale)

    theme.draw_liquid_glass(bp, hdr_r, radius=20.0, strength=1.18, shadow=True, shadow_alpha=0.82, elevated=True)
    _draw_app_emblem(bp, QRectF(hdr_r.left() + 18.0, hdr_r.top() + 18.0, 48.0, 48.0), icon_path)
    accent_line = QLinearGradient(MX + 22, 0, MX + CW - 22, 0)
    accent_line.setColorAt(0.0, QColor(90, 108, 246, 0))
    accent_line.setColorAt(0.20, QColor(90, 108, 246, 145))
    accent_line.setColorAt(0.55, QColor(142, 109, 247, 130))
    accent_line.setColorAt(0.85, QColor(48, 209, 148, 105))
    accent_line.setColorAt(1.0, QColor(48, 209, 148, 0))
    bp.setPen(Qt.NoPen)
    bp.setBrush(accent_line)
    bp.drawRoundedRect(QRectF(MX + 22.0, hdr_r.bottom() - 2.2, CW - 44.0, 2.0), 1.0, 1.0)

    if wr is not None:
        theme.draw_liquid_glass(
            bp, wr, radius=14.0, strength=1.12, tint="#FFF2D6", tint_alpha=128, shadow=True, shadow_alpha=0.58
        )

    theme.draw_liquid_glass(bp, g_card, radius=20.0, strength=1.15, shadow=True, shadow_alpha=0.82, elevated=True)
    charts.paint_donut_gauge(
        bp,
        QRectF(g_card.left() + 18.0, g_card.top() + 7.0, gauge_w - 36.0, h_hero - 34.0),
        ctx["base"],
        label=ctx["base_label"],
        sub=ctx["gauge_sub"],
        danger=ctx["danger"],
        muted=not ctx["is_full"],
    )
    theme.draw_liquid_glass(bp, r_card, radius=20.0, strength=1.15, shadow=True, shadow_alpha=0.82, elevated=True)

    for r_idx in range(2):
        for c_idx in range(3):
            tr = QRectF(MX + c_idx * (tw + tg), grid_y + r_idx * (th + tg), tw, th)
            theme.draw_liquid_glass(bp, tr, radius=15.0, strength=1.08, shadow=True, shadow_alpha=0.72)

    if nr is not None:
        theme.draw_liquid_glass(bp, nr, radius=16.0, strength=1.10, shadow=True, shadow_alpha=0.68)
    if sr is not None:
        theme.draw_liquid_glass(bp, sr, radius=16.0, strength=1.10, shadow=True, shadow_alpha=0.68)

    theme.draw_liquid_glass(bp, rr, radius=18.0, strength=1.14, shadow=True, shadow_alpha=0.76)
    charts.paint_rating_bar(
        bp,
        QRectF(MX + 10.0, rr.top() + 32.0, CW - 20.0, 84.0),
        ctx["rating_pct"],
        rated=ctx["grade_allowed"],
        compact=True,
    )

    theme.draw_liquid_glass(bp, lc, radius=16.0, strength=1.08, shadow=True, shadow_alpha=0.66)
    theme.draw_liquid_glass(bp, rc, radius=16.0, strength=1.08, shadow=True, shadow_alpha=0.66)

    if cr_concl is not None:
        theme.draw_liquid_glass(
            bp, cr_concl, radius=15.0, strength=1.14, tint=ccol_concl, tint_alpha=18, shadow=True, shadow_alpha=0.64
        )
    bp.restore()
    bp.end()

    p = QPainter()
    if not p.begin(printer):
        raise OSError("PDF 渲染器初始化失败")

    try:
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)

        dev_rect = printer.pageRect(QPrinter.DevicePixel)
        p.setWindow(0, 0, int(PW), int(PH))
        p.setViewport(0, 0, int(dev_rect.width()), int(dev_rect.height()))

        # 铺贴高清液态玻璃光学底层
        p.drawImage(QRectF(0, 0, PW, PH), bg_img)

        # Pass 2: 100% 原生矢量前景（文字可选中搜索，缩放无限清晰）
        p.save()
        if v_scale < 0.999:
            dx_scale = PW * (1.0 - v_scale) * 0.5
            p.translate(dx_scale, top_pad * (1.0 - v_scale))
            p.scale(v_scale, v_scale)

        y = hdr_r.top()

        # ── 1. 顶部刊头矢量文字与状态胶囊 ──
        tx = MX + 80.0
        p.setFont(theme.make_font(9.0, QFont.DemiBold, numeric=True, letter_spacing=0.55))
        p.setPen(QColor(theme.ACCENT))
        p.drawText(QRectF(tx, y + 13.0, 380.0, 14.0), Qt.AlignLeft | Qt.AlignVCenter, f"{BRAND.upper()}  ·  BATTERY HEALTH REPORT")

        p.setFont(theme.make_font(22, QFont.Bold, letter_spacing=0.2))
        p.setPen(QColor(theme.INK))
        device_title = _ellipsize(p.font(), ctx["title"], 284)
        p.drawText(QRectF(tx, y + 27.0, 450.0, 30.0), Qt.AlignLeft | Qt.AlignVCenter, f"{device_title}  电池健康报告")

        p.setFont(theme.make_font(10.0, QFont.Normal))
        p.setPen(QColor(theme.MUT))
        p.drawText(QRectF(tx, y + 57.0, 460.0, 16.0), Qt.AlignLeft | Qt.AlignVCenter, _ellipsize(p.font(), ctx["meta_short"], 445))

        # 右侧状态胶囊 + 报告日期
        status_label = ctx["status"]
        status_col = ctx["hcolor"]
        f_st = theme.make_font(10.0, QFont.DemiBold)
        sw = QFontMetrics(f_st).horizontalAdvance(status_label) + 34.0
        st_rect = QRectF(hdr_r.right() - 18.0 - sw, y + 21.0, sw, 26.0)
        _draw_pill_badge(p, st_rect, status_label, status_col, font_px=10, with_dot=True, filled_alpha=30)

        p.setFont(theme.make_font(8.5, QFont.Medium, numeric=True))
        p.setPen(QColor(theme.MUT_SOFT))
        p.drawText(
            QRectF(hdr_r.right() - 180.0, y + 53.0, 162.0, 15.0),
            Qt.AlignRight | Qt.AlignVCenter,
            f"生成于 {datetime.now():%Y-%m-%d %H:%M}",
        )

        # ── 2. 未满充暖琥珀警示条（条件显示） ──
        if wr is not None:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.WARN))
            p.drawRoundedRect(QRectF(wr.left() + 6.0, wr.top() + 8.0, 4.0, wr.height() - 16.0), 2.0, 2.0)

            ic_r = QRectF(wr.left() + 20.0, wr.center().y() - 11.0, 22.0, 22.0)
            p.setBrush(QColor(theme.WARN))
            p.drawEllipse(ic_r)
            theme.draw_icon(p, "alert", ic_r.adjusted(3, 3, -3, -3), "#FFFFFF", pen_w=1.8)

            p.setFont(theme.make_font(11.0, QFont.Bold))
            p.setPen(QColor(theme.WARN_DEEP))
            p.drawText(QRectF(wr.left() + 52.0, wr.top() + 9.0, CW - 68.0, 16.0), Qt.AlignLeft | Qt.AlignVCenter, ctx["warn_title"])
            _draw_wrapped_lines(p, warning_font, theme.WARN_TEXT, wr.left() + 52.0,
                                wr.top() + 27.0, CW - 68.0, warning_lines)

        # ── 3. 核心 Hero 卡片行（左：表盘来源微胶囊；右：FCC 与口径对比） ──
        src_chip_txt = f"FCC 来源：{ctx['cap_src_label'] or ctx['fcc_src'] or '未知'}"
        f_sc = theme.make_font(8.8, QFont.Medium)
        sc_w = min(gauge_w - 28.0, QFontMetrics(f_sc).horizontalAdvance(src_chip_txt) + 18.0)
        sc_r = QRectF(g_card.center().x() - sc_w * 0.5, g_card.bottom() - 26.0, sc_w, 18.0)
        p.setPen(QPen(QColor(255, 255, 255, 220), 0.8))
        p.setBrush(QColor(242, 246, 255, 195))
        p.drawRoundedRect(sc_r, 9.0, 9.0)
        p.setFont(f_sc)
        p.setPen(QColor(theme.MUT))
        p.drawText(sc_r, Qt.AlignCenter, src_chip_txt)

        rx = r_card.left() + 24.0
        ry = r_card.top() + 18.0
        _draw_section_header(p, rx, ry, "battery", f"满充容量 FCC  ·  {ctx['cap_src_label']}", theme.ACCENT, font_px=10)

        # 右上角评级徽章
        vw = QFontMetrics(theme.make_font(10.0, QFont.DemiBold)).horizontalAdvance(ctx["verdict"]) + 30.0
        _draw_pill_badge(p, QRectF(r_card.right() - 22.0 - vw, ry - 1.0, vw, 22.0), ctx["verdict"], ctx["hcolor"], font_px=10, with_dot=True)

        show_fcc = fcc or pred_fcc
        if show_fcc:
            _draw_split_value(p, rx, ry + 66.0, f"{show_fcc:.0f}", "mAh", 40, 15, theme.INK, theme.MUT)
            if not fcc and pred_fcc:
                p.setFont(theme.make_font(9.5, QFont.Medium))
                p.setPen(QColor(theme.WARN))
                p.drawText(QRectF(rx, ry + 72.0, 220.0, 15.0), Qt.AlignLeft | Qt.AlignVCenter, "未满充预测值（仅供参考）")
        else:
            p.setFont(theme.make_font(34, QFont.Bold))
            p.setPen(QColor(theme.MUT))
            p.drawText(QPointF(rx, ry + 64.0), "—")

        # 容积占比细进度条（FCC vs 典型/额定容量）
        ref_cap = report.get("typical_mah") or report.get("rated_mah")
        bar_y = r_card.top() + 109.0
        bar_w = right_w - 48.0
        if show_fcc and ref_cap and not ctx["missing_basis"]:
            ratio = float(show_fcc) / float(ref_cap)
            fill = min(1.0, ratio)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(88, 106, 154, 28))
            p.drawRoundedRect(QRectF(rx, bar_y, bar_w, 7.0), 3.5, 3.5)
            fg = QLinearGradient(rx, 0, rx + bar_w * fill, 0)
            if ctx["danger"]:
                fg.setColorAt(0.0, QColor(theme.BAD))
                fg.setColorAt(1.0, QColor(theme.BAD_BRIGHT))
            else:
                fg.setColorAt(0.0, QColor(theme.ACCENT))
                fg.setColorAt(1.0, QColor(theme.ACCENT_2))
            p.setBrush(fg)
            p.drawRoundedRect(QRectF(rx, bar_y, max(7.0, bar_w * fill), 7.0), 3.5, 3.5)
            p.setFont(theme.make_font(8.8, QFont.Medium, numeric=True))
            p.setPen(QColor(theme.MUT_SOFT))
            ref_lbl = f"相对{'典型' if report.get('typical_mah') else '额定'}容量 {ref_cap:.0f} mAh"
            p.drawText(QRectF(rx, bar_y + 10.0, bar_w * 0.72, 13.0), Qt.AlignLeft | Qt.AlignVCenter, ref_lbl)
            p.drawText(QRectF(rx, bar_y + 10.0, bar_w, 13.0), Qt.AlignRight | Qt.AlignVCenter, f"{ratio * 100:.1f}%")

        # 底部 3 个口径信息微卡片
        chip_y = r_card.bottom() - 52.0
        chip_h = 36.0
        chip_gap = 8.0
        chip_w = (bar_w - chip_gap * 2.0) / 3.0
        hp = report.get("health_pct")
        ht = report.get("health_typical")
        sys_s = report.get("system_soh")
        delta_s = ""
        if sys_s is not None and ctx["base"] is not None:
            delta_s = f" ({sys_s - ctx['base']:+.0f}点)"
        sub_chips = [
            ("SOH · 额定口径", f"{hp:.1f}%" if hp is not None else "—", theme.INK),
            ("SOH · 典型口径", f"{ht:.1f}%" if ht is not None else "—", theme.ACCENT if ht is not None else theme.MUT),
            ("厂商口径 SOH", f"{sys_s:.1f}%{delta_s}" if sys_s is not None else "未开放", theme.INK2 if sys_s is not None else theme.MUT_SOFT),
        ]
        for ci, (ck, cv, cc) in enumerate(sub_chips):
            cr = QRectF(rx + ci * (chip_w + chip_gap), chip_y, chip_w, chip_h)
            p.setPen(QPen(QColor(255, 255, 255, 220), 0.9))
            p.setBrush(QColor(242, 246, 255, 175))
            p.drawRoundedRect(cr, 10.0, 10.0)
            p.setFont(theme.make_font(8.2, QFont.Medium))
            p.setPen(QColor(theme.MUT_SOFT))
            p.drawText(QRectF(cr.left() + 9.0, cr.top() + 4.0, chip_w - 16.0, 12.0), Qt.AlignLeft | Qt.AlignVCenter, ck)
            p.setFont(theme.make_font(11.0, QFont.Bold, numeric=True))
            p.setPen(QColor(cc))
            p.drawText(QRectF(cr.left() + 9.0, cr.top() + 17.0, chip_w - 16.0, 15.0), Qt.AlignLeft | Qt.AlignVCenter, cv)

        # ── 4. 2×3 核心指标液态玻璃磁贴（矢量前景） ──
        cyc = report.get("cycles")
        lvl = report.get("level_pct")
        temp = report.get("temp_c")
        rated = report.get("rated_mah")
        typ = report.get("typical_mah")
        volt = report.get("voltage_v")

        lcolor = theme.GOOD if (lvl is not None and lvl >= 40) else (theme.WARN if lvl is not None else None)
        tcolor = theme.BAD if (temp is not None and temp >= 45) else (theme.WARN if (temp is not None and temp >= 40) else None)
        status_sub = report.get("status_text", "") or ""
        if ctx["is_full"] and report.get("status_code") == 2:
            status_sub = "100%（充电中）"

        tiles_spec = [
            (0, 0, "循环次数", f"{cyc}" if cyc is not None else "不可读", "次" if cyc is not None else "", report.get("cycles_source", "") or "系统未提供", "cycles", theme.ACCENT_2, None, None),
            (0, 1, "荷电状态 SOC", f"{lvl:.0f}" if lvl is not None else "—", "%" if lvl is not None else "", status_sub, "bolt", lcolor or theme.GOOD, lcolor, (lvl / 100.0 if lvl is not None else None)),
            (0, 2, "电池温度", f"{temp:.1f}" if temp is not None else "—", "°C" if temp is not None else "", "适宜区间 15–35 °C", "temp", tcolor or "#2B95E8", tcolor, None),
            (1, 0, "额定容量", f"{rated:.0f}" if rated else "—", "mAh" if rated else "", report.get("rated_source", "") or "出厂保证下限", "battery", theme.ACCENT, None, None),
            (1, 1, "典型容量", f"{typ:.0f}" if typ else "—", "mAh" if typ else "", report.get("typical_source", "") or "官方标称值", "spark", "#7B68F6", None, None),
            (1, 2, "端电压", f"{volt:.3f}" if volt is not None else "—", "V" if volt is not None else "", "实时电芯电压", "volt", "#149B8C", None, None),
        ]
        for r_idx, c_idx, lb, nv, uv, sb, icn, icc, vc, pf in tiles_spec:
            tr = QRectF(MX + c_idx * (tw + tg), grid_y + r_idx * (th + tg), tw, th)
            _draw_metric_tile(p, tr, lb, nv, uv, sb, icn, icc, vc, compact=True, progress_frac=pf, draw_shell=False)

        # ── 5. 说明（条件显示） ──
        if nr is not None:
            _draw_section_header(p, MX + 16.0, nr.top() + 10.0, "info", "诊断说明", theme.ACCENT, font_px=10)
            ny = nr.top() + 36.0
            for lines_n, lh_tot in wrapped_notes:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(theme.ACCENT))
                p.drawEllipse(QPointF(MX + 22.0, ny + f_note.pixelSize() * 0.74), 2.5, 2.5)
                _draw_wrapped_lines(p, f_note, theme.INK2, MX + 32.0, ny, CW - 48.0, lines_n, 1.48)
                ny += lh_tot + 4.5

        # ── 6. 数据来源表（条件显示） ──
        if sr is not None:
            _draw_section_header(p, MX + 16.0, sr.top() + 10.0, "usb", "数据来源", "#546898", font_px=10)
            sy = sr.top() + 36.0
            f_sk = theme.make_font(9.2, QFont.Medium)
            f_sv = theme.make_font(9.2, QFont.Normal)
            for i_s, (sk, sv) in enumerate(src_rows):
                row_r = QRectF(MX + 14.0, sy, CW - 28.0, row_h_src)
                if i_s % 2 == 0:
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor(238, 243, 255, 130))
                    p.drawRoundedRect(row_r, 6.0, 6.0)
                p.setFont(f_sk)
                p.setPen(QColor(theme.MUT))
                p.drawText(QRectF(row_r.left() + 10.0, sy, CW * 0.34, row_h_src), Qt.AlignLeft | Qt.AlignVCenter, sk)
                p.setFont(f_sv)
                p.setPen(QColor(theme.INK2))
                p.drawText(QRectF(row_r.left() + CW * 0.36, sy, CW * 0.56, row_h_src), Qt.AlignLeft | Qt.AlignVCenter, _ellipsize(f_sv, str(sv), CW * 0.56))
                sy += row_h_src

        # ── 7. 评级参考（保留并精雕细节，评级尺已在高清光学层绘制） ──
        _draw_section_header(p, MX + 16.0, rr.top() + 11.0, "scale", "评级参考", theme.GOOD, font_px=10)

        badge_lbl = f"当前评级 · {ctx['verdict']}" if ctx["grade_allowed"] else ctx["status"]
        bw_r = QFontMetrics(theme.make_font(9.0, QFont.DemiBold)).horizontalAdvance(badge_lbl) + 26.0
        _draw_pill_badge(p, QRectF(rr.right() - 16.0 - bw_r, rr.top() + 10.0, bw_r, 19.5), badge_lbl, ctx["hcolor"], font_px=9, with_dot=True)

        p.setPen(QPen(QColor(88, 106, 154, 30), 0.75))
        p.drawLine(QPointF(MX + 18.0, rr.top() + 118.0), QPointF(MX + CW - 18.0, rr.top() + 118.0))
        f_rn = theme.make_font(9.2, QFont.Normal)
        rn_lines, _ = _wrap_text_height(
            f_rn,
            "满充、完成加充与静置测试条件，且容量基准可信时评级；不同来源的 SOH 可能有差异。",
            CW - 36.0,
            1.42,
        )
        _draw_wrapped_lines(p, f_rn, theme.MUT, MX + 18.0, rr.top() + 122.0, CW - 36.0, rn_lines, 1.42)

        # ── 8. 建议测试条件 & 测试步骤 双栏卡片（矢量前景） ──
        _draw_section_header(p, lc.left() + 16.0, lc.top() + 10.0, "shield", "建议测试条件", "#149B8C", font_px=10)
        conds = (
            "避免高温、低温和暴晒，电池温度 15–35 °C 更稳",
            "充到 100% 后继续加充 20–40 分钟（至少 20 分钟）；刚充到 100% 时误差偏大，完成全部测试步骤后息屏静置 2 分钟再采集。",
        )
        f_g = theme.make_font(9.4, QFont.Normal)
        cy_l = lc.top() + 37.0
        for cond in conds:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#149B8C"))
            p.drawEllipse(QPointF(lc.left() + 22.0, cy_l + 6.8), 2.5, 2.5)
            clines, ch = _wrap_text_height(f_g, cond, gw - 44.0, 1.48)
            _draw_wrapped_lines(p, f_g, theme.INK2, lc.left() + 31.0, cy_l, gw - 44.0, clines, 1.48)
            cy_l += ch + 8.0

        _draw_section_header(p, rc.left() + 16.0, rc.top() + 10.0, "steps", "测试步骤", theme.ACCENT, font_px=10)
        steps = (
            "数据线连接电脑，耐心等几秒",
            "有弹窗选「传输文件」，无弹窗忽略",
            "设置 → 关于手机，连点版本号 7 次",
            "打开「USB 调试」，有弹窗点允许",
            "完成全部步骤后，息屏 2 分钟再采集",
        )
        cy_r = rc.top() + 34.0
        f_num = theme.make_font(8.2, QFont.Bold, numeric=True)
        for idx_st, st_txt in enumerate(steps, 1):
            nr_b = QRectF(rc.left() + 16.0, cy_r + 1.0, 14.0, 14.0)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(90, 108, 246, 28))
            p.drawEllipse(nr_b)
            p.setFont(f_num)
            p.setPen(QColor(theme.ACCENT))
            p.drawText(nr_b, Qt.AlignCenter, str(idx_st))
            p.setFont(theme.make_font(9.1, QFont.Normal))
            p.setPen(QColor(theme.INK2))
            p.drawText(QRectF(rc.left() + 36.0, cy_r, gw - 50.0, 16.0), Qt.AlignLeft | Qt.AlignVCenter, st_txt)
            cy_r += 15.8
        p.setFont(theme.make_font(8.2, QFont.Normal))
        p.setPen(QColor(theme.MUT_SOFT))
        p.drawText(QRectF(rc.left() + 16.0, rc.bottom() - 18.0, gw - 30.0, 13.0), Qt.AlignLeft | Qt.AlignVCenter, "只在信任的电脑上允许调试，完成后可关闭 USB 调试。")

        # ── 9. 结论卡片（满充且有健康度时显示） ──
        if cr_concl is not None:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(ccol_concl))
            p.drawRoundedRect(QRectF(cr_concl.left() + 7.0, cr_concl.top() + 9.0, 4.0, cr_concl.height() - 18.0), 2.0, 2.0)

            p.setFont(theme.make_font(10.0, QFont.Bold))
            p.setPen(QColor(ccol_concl))
            p.drawText(QRectF(cr_concl.left() + 22.0, cr_concl.top() + 8.0, 180.0, 16.0), Qt.AlignLeft | Qt.AlignVCenter, "检测结论")
            _draw_wrapped_lines(p, f_concl, theme.INK, cr_concl.left() + 22.0, cr_concl.top() + 26.0, CW - 40.0, concl_lines, 1.48)

        p.restore()

        # ── 10. 页脚免责声明 ──
        fy = PH - bot_pad - h_footer
        p.setPen(QPen(QColor(88, 106, 154, 42), 0.75))
        p.drawLine(QPointF(MX, fy), QPointF(MX + CW, fy))
        p.setFont(theme.make_font(8.5, QFont.Normal))
        p.setPen(QColor(theme.MUT_SOFT))
        footer_txt = f"{ctx['data_note']}  ·  {datetime.now():%Y-%m-%d %H:%M}  ·  仅供参考，不能作为售后结论。"
        p.drawText(QRectF(MX, fy + 6.0, CW - 90.0, 18.0), Qt.AlignLeft | Qt.AlignVCenter, footer_txt)
        p.setFont(theme.make_font(8.5, QFont.DemiBold, numeric=True, letter_spacing=0.6))
        p.setPen(QColor(theme.ACCENT))
        p.drawText(QRectF(MX + CW - 140.0, fy + 6.0, 140.0, 18.0), Qt.AlignRight | Qt.AlignVCenter, BRAND)
    finally:
        p.end()


def _render_report_image(
    report: dict,
    model_label: str = "",
    icon_path: str | Path | None = None,
    scale: float = 2.5,
) -> QImage:
    """Render the latest V4.3.4 overview-style long report; shared by PNG and PDF export."""
    ctx = _extract_report_ctx(report, model_label)
    report = ctx["report"]
    ico = _find_icon_path(icon_path)

    W = 1080.0
    PAD_OUT = 38.0
    FRAME_PAD = 28.0
    CW = W - (PAD_OUT + FRAME_PAD) * 2.0
    GAP = 16.0

    show_warn = bool(ctx["warn_title"])
    notes: list[str] = list(report.get("errors") or []) + list(report.get("notes") or [])
    if ctx["advice"]:
        notes.insert(0, ctx["advice"])
    if not notes:
        notes = ["本次采集没有需要说明的异常。"]
    limit_note = "部分 Android 版本或厂商会限制电池节点，未开放的字段将留空。"
    if limit_note not in notes:
        notes.append(limit_note)

    f_note = theme.make_font(12.5, QFont.Normal)
    wrapped_notes = [_wrap_text_height(f_note, n, CW - 60.0, 1.56) for n in notes]
    notes_body_h = sum(h + 6.0 for _, h in wrapped_notes) - 6.0

    # The latest dashboard has no separate conclusion card: advice is the first 说明 bullet.
    show_concl = False
    concl_lines, concl_th = [], 0.0
    f_concl = theme.make_font(12.5, QFont.Normal)

    h_head = 82.0
    warning_font = theme.make_font(12.2, QFont.Normal)
    warning_lines, warning_height = _wrap_text_height(warning_font, ctx["warn_body"], CW - 80.0)
    h_warn = max(58.0, 40.0 + warning_height) if show_warn else 0.0
    h_hero = 278.0
    h_notes = 46.0 + notes_body_h + 16.0
    h_rating = 178.0
    h_guide = 174.0
    h_concl = 0.0
    h_foot = 34.0

    blocks = [h for h in (h_head, h_warn, h_hero, h_notes, h_rating, h_guide, h_concl) if h > 0]
    frame_h = FRAME_PAD * 2.0 + sum(blocks) + GAP * (len(blocks) - 1) + 14.0 + h_foot
    H = PAD_OUT * 2.0 + frame_h

    img = _png_canvas(W, H, scale)

    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.TextAntialiasing, True)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    p.scale(scale, scale)

    # 1. 全幅极光折射背景
    theme.draw_aurora_backdrop(p, QRectF(0, 0, W, H), phase=0.35, intensity=1.08, for_print=False)

    # 2. 外层悬浮主玻璃画框（Liquid Glass Showcase Sheet）
    frame_r = QRectF(PAD_OUT, PAD_OUT, W - PAD_OUT * 2.0, frame_h)
    theme.draw_liquid_glass(p, frame_r, radius=32.0, strength=0.68, shadow=True, shadow_alpha=1.18, elevated=True)

    x0 = PAD_OUT + FRAME_PAD
    y = PAD_OUT + FRAME_PAD

    # ── 顶部标题栏 ──
    _draw_app_emblem(p, QRectF(x0, y + 10.0, 56.0, 56.0), ico)
    tx = x0 + 74.0
    p.setFont(theme.make_font(10.5, QFont.DemiBold, numeric=True, letter_spacing=1.2))
    p.setPen(QColor(theme.ACCENT))
    p.drawText(QRectF(tx, y + 4.0, 440.0, 16.0), Qt.AlignLeft | Qt.AlignVCenter, f"{BRAND.upper()}  ·  BATTERY HEALTH REPORT")

    p.setFont(theme.make_font(30, QFont.Bold, letter_spacing=-0.3))
    p.setPen(QColor(theme.INK))
    p.drawText(QRectF(tx, y + 20.0, 520.0, 36.0), Qt.AlignLeft | Qt.AlignVCenter, _ellipsize(p.font(), ctx["title"], 520))

    p.setFont(theme.make_font(12.0, QFont.Normal))
    p.setPen(QColor(theme.MUT))
    p.drawText(QRectF(tx, y + 57.0, 560.0, 18.0), Qt.AlignLeft | Qt.AlignVCenter, _ellipsize(p.font(), ctx["meta"], 560))

    # 右侧状态胶囊
    pill_txt = ctx["status"]
    pw_s = QFontMetrics(theme.make_font(12.0, QFont.DemiBold)).horizontalAdvance(pill_txt) + 38.0
    _draw_pill_badge(
        p,
        QRectF(x0 + CW - pw_s, y + 20.0, pw_s, 32.0),
        pill_txt,
        ctx["hcolor"],
        font_px=12,
        with_dot=True,
        filled_alpha=34,
    )

    # 渐变玻璃分割线
    div = QLinearGradient(x0, 0, x0 + CW, 0)
    div.setColorAt(0.0, QColor(88, 106, 154, 0))
    div.setColorAt(0.08, QColor(88, 106, 154, 48))
    div.setColorAt(0.50, QColor(255, 255, 255, 215))
    div.setColorAt(0.92, QColor(88, 106, 154, 42))
    div.setColorAt(1.0, QColor(88, 106, 154, 0))
    p.setPen(Qt.NoPen)
    p.setBrush(div)
    p.drawRect(QRectF(x0, y + h_head - 2.0, CW, 1.2))

    y += h_head + GAP

    # ── 未满充警示条 ──
    if show_warn:
        wr = QRectF(x0, y, CW, h_warn)
        theme.draw_liquid_glass(
            p, wr, radius=16.0, strength=1.10, tint="#FFF0CE", tint_alpha=135, shadow=True, shadow_alpha=0.72
        )
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.WARN))
        p.drawRoundedRect(QRectF(wr.left() + 8.0, wr.top() + 10.0, 4.5, wr.height() - 20.0), 2.25, 2.25)
        ic_r = QRectF(wr.left() + 24.0, wr.center().y() - 12.0, 24.0, 24.0)
        p.drawEllipse(ic_r)
        theme.draw_icon(p, "alert", ic_r.adjusted(3, 3, -3, -3), "#FFFFFF", pen_w=2.0)

        p.setFont(theme.make_font(12.8, QFont.Bold))
        p.setPen(QColor(theme.WARN_DEEP))
        p.drawText(QRectF(wr.left() + 58.0, wr.top() + 10.0, CW - 80.0, 19.0),
                   Qt.AlignLeft | Qt.AlignVCenter, ctx["warn_title"])
        _draw_wrapped_lines(p, warning_font, theme.WARN_TEXT, wr.left() + 58.0,
                            wr.top() + 30.0, CW - 80.0, warning_lines)
        y += h_warn + GAP

    # ── Hero Bento 行（左：环形表盘大卡；右：2×2 指标卡 + 基准参数玻璃条） ──
    gw_hero = 292.0
    gap_h = 16.0
    rw_hero = CW - gw_hero - gap_h

    g_card = QRectF(x0, y, gw_hero, h_hero)
    theme.draw_liquid_glass(p, g_card, radius=24.0, strength=1.12, shadow=True, shadow_alpha=0.92, elevated=True)
    p.setFont(theme.make_font(10.5, QFont.DemiBold, letter_spacing=0.8))
    p.setPen(QColor(theme.MUT))
    p.drawText(QRectF(g_card.left(), g_card.top() + 12.0, gw_hero, 18.0), Qt.AlignCenter, "健康度评估")
    charts.paint_donut_gauge(
        p,
        QRectF(g_card.left() + 24.0, g_card.top() + 28.0, gw_hero - 48.0, 206.0),
        ctx["base"],
        label=ctx["base_label"],
        sub=ctx["gauge_sub"],
        danger=ctx["danger"],
        muted=not ctx["is_full"],
    )
    gnote = f"满充容量来源  ·  {ctx['cap_src_label']}" + ("（未满充预测）" if ctx["predicted"] else "") + (" · 基准缺失" if ctx["missing_basis"] else "")
    f_gn = theme.make_font(10.5, QFont.Medium)
    gn_w = min(gw_hero - 30.0, QFontMetrics(f_gn).horizontalAdvance(gnote) + 22.0)
    gn_r = QRectF(g_card.center().x() - gn_w * 0.5, g_card.bottom() - 34.0, gn_w, 22.0)
    p.setPen(QPen(QColor(255, 255, 255, 220), 0.9))
    p.setBrush(QColor(255, 255, 255, 130))
    p.drawRoundedRect(gn_r, 11.0, 11.0)
    p.setFont(f_gn)
    p.setPen(QColor(theme.MUT))
    p.drawText(gn_r, Qt.AlignCenter, gnote)

    # 右侧 2×2 磁贴 + 底部元数据玻璃条（总高度与左侧表盘卡严格齐平）
    meta_h = 54.0
    tg = 12.0
    tw_m = (rw_hero - tg) * 0.5
    th_m = (h_hero - meta_h - tg * 2.0) * 0.5
    rx0 = x0 + gw_hero + gap_h

    fcc = report.get("charge_full_mah")
    pred_fcc = report.get("predicted_fcc")
    cyc = report.get("cycles")
    lvl = report.get("level_pct")
    temp = report.get("temp_c")
    volt = report.get("voltage_v")
    lcolor = theme.GOOD if (lvl is not None and lvl >= 40) else (theme.WARN if lvl is not None else None)
    tcolor = theme.BAD if (temp is not None and temp >= 45) else (theme.WARN if (temp is not None and temp >= 40) else None)
    status_sub = report.get("status_text") or "—"
    temp_sub = f"端电压  {volt:.3f} V" if volt is not None else "端电压不可读"

    fcc_num = f"{fcc:.0f}" if fcc else (f"{pred_fcc:.0f}" if pred_fcc else "—")
    fcc_sub = "预测值" if (ctx["predicted"] and not fcc) else (ctx["cap_src_label"] or "满充容量")
    _draw_metric_tile(p, QRectF(rx0, y, tw_m, th_m), "满充容量 FCC", fcc_num, "mAh" if (fcc or pred_fcc) else "", fcc_sub, "battery", theme.ACCENT)
    _draw_metric_tile(p, QRectF(rx0 + tw_m + tg, y, tw_m, th_m), "循环次数", f"{cyc}" if cyc is not None else "—", "次" if cyc is not None else "", report.get("cycles_source", "") or "设备未提供", "cycles", theme.ACCENT_2)
    _draw_metric_tile(p, QRectF(rx0, y + th_m + tg, tw_m, th_m), "荷电状态 SOC", f"{lvl:.0f}" if lvl is not None else "—", "%" if lvl is not None else "", status_sub, "bolt", lcolor or theme.GOOD, lcolor, progress_frac=(lvl / 100.0 if lvl is not None else None))
    _draw_metric_tile(p, QRectF(rx0 + tw_m + tg, y + th_m + tg, tw_m, th_m), "电池温度", f"{temp:.1f}" if temp is not None else "—", "°C" if temp is not None else "", temp_sub, "temp", tcolor or "#2B95E8", tcolor)

    # 底部对齐的元数据玻璃条
    mr = QRectF(rx0, y + h_hero - meta_h, rw_hero, meta_h)
    theme.draw_liquid_glass(p, mr, radius=16.0, strength=1.02, shadow=True, shadow_alpha=0.72)

    rated, typ = report.get("rated_mah"), report.get("typical_mah")
    hp, ht, sys_soh = report.get("health_pct"), report.get("health_typical"), report.get("system_soh")

    def _m(v):
        return f"{float(v):.0f} mAh" if v is not None else "—"

    def _p(v):
        return f"{float(v):.1f}%" if v is not None else "—"

    cells5 = (
        ("额定容量", _m(rated)),
        ("典型容量", _m(typ)),
        ("额定健康度", _p(hp)),
        ("典型健康度", _p(ht)),
        ("厂商健康度", _p(sys_soh)),
    )
    col5 = (rw_hero - 24.0) / 5.0
    for ci, (c_lab, c_val) in enumerate(cells5):
        cx = mr.left() + 12.0 + ci * col5
        p.setFont(theme.make_font(9.2, QFont.Medium))
        p.setPen(QColor(theme.MUT))
        p.drawText(QRectF(cx, mr.top() + 7.0, col5 - 5.0, 16.0), Qt.AlignLeft | Qt.AlignVCenter, c_lab)
        p.setFont(theme.make_font(12.2, QFont.Bold, numeric=True))
        p.setPen(QColor(theme.INK))
        p.drawText(QRectF(cx, mr.top() + 26.0, col5 - 5.0, 19.0), Qt.AlignLeft | Qt.AlignVCenter, c_val)

    y += h_hero + GAP

    # ── 说明卡片 ──
    nr = QRectF(x0, y, CW, h_notes)
    theme.draw_liquid_glass(p, nr, radius=20.0, strength=1.06, shadow=True, shadow_alpha=0.82)
    _draw_section_header(p, x0 + 20.0, y + 13.0, "info", "说明", theme.ACCENT, font_px=11)
    ny = y + 44.0
    for lns, lh_tot in wrapped_notes:
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.ACCENT))
        p.drawEllipse(QPointF(x0 + 27.0, ny + f_note.pixelSize() * 0.78), 3.0, 3.0)
        _draw_wrapped_lines(p, f_note, theme.INK2, x0 + 39.0, ny, CW - 60.0, lns, 1.56)
        ny += lh_tot + 6.0
    y += h_notes + GAP

    # ── 评级参考卡片（精雕细节） ──
    rr = QRectF(x0, y, CW, h_rating)
    theme.draw_liquid_glass(p, rr, radius=22.0, strength=1.10, shadow=True, shadow_alpha=0.86)
    _draw_section_header(p, x0 + 20.0, y + 14.0, "scale", "评级参考", theme.GOOD, font_px=11)
    r_badge = ctx["verdict"] if ctx["grade_allowed"] else ctx["status"]
    rbw = QFontMetrics(theme.make_font(10.5, QFont.DemiBold)).horizontalAdvance(r_badge) + 30.0
    _draw_pill_badge(p, QRectF(rr.right() - 20.0 - rbw, y + 12.0, rbw, 23.0), r_badge, ctx["hcolor"], font_px=10, with_dot=True)

    charts.paint_rating_bar(
        p,
        QRectF(x0 + 14.0, y + 42.0, CW - 28.0, 94.0),
        ctx["rating_pct"],
        rated=ctx["grade_allowed"],
        compact=True,
    )
    p.setPen(QPen(QColor(88, 106, 154, 34), 0.9))
    p.drawLine(QPointF(x0 + 20.0, y + 141.0), QPointF(x0 + CW - 20.0, y + 141.0))
    p.setFont(theme.make_font(11.3, QFont.Normal))
    p.setPen(QColor(theme.MUT))
    _rating_note = "若读数准确，低于 80% 时，续航会明显缩短，充电速度变慢，高负载下更容易降频、卡顿，低电量下也可能直接关机，建议考虑更换电池。"
    p.drawText(
        QRectF(x0 + 20.0, y + 147.0, CW - 40.0, 22.0),
        Qt.AlignLeft | Qt.AlignVCenter,
        _ellipsize(p.font(), _rating_note, CW - 40.0),
    )
    y += h_rating + GAP

    # ── 底部三栏指南卡片：建议测试条件 / USB 调试 / 无线调试 ──
    gw_g = (CW - 24.0) / 3.0
    lc = QRectF(x0, y, gw_g, h_guide)
    uc = QRectF(x0 + gw_g + 12.0, y, gw_g, h_guide)
    wc = QRectF(x0 + (gw_g + 12.0) * 2.0, y, gw_g, h_guide)
    for gr in (lc, uc, wc):
        theme.draw_liquid_glass(p, gr, radius=20.0, strength=1.04, shadow=True, shadow_alpha=0.80)

    _draw_section_header(p, lc.left() + 18.0, y + 13.0, "shield", "建议测试条件", "#149B8C", font_px=11)
    f_cond = theme.make_font(11.2, QFont.Normal)
    cy_l = y + 44.0
    for c_txt in (
        "避免高温、低温和暴晒，电池温度 15–35 °C 更稳",
        "充到 100% 后继续加充 20–40 分钟；刚满电误差偏大，完成后息屏 2 分钟再采集",
    ):
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#149B8C"))
        p.drawEllipse(QPointF(lc.left() + 24.0, cy_l + 8.6), 2.7, 2.7)
        clns, ch = _wrap_text_height(f_cond, c_txt, gw_g - 48.0, 1.5)
        _draw_wrapped_lines(p, f_cond, theme.INK2, lc.left() + 34.0, cy_l, gw_g - 48.0, clns, 1.5)
        cy_l += ch + 9.0

    step_cards = (
        (uc, "usb", "USB 调试", theme.ACCENT, QColor(90, 108, 246), (
            "数据线连接电脑，耐心等几秒",
            "有弹窗选「传输文件」，无弹窗忽略",
            "设置 → 关于手机，连点版本号 7 次",
            "打开「USB 调试」，有弹窗点允许",
            "完成全部步骤后，息屏 2 分钟再采集",
        ), "只在信任的电脑上允许 USB 调试，完成后可关闭。"),
        (wc, "wifi", "无线调试", theme.ACCENT_2, QColor(142, 109, 247), (
            "手机与电脑连同一 Wi-Fi（需 Android 11+）",
            "设置 → 开发者选项，打开「无线调试」",
            "电脑点左侧「无线调试」，用二维码或配对码配对",
            "手机扫码，或在电脑输入手机显示的六位配对码",
            "配对后选择设备连接；完成后息屏 2 分钟采集",
        ), "仅限可信局域网，完成后关闭无线调试。"),
    )
    f_snum = theme.make_font(9.5, QFont.Bold, numeric=True)
    f_stxt = theme.make_font(10.4, QFont.Normal)
    f_sfoot = theme.make_font(9.2, QFont.Normal)
    for rect, icon, title, accent, rgb, steps, foot in step_cards:
        _draw_section_header(p, rect.left() + 18.0, y + 13.0, icon, title, accent, font_px=11)
        cy_s = y + 42.0
        for idx_s, st_t in enumerate(steps, 1):
            sb = QRectF(rect.left() + 18.0, cy_s + 0.8, 15.5, 15.5)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(rgb.red(), rgb.green(), rgb.blue(), 30))
            p.drawEllipse(sb)
            p.setFont(f_snum)
            p.setPen(QColor(accent))
            p.drawText(sb, Qt.AlignCenter, str(idx_s))
            p.setFont(f_stxt)
            p.setPen(QColor(theme.INK2))
            p.drawText(QRectF(rect.left() + 39.0, cy_s, gw_g - 49.0, 17.5),
                       Qt.AlignLeft | Qt.AlignVCenter, st_t)
            cy_s += 19.0
        p.setFont(f_sfoot)
        p.setPen(QColor(theme.MUT_SOFT))
        p.drawText(QRectF(rect.left() + 18.0, rect.bottom() - 23.0, gw_g - 30.0, 14.0),
                   Qt.AlignLeft | Qt.AlignVCenter, foot)

    y += h_guide + GAP

    # ── 结论条（条件显示） ──
    if show_concl:
        cr = QRectF(x0, y, CW, h_concl)
        ccol = theme.BAD if ctx["danger"] else (theme.GOOD if ctx["health"] >= 90 else theme.ACCENT)
        theme.draw_liquid_glass(p, cr, radius=18.0, strength=1.10, tint=ccol, tint_alpha=20, shadow=True, shadow_alpha=0.76)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(ccol))
        p.drawRoundedRect(QRectF(cr.left() + 9.0, cr.top() + 11.0, 4.5, cr.height() - 22.0), 2.25, 2.25)
        p.setFont(theme.make_font(11.0, QFont.Bold))
        p.setPen(QColor(ccol))
        p.drawText(QRectF(cr.left() + 26.0, cr.top() + 10.0, 180.0, 18.0), Qt.AlignLeft | Qt.AlignVCenter, "检测结论")
        _draw_wrapped_lines(p, f_concl, theme.INK, cr.left() + 26.0, cr.top() + 31.0, CW - 54.0, concl_lines, 1.52)
        y += h_concl + GAP

    # ── 底部精致水印栏 ──
    fy = frame_r.bottom() - FRAME_PAD - h_foot + 8.0
    p.setPen(QPen(QColor(88, 106, 154, 38), 0.9))
    p.drawLine(QPointF(x0, fy), QPointF(x0 + CW, fy))
    p.setFont(theme.make_font(10.2, QFont.Normal))
    p.setPen(QColor(theme.MUT_SOFT))
    p.drawText(
        QRectF(x0, fy + 8.0, CW - 140.0, 18.0),
        Qt.AlignLeft | Qt.AlignVCenter,
        f"{ctx['data_note']}  ·  {datetime.now():%Y-%m-%d %H:%M}  ·  仅供参考，不能作为售后结论。",
    )
    p.setFont(theme.make_font(10.5, QFont.DemiBold, numeric=True, letter_spacing=0.8))
    p.setPen(QColor(theme.ACCENT))
    p.drawText(QRectF(x0 + CW - 190.0, fy + 8.0, 190.0, 18.0), Qt.AlignRight | Qt.AlignVCenter, BRAND)

    p.end()

    return img


def export_png(
    dest: str | Path,
    report: dict,
    model_label: str = "",
    icon_path: str | Path | None = None,
    scale: float = 2.5,
) -> Path:
    """导出最新版 2.5x Retina 液态玻璃长图报告。"""
    img = _render_report_image(report, model_label, icon_path, scale)
    return _save_png(img, Path(dest))


# ─────────────────────── 实时监控高清曲线 PNG 导出 ───────────────────────

def _finite_float(val) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if math.isfinite(f) else None


def _extract_monitor_series(samples) -> tuple[list[tuple[str, float]], list[tuple[str, float]], list[str], list[float]]:
    """解析监控样本列表，返回 (temp_pts, power_pts, all_times, levels)。"""
    temp_pts: list[tuple[str, float]] = []
    power_pts: list[tuple[str, float]] = []
    times: list[str] = []
    levels: list[float] = []
    for row in samples or ():
        if not row:
            continue
        t_lbl = str(row[0]) if len(row) > 0 and row[0] is not None else ""
        times.append(t_lbl)
        pw = _finite_float(row[1]) if len(row) > 1 else None
        tm = _finite_float(row[2]) if len(row) > 2 else None
        lv = _finite_float(row[4]) if len(row) > 4 else None
        if pw is not None and 0 <= pw <= 2000:
            power_pts.append((t_lbl, pw))
        if tm is not None and -100 <= tm <= 200:
            temp_pts.append((t_lbl, tm))
        if lv is not None and 0 <= lv <= 100:
            levels.append(lv)
    return temp_pts, power_pts, times, levels


def monitor_has_power(samples) -> bool:
    """判断当前监控采样中是否包含有效的功率曲线数据。"""
    _, power_pts, _, _ = _extract_monitor_series(samples)
    return len(power_pts) > 0


def _monitor_row_datetime(row, prev_dt: datetime | None = None) -> datetime | None:
    if len(row) > 5:
        extra = row[5]
        if isinstance(extra, datetime):
            return extra
        if isinstance(extra, (int, float)):
            try:
                return datetime.fromtimestamp(float(extra))
            except (OSError, OverflowError, ValueError):
                pass
        if isinstance(extra, str) and extra.strip():
            try:
                return datetime.fromisoformat(extra.strip().replace("Z", "+00:00"))
            except ValueError:
                pass
    raw = str(row[0] if len(row) > 0 and row[0] is not None else "").strip()
    if not raw:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%H:%M:%S", "%H:%M"):
        try:
            dt = datetime.strptime(raw, fmt)
            if not fmt.startswith("%Y"):
                base = prev_dt.date() if prev_dt else datetime.now().date()
                dt = datetime.combine(base, dt.time())
                if prev_dt is not None and dt < prev_dt - timedelta(hours=12):
                    dt += timedelta(days=1)
            return dt
        except ValueError:
            continue
    return None


def _format_duration(seconds) -> str:
    try:
        total = max(0, int(round(float(seconds))))
    except (TypeError, ValueError, OverflowError):
        return "—"
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h{m:02d}m{s:02d}s"
    if m:
        return f"{m}m{s:02d}s"
    return f"{s}s"


def monitor_session_summary(samples, interval_sec=None) -> dict:
    """汇总当前监控会话：时段、时长、电量变化与能量变化（功率对时间积分估算）。"""
    rows = [row for row in (samples or ()) if row]
    try:
        interval = float(interval_sec) if interval_sec is not None else None
    except (TypeError, ValueError):
        interval = None
    if interval is not None and (not math.isfinite(interval) or interval <= 0):
        interval = None
    result = {
        "range_text": "—", "duration_text": "—", "delta_level_text": "—",
        "delta_level": None, "start_level": None, "end_level": None,
        "energy_text": "—", "energy_wh": None,
        "start": None, "end": None, "duration_sec": None,
    }
    if not rows:
        return result
    dts: list[datetime | None] = []
    prev: datetime | None = None
    for row in rows:
        dt = _monitor_row_datetime(row, prev)
        dts.append(dt)
        if dt is not None:
            prev = dt
    valid_dts = [dt for dt in dts if dt is not None]
    start = valid_dts[0] if valid_dts else None
    end = valid_dts[-1] if valid_dts else None
    if start is not None and end is not None:
        if start.date() == end.date():
            result["range_text"] = f"{start:%Y-%m-%d %H:%M} ~ {end:%H:%M}"
        else:
            result["range_text"] = f"{start:%Y-%m-%d %H:%M} ~ {end:%Y-%m-%d %H:%M}"
        secs = max(0.0, (end - start).total_seconds())
        result["duration_sec"] = secs
        result["duration_text"] = _format_duration(secs)
    elif interval is not None and len(rows) > 1:
        secs = interval * (len(rows) - 1)
        result["duration_sec"] = secs
        result["duration_text"] = _format_duration(secs)
    result["start"], result["end"] = start, end

    levels = []
    for row in rows:
        if len(row) > 4:
            lv = _finite_float(row[4])
            if lv is not None and 0 <= lv <= 100:
                levels.append(lv)
    delta = (levels[-1] - levels[0]) if len(levels) >= 2 else None
    if delta is not None:
        result["delta_level"] = delta
        result["start_level"] = levels[0]
        result["end_level"] = levels[-1]
        # 明确展示“从百分之几到百分之几”，同时保留变化量（如 +9%）
        result["delta_level_text"] = f"电量 {levels[0]:.0f}% → {levels[-1]:.0f}%（{delta:+.0f}%）"

    energy_wh = 0.0
    segments = 0
    for idx in range(1, len(rows)):
        pa = _finite_float(rows[idx - 1][1]) if len(rows[idx - 1]) > 1 else None
        pb = _finite_float(rows[idx][1]) if len(rows[idx]) > 1 else None
        if pa is None or pb is None or not (0 <= pa <= 2000 and 0 <= pb <= 2000):
            continue
        dta, dtb = dts[idx - 1], dts[idx]
        if dta is not None and dtb is not None:
            dt = (dtb - dta).total_seconds()
        elif interval is not None:
            dt = interval
        else:
            continue
        if dt < 0:
            continue
        energy_wh += (pa + pb) * 0.5 * dt / 3600.0
        segments += 1
    if segments:
        sign = -1.0 if (delta is not None and delta < 0) else 1.0
        signed = sign * energy_wh
        result["energy_wh"] = signed
        result["energy_text"] = f"{signed:+.1f}Wh"
    return result


def _decimate_preserve_peaks(pts: list[tuple[int, float]], max_n: int = 240) -> list[tuple[int, float]]:
    """点数极多时做保峰降采样，保留首尾及每桶极小/极大值。"""
    n = len(pts)
    if n <= max_n or max_n < 8:
        return pts
    keep: set[int] = {0, n - 1}
    vals = [v for _, v in pts]
    keep.add(vals.index(max(vals)))
    keep.add(vals.index(min(vals)))
    buckets = max(2, (max_n - 4) // 2)
    step = (n - 2) / float(buckets)
    for b in range(buckets):
        i0 = 1 + int(b * step)
        i1 = min(n - 1, 1 + int((b + 1) * step))
        if i0 >= i1:
            continue
        lo_i = hi_i = i0
        lo_v = hi_v = pts[i0][1]
        for k in range(i0 + 1, i1):
            v = pts[k][1]
            if v < lo_v:
                lo_v, lo_i = v, k
            if v > hi_v:
                hi_v, hi_i = v, k
        keep.add(lo_i)
        keep.add(hi_i)
    return [pts[i] for i in sorted(keep)]


def _draw_callout_pill(
    p: QPainter,
    anchor: QPointF,
    text: str,
    color: QColor,
    plot: QRectF,
    *,
    above: bool = True,
) -> None:
    fb = theme.make_font(10.0, QFont.Bold, numeric=True)
    fm = QFontMetrics(fb)
    pw = fm.horizontalAdvance(text) + 14.0
    ph = 19.0
    gap = 9.0
    px = max(plot.left() + 2.0, min(anchor.x() - pw * 0.5, plot.right() - pw - 2.0))
    if above:
        py = anchor.y() - gap - ph
        if py < plot.top() - 2.0:
            py = anchor.y() + gap
    else:
        py = anchor.y() + gap
        if py + ph > plot.bottom() + 2.0:
            py = anchor.y() - gap - ph

    stem_y = (py + ph) if (py + ph <= anchor.y()) else py
    p.save()
    p.setPen(QPen(QColor(color.red(), color.green(), color.blue(), 135), 1.1, Qt.SolidLine, Qt.RoundCap))
    p.drawLine(anchor, QPointF(anchor.x(), stem_y))

    br = QRectF(px, py, pw, ph)
    p.setBrush(QColor(255, 255, 255, 232))
    p.setPen(QPen(QColor(color.red(), color.green(), color.blue(), 115), 0.95))
    p.drawRoundedRect(br, ph * 0.5, ph * 0.5)
    p.setFont(fb)
    p.setPen(color)
    p.drawText(br.adjusted(0, -0.3, 0, 0), Qt.AlignCenter, text)

    # 发光标注圆点
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color.red(), color.green(), color.blue(), 58))
    p.drawEllipse(anchor, 6.8, 6.8)
    p.setBrush(QColor("#FFFFFF"))
    p.setPen(QPen(color, 2.2))
    p.drawEllipse(anchor, 3.6, 3.6)
    p.restore()


def _paint_hd_curve_card(
    p: QPainter,
    card_r: QRectF,
    *,
    title: str,
    subtitle: str,
    icon_name: str,
    color_hex: str,
    suffix: str,
    decimals: int,
    raw_pts: list[tuple[str, float]],
    timeline: list[tuple[str, float | None]],
    show_zero_line: bool = False,
    y_ticks: list[float] | None = None,
    mark_extremes: bool = False,
    show_stats: bool = True,
) -> None:
    theme.draw_liquid_glass(p, card_r, radius=24.0, strength=1.14, shadow=True, shadow_alpha=0.88, elevated=True)
    accent = QColor(color_hex)

    x0, y0, w, h = card_r.left(), card_r.top(), card_r.width(), card_r.height()
    # ── 顶部标题行 ──
    ic_r = QRectF(x0 + 22.0, y0 + 16.0, 26.0, 26.0)
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(accent.red(), accent.green(), accent.blue(), 26))
    p.drawRoundedRect(ic_r, 8.0, 8.0)
    theme.draw_icon(p, icon_name, ic_r.adjusted(4.5, 4.5, -4.5, -4.5), color_hex, pen_w=1.85)

    f_title = theme.make_font(14.5, QFont.Bold)
    p.setFont(f_title)
    p.setPen(QColor(theme.INK))
    p.drawText(QRectF(x0 + 57.0, y0 + 14.0, 260.0, 22.0), Qt.AlignLeft | Qt.AlignVCenter, title)
    tw_t = QFontMetrics(f_title).horizontalAdvance(title)
    p.setFont(theme.make_font(10.5, QFont.Normal))
    p.setPen(QColor(theme.MUT))
    p.drawText(QRectF(x0 + 67.0 + tw_t, y0 + 15.5, 340.0, 20.0), Qt.AlignLeft | Qt.AlignVCenter, subtitle)

    raw_vals = [v for _, v in raw_pts]
    v_last = raw_vals[-1]
    v_max = max(raw_vals)
    v_min = min(raw_vals)
    v_avg = sum(raw_vals) / len(raw_vals)
    fmt = f".{decimals}f"

    def display(value):
        return charge.format_power_w(value) if suffix == " W" else f"{value:{fmt}}{suffix}"

    # 右上角：仅均值胶囊（不显示“最新”；电量曲线不显示）
    if show_stats:
        avg_txt = f"均值 {display(v_avg)}"
        f_ap = theme.make_font(10.5, QFont.DemiBold, numeric=True)
        aw = QFontMetrics(f_ap).horizontalAdvance(avg_txt) + 18.0
        ar = QRectF(card_r.right() - 22.0 - aw, y0 + 16.5, aw, 24.0)
        p.setBrush(QColor(255, 255, 255, 175))
        p.setPen(QPen(QColor(110, 126, 168, 60), 0.85))
        p.drawRoundedRect(ar, 12.0, 12.0)
        p.setFont(f_ap)
        p.setPen(QColor(theme.INK2))
        p.drawText(ar, Qt.AlignCenter, avg_txt)

    # ── 绘图区域 ──
    plot = QRectF(x0 + 72.0, y0 + 58.0, w - 98.0, h - 98.0)
    # 柔和内衬底板
    p.setPen(QPen(QColor(255, 255, 255, 175), 0.9))
    p.setBrush(QColor(255, 255, 255, 86))
    p.drawRoundedRect(plot.adjusted(-2.0, -4.0, 2.0, 2.0), 12.0, 12.0)

    n = len(timeline)

    if y_ticks and len(y_ticks) >= 2:
        ticks = [float(v) for v in y_ticks]
        lo, hi = ticks[0], ticks[-1]
        if raw_vals and max(raw_vals) > hi:
            hi = max(raw_vals)
    else:
        lo, hi = v_min, v_max
        if show_zero_line and lo >= 0.0 and lo < hi * 0.22:
            lo = 0.0
        span_raw = hi - lo
        if span_raw < 1e-6:
            pad_v = max(1.0 if "C" in suffix else 0.5, abs(hi) * 0.12)
            lo -= pad_v
            hi += pad_v
        else:
            lo -= span_raw * 0.24
            hi += span_raw * 0.28
            if show_zero_line and v_min >= 0.0 and lo < 0.0:
                lo = 0.0

        ticks = charts._nice_ticks(lo, hi, 5)
        lo = min(lo, ticks[0])
        hi = max(hi, ticks[-1])
    span = (hi - lo) if hi > lo else 1.0

    def x_at(i: int) -> float:
        if n <= 1:
            return plot.left() + plot.width() * 0.5
        return plot.left() + plot.width() * i / float(n - 1)

    def y_at(v: float) -> float:
        return plot.bottom() - (float(v) - lo) / span * plot.height()

    # 水平网格线 & Y 轴刻度
    f_ax = theme.make_font(10.0, QFont.Medium, numeric=True)
    p.setFont(f_ax)
    hgrid_pen = QPen(QColor(84, 102, 148, 34), 0.9, Qt.DashLine)
    hgrid_pen.setDashPattern([3.5, 4.5])
    for ti, tv in enumerate(ticks):
        gy = y_at(tv)
        if gy < plot.top() - 1.0 or gy > plot.bottom() + 1.0:
            continue
        p.setPen(QPen(QColor(84, 102, 148, 56), 1.0) if ti == 0 else hgrid_pen)
        p.drawLine(QPointF(plot.left(), gy), QPointF(plot.right(), gy))
        tstr = f"{tv:g}{suffix}"
        p.setPen(QColor(theme.MUT))
        p.drawText(QRectF(x0 + 8.0, gy - 9.0, 56.0, 18.0), Qt.AlignRight | Qt.AlignVCenter, tstr)

    # 0 W 零基准线（充放电跨越 0 时强调）
    if show_zero_line and lo < 0.0 < hi:
        zy = y_at(0.0)
        p.setPen(QPen(QColor(72, 88, 130, 90), 1.15, Qt.SolidLine))
        p.drawLine(QPointF(plot.left(), zy), QPointF(plot.right(), zy))

    # X 轴时间刻度 & 纵向轻网格
    k_ticks = 1 if n <= 1 else min(n, max(2, min(8, int(plot.width() / 118.0) + 1)))
    x_idxs = [0] if k_ticks == 1 else sorted({round(i * (n - 1) / float(k_ticks - 1)) for i in range(k_ticks)})
    vgrid_pen = QPen(QColor(84, 102, 148, 22), 0.8, Qt.DashLine)
    vgrid_pen.setDashPattern([2.5, 5.0])
    for xi in x_idxs:
        gx = x_at(xi)
        if 0 < xi < n - 1:
            p.setPen(vgrid_pen)
            p.drawLine(QPointF(gx, plot.top()), QPointF(gx, plot.bottom()))
        lbl = timeline[xi][0]
        if lbl:
            lx = max(x0 + 18.0, min(gx - 38.0, card_r.right() - 88.0))
            p.setPen(QColor(theme.MUT))
            p.drawText(QRectF(lx, plot.bottom() + 9.0, 76.0, 18.0), Qt.AlignHCenter | Qt.AlignTop, lbl)

    # 均值虚线参考（电量曲线不显示）
    if n >= 2 and show_stats:
        ay = y_at(v_avg)
        avg_pen = QPen(QColor(accent.red(), accent.green(), accent.blue(), 102), 1.0, Qt.DashLine)
        avg_pen.setDashPattern([5.0, 4.0])
        p.setPen(avg_pen)
        p.drawLine(QPointF(plot.left(), ay), QPointF(plot.right(), ay))
        p.setFont(theme.make_font(8.8, QFont.DemiBold, numeric=True))
        tag_a = f"AVG {v_avg:{fmt}}"
        tag_w = QFontMetrics(p.font()).horizontalAdvance(tag_a) + 10.0
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 200))
        p.drawRoundedRect(QRectF(plot.right() - tag_w - 4.0, ay - 15.0, tag_w, 13.5), 4.0, 4.0)
        p.setPen(QColor(accent.red(), accent.green(), accent.blue(), 195))
        p.drawText(QRectF(plot.right() - tag_w - 4.0, ay - 15.5, tag_w, 14.0), Qt.AlignCenter, tag_a)

    # ── 曲线与面积渐变 ──
    # Preserve the sample index when decimating. Missing readings split the path.
    groups = []
    for i, (_, value) in enumerate(timeline):
        if value is None:
            continue
        if not groups or i != groups[-1][-1][0] + 1:
            groups.append([])
        groups[-1].append((i, value))
    all_points = []
    for group in groups:
        pts = _decimate_preserve_peaks(group, max_n=240)
        qpts = [QPointF(x_at(i), y_at(v)) for i, v in pts]
        all_points.extend(zip(pts, qpts))
        if len(pts) == 1:
            p.setBrush(QColor("#FFFFFF"))
            p.setPen(QPen(accent, 1.75))
            p.drawEllipse(qpts[0], 3.0, 3.0)
            continue
        curve = charts._monotone_spline_path(qpts)
        area = QPainterPath(curve)
        base_y = y_at(0.0) if (show_zero_line and lo < 0.0 < hi) else plot.bottom()
        area.lineTo(qpts[-1].x(), base_y)
        area.lineTo(qpts[0].x(), base_y)
        area.closeSubpath()

        agrad = QLinearGradient(0.0, plot.top(), 0.0, plot.bottom())
        agrad.setColorAt(0.0, QColor(accent.red(), accent.green(), accent.blue(), 82))
        agrad.setColorAt(0.58, QColor(accent.red(), accent.green(), accent.blue(), 26))
        agrad.setColorAt(1.0, QColor(accent.red(), accent.green(), accent.blue(), 2))
        p.save()
        p.setClipRect(plot.adjusted(-1.0, -3.0, 1.0, 1.0))
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(agrad))
        p.drawPath(area)
        p.setBrush(Qt.NoBrush)

        # 柔和底层发光 + 锐利主曲线
        p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 48), 7.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(curve)
        p.setPen(QPen(accent, 2.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(curve)
        p.restore()

        if n <= 30:
            p.setBrush(QColor("#FFFFFF"))
            p.setPen(QPen(accent, 1.75))
            for qp in qpts:
                p.drawEllipse(qp, 3.0, 3.0)

    pts, qpts = zip(*all_points)
    if mark_extremes:
        # 功率最高/最低点：醒目圆点 + 上方标注瓦数（不写“最高/最低”等文字）。
        vals_d = [v for _, v in pts]
        if abs(v_max - v_min) < 1e-6:
            picks = [(len(qpts) // 2, accent, v_max)]
        else:
            hi_i = vals_d.index(max(vals_d))
            lo_i = vals_d.index(min(vals_d))
            picks = [(hi_i, accent, v_max), (lo_i, QColor(theme.WARN), v_min)]
        for mark_i, mark_c, mark_v in picks:
            mark_pt = qpts[mark_i]
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(mark_c.red(), mark_c.green(), mark_c.blue(), 55))
            p.drawEllipse(mark_pt, 11.0, 11.0)
            p.setPen(QPen(QColor("#FFFFFF"), 2.0))
            p.setBrush(mark_c)
            p.drawEllipse(mark_pt, 5.6, 5.6)
            _draw_callout_pill(p, mark_pt, charge.format_power_w(mark_v), mark_c, plot, above=True)
    elif len(qpts) == 1:
        # 仅 1 个采样点时优雅居中展示
        pt0 = qpts[0]
        p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 85), 1.2, Qt.DashLine))
        p.drawLine(QPointF(plot.left(), pt0.y()), QPointF(plot.right(), pt0.y()))

    p.restore()


def export_monitor_png(
    dest: str | Path,
    samples,
    *,
    model_label: str = "",
    model_code: str = "",
    serial: str = "",
    interval_sec: int | float | None = None,
    icon_path: str | Path | None = None,
    scale: float = 2.5,
    edition: str = "Ultra",
    exe_name: str = "BatteryScope_Ultra.exe",
    power_estimated: bool = False,
) -> Path:
    """导出实时监控高清 2.5x Retina 液态玻璃 PNG 图表。

    固定输出「功率曲线 + 电量-时间曲线」两张图：功率纵轴 0、10、20… 不设固定上限；
    电量纵轴每 20% 一格；不再绘制电池温度曲线。顶部包含会话摘要条
    （时段、时长、电量起止与变化、能量变化），与程序实时监控页保持一致。
    - 设备不支持读取功率曲线时：自动仅输出「电量-时间曲线」并给出提示。
    - power_estimated=True 时，功率来自剩余电量计数（Charge counter）约 30 秒变化估算，
      图表标题与副标题会明确标注为估算值。
    """
    dest = Path(dest)
    samples = [r for r in samples if r]

    def series(column, low, high):
        points = []
        for r in samples:
            t = str(r[0]) if len(r) > 0 and r[0] is not None else ""
            val = _finite_float(r[column]) if len(r) > column else None
            points.append((t, val if val is not None and low <= val <= high else None))
        return points

    power_line = series(1, 0, 2000)
    soc_line = series(4, 0, 100)
    power_pts = [(t, v) for t, v in power_line if v is not None]
    soc_pts = [(t, v) for t, v in soc_line if v is not None]
    all_times = [t for t, _ in power_line]
    levels = [v for _, v in soc_pts]
    has_power = len(power_pts) > 0
    has_soc = len(soc_pts) > 0
    if not has_power and not has_soc:
        raise ValueError("暂无可导出的有效监控采样数据")
    summary = monitor_session_summary(samples, interval_sec)

    ico = _find_icon_path(icon_path)
    brand_title = f"BatteryScope {edition} V4.3.4".strip()
    is_ultra = edition.strip().lower() == "ultra"
    ed_color = "#0C8C68" if is_ultra else theme.ACCENT

    W = 1120.0
    PAD_OUT = 36.0
    FRAME_PAD = 28.0
    CW = W - (PAD_OUT + FRAME_PAD) * 2.0
    GAP = 16.0

    dual = has_power and has_soc
    show_no_power_note = has_soc and not has_power

    h_head = 78.0
    h_notice = 44.0 if show_no_power_note else 0.0
    h_summary = 58.0
    h_chart_each = 296.0 if dual else 344.0
    n_charts = (1 if has_power else 0) + (1 if has_soc else 0)
    h_foot = 34.0

    blocks = [h_head]
    if show_no_power_note:
        blocks.append(h_notice)
    blocks.append(h_summary)
    for _ in range(n_charts):
        blocks.append(h_chart_each)
    frame_h = FRAME_PAD * 2.0 + sum(blocks) + GAP * (len(blocks) - 1) + 12.0 + h_foot
    H = PAD_OUT * 2.0 + frame_h

    img = _png_canvas(W, H, scale)

    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.TextAntialiasing, True)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    p.scale(scale, scale)

    # 1. 极光液态玻璃底景 + 主画框
    theme.draw_aurora_backdrop(p, QRectF(0, 0, W, H), phase=0.42, intensity=1.02, for_print=False)
    frame_r = QRectF(PAD_OUT, PAD_OUT, W - PAD_OUT * 2.0, frame_h)
    theme.draw_liquid_glass(p, frame_r, radius=32.0, strength=0.72, shadow=True, shadow_alpha=1.14, elevated=True)

    x0 = PAD_OUT + FRAME_PAD
    y = PAD_OUT + FRAME_PAD

    # ── 顶部标题栏（纯英文软件名 + EXE 文件名 + 设备与采样元信息） ──
    _draw_app_emblem(p, QRectF(x0, y + 10.0, 56.0, 56.0), ico)
    tx = x0 + 72.0
    p.setFont(theme.make_font(10.5, QFont.Bold, numeric=True, letter_spacing=1.2))
    p.setPen(QColor(ed_color))
    p.drawText(
        QRectF(tx, y + 5.0, 520.0, 16.0),
        Qt.AlignLeft | Qt.AlignVCenter,
        f"{brand_title.upper()}  ·  LIVE MONITOR CURVE",
    )

    disp = (model_label or "").strip() or (model_code or "").strip() or "Android Device"
    f_disp = theme.make_font(22.0, QFont.Bold)
    p.setFont(f_disp)
    p.setPen(QColor(theme.INK))
    disp_title = _ellipsize(f_disp, disp, 450)
    p.drawText(QRectF(tx, y + 22.0, 460.0, 30.0), Qt.AlignLeft | Qt.AlignVCenter, disp_title)
    dw = QFontMetrics(f_disp).horizontalAdvance(disp_title)

    if dual:
        mode_txt = "估算功率 & 电量" if power_estimated else "功率 & 电量曲线"
    elif has_power:
        mode_txt = "估算功率曲线" if power_estimated else "充放电功率曲线"
    else:
        mode_txt = "电量时间曲线"
    mode_c = QColor(theme.ACCENT if has_power else theme.GOOD)
    f_mp = theme.make_font(10.0, QFont.Bold)
    mw = QFontMetrics(f_mp).horizontalAdvance(mode_txt) + 18.0
    mr = QRectF(tx + dw + 12.0, y + 26.5, mw, 22.0)
    p.setPen(QPen(QColor(mode_c.red(), mode_c.green(), mode_c.blue(), 86), 0.9))
    p.setBrush(QColor(mode_c.red(), mode_c.green(), mode_c.blue(), 22))
    p.drawRoundedRect(mr, 11.0, 11.0)
    p.setFont(f_mp)
    p.setPen(mode_c)
    p.drawText(mr, Qt.AlignCenter, mode_txt)

    meta_parts: list[str] = []
    if model_code and model_code != disp:
        meta_parts.append("型号 " + _ellipsize(theme.make_font(11, numeric=True), model_code, 140))
    if serial == "DEMO":
        meta_parts.append("演示数据")
    meta_parts.append(f"采样 {len(samples)} 点")
    interval_sec = _finite_float(interval_sec)
    if interval_sec and interval_sec > 0:
        meta_parts.append(f"周期 {interval_sec:g}s")
    p.setFont(theme.make_font(10.8, QFont.Normal, numeric=True))
    p.setPen(QColor(theme.MUT))
    p.drawText(QRectF(tx, y + 54.0, CW - 290.0, 18.0), Qt.AlignLeft | Qt.AlignVCenter, _ellipsize(p.font(), "  ·  ".join(meta_parts), CW - 295))

    # 右侧 EXE 名称徽章
    f_exe = theme.make_font(10.5, QFont.DemiBold, mono=True)
    exe_name = _ellipsize(f_exe, exe_name, 210)
    ew = QFontMetrics(f_exe).horizontalAdvance(exe_name) + 22.0
    er = QRectF(x0 + CW - ew, y + 14.0, ew, 27.0)
    p.setBrush(QColor(22, 27, 42, 224))
    p.setPen(QPen(QColor(255, 255, 255, 110), 0.9))
    p.drawRoundedRect(er, 13.5, 13.5)
    p.setFont(f_exe)
    p.setPen(QColor("#F4F7FC"))
    p.drawText(er, Qt.AlignCenter, exe_name)

    p.setFont(theme.make_font(9.5, QFont.Medium, numeric=True))
    p.setPen(QColor(theme.MUT_SOFT))
    p.drawText(
        QRectF(x0 + CW - 220.0, y + 46.0, 220.0, 16.0),
        Qt.AlignRight | Qt.AlignVCenter,
        f"{datetime.now():%Y-%m-%d %H:%M}  ·  {scale:g}× HD PNG",
    )

    # 顶部分隔光带
    sep_g = QLinearGradient(x0, 0.0, x0 + CW, 0.0)
    sep_g.setColorAt(0.0, QColor(82, 100, 245, 0))
    sep_g.setColorAt(0.22, QColor(18, 178, 120, 135) if is_ultra else QColor(90, 108, 246, 135))
    sep_g.setColorAt(0.78, QColor(90, 108, 246, 115))
    sep_g.setColorAt(1.0, QColor(90, 108, 246, 0))
    p.setPen(Qt.NoPen)
    p.setBrush(sep_g)
    p.drawRoundedRect(QRectF(x0, y + h_head - 2.0, CW, 1.8), 0.9, 0.9)
    y += h_head + GAP

    # ── 无功率读数提示条（仅电量单图模式显示） ──
    if show_no_power_note:
        nr = QRectF(x0, y, CW, h_notice)
        theme.draw_liquid_glass(p, nr, radius=14.0, strength=1.10, tint="#FFF1D2", tint_alpha=125, shadow=True, shadow_alpha=0.55)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.WARN))
        p.drawRoundedRect(QRectF(nr.left() + 8.0, nr.top() + 9.0, 4.0, nr.height() - 18.0), 2.0, 2.0)
        p.setFont(theme.make_font(11.5, QFont.DemiBold))
        p.setPen(QColor(theme.WARN_DEEP))
        p.drawText(
            QRectF(nr.left() + 24.0, nr.top(), CW - 40.0, nr.height()),
            Qt.AlignLeft | Qt.AlignVCenter,
            "当前设备未上报电流/功率数据（不支持读取功率曲线），本次仅导出高清电池电量时间曲线图。",
        )
        y += h_notice + GAP

    # ── 会话摘要条（时段 / 时长 / 电量变化 / 能量变化） ──
    sr = QRectF(x0, y, CW, h_summary)
    theme.draw_liquid_glass(p, sr, radius=18.0, strength=1.12, shadow=True, shadow_alpha=0.70)
    f_sum = theme.make_font(13.5, QFont.Bold, numeric=True)
    p.setFont(f_sum)

    def sum_color(value):
        if value is None:
            return QColor(theme.MUT)
        if value > 0:
            return QColor(theme.GOOD)
        if value < 0:
            return QColor(theme.BAD)
        return QColor(theme.INK2)

    fm_sum = QFontMetrics(f_sum)
    sum_fields = (
        (summary["range_text"], QColor(theme.INK)),
        (summary["duration_text"], QColor(theme.INK)),
        (summary["delta_level_text"], sum_color(summary.get("delta_level"))),
        (summary["energy_text"], sum_color(summary.get("energy_wh"))),
    )
    sx = sr.left() + 24.0
    for s_txt, s_col in sum_fields:
        s_w = fm_sum.horizontalAdvance(s_txt)
        p.setPen(s_col)
        p.drawText(QRectF(sx, sr.top(), s_w + 4.0, sr.height()), Qt.AlignLeft | Qt.AlignVCenter, s_txt)
        sx += s_w + 34.0
    y += h_summary + GAP

    # ── 曲线图卡片：功率曲线 + 电量时间曲线（不再绘制温度曲线） ──
    if has_power:
        _paint_hd_curve_card(
            p,
            QRectF(x0, y, CW, h_chart_each),
            title="估算平均功率曲线" if power_estimated else "充放电功率曲线",
            subtitle=(f"单位 W（电荷计变化估算，约 30 秒）· 有效采样 {len(power_pts)} 点"
                      if power_estimated else
                      f"单位 W（|电流| × 电压）· 纵轴每格 10 W · 有效采样 {len(power_pts)} 点"),
            icon_name="bolt",
            color_hex=theme.ACCENT,
            suffix=" W",
            decimals=2,
            raw_pts=power_pts,
            timeline=power_line,
            show_zero_line=True,
            y_ticks=charts.power_ticks([v for _, v in power_pts]),
            mark_extremes=True,
        )
        y += h_chart_each + GAP

    if has_soc:
        _paint_hd_curve_card(
            p,
            QRectF(x0, y, CW, h_chart_each),
            title="电量时间曲线",
            subtitle=f"单位 % · 纵轴每格 20% · 有效采样 {len(soc_pts)} 点",
            icon_name="battery",
            color_hex=theme.GOOD,
            suffix="%",
            decimals=0,
            raw_pts=soc_pts,
            timeline=soc_line,
            show_zero_line=False,
            y_ticks=list(charts.SOC_TICKS),
            show_stats=False,
        )
        y += h_chart_each + GAP

    # ── 底部水印栏（纯英文软件名 + EXE 名） ──
    fy = frame_r.bottom() - FRAME_PAD - h_foot + 8.0
    p.setPen(QPen(QColor(88, 106, 154, 38), 0.9))
    p.drawLine(QPointF(x0, fy), QPointF(x0 + CW, fy))
    p.setFont(theme.make_font(10.0, QFont.Normal, numeric=True))
    p.setPen(QColor(theme.MUT_SOFT))
    p.drawText(
        QRectF(x0, fy + 8.0, CW - 200.0, 18.0),
        Qt.AlignLeft | Qt.AlignVCenter,
        f"{'演示数据' if serial == 'DEMO' else '设备采样'}  ·  {datetime.now():%Y-%m-%d %H:%M}  ·  按采样顺序绘制，缺失值不参与统计",
    )
    p.setFont(theme.make_font(10.5, QFont.Bold, numeric=True, letter_spacing=0.6))
    p.setPen(QColor(ed_color))
    p.drawText(QRectF(x0 + CW - 200.0, fy + 8.0, 200.0, 18.0), Qt.AlignRight | Qt.AlignVCenter, brand_title)

    p.end()

    return _save_png(img, dest)
