# SPDX-License-Identifier: GPL-3.0-only
"""自绘图表组件：Apple iOS 26 液态玻璃环形表盘、评级尺、平滑折线图。

同时暴露 paint_donut_gauge / paint_rating_bar 矢量绘制函数，供界面控件与
高分 PNG / 矢量 PDF 导出复用，保证屏幕与导出产物视觉完全一致且无限清晰。
"""

from __future__ import annotations

import math

from PySide6.QtCore import (
    Property,
    QEasingCurve,
    QPointF,
    QPropertyAnimation,
    QRectF,
    Qt,
    QVariantAnimation,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import QWidget

from . import theme
from charge import format_power_w


class ChargeRange(QWidget):
    """Highlight just the observed part of the battery's 0–100% scale."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(32)
        self.levels = None

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w = self.width() - 18
        p.setPen(Qt.NoPen)
        for i in range(50):
            p.setBrush(QColor(110, 137, 182, 44))
            p.drawRoundedRect(QRectF(9 + i*w/50, 10, w/50 - 2, 12), 2, 2)
        if self.levels:
            x1, x2 = (9 + w*v/100 for v in self.levels)
            grad = QLinearGradient(x1, 0, x2 + 1, 0)
            grad.setColorAt(0, QColor("#5784EF"))
            grad.setColorAt(1, QColor("#06B28C"))
            p.setBrush(grad)
            p.drawRoundedRect(QRectF(x1, 10, x2-x1, 12), 5, 5)
            for x, color in ((x1, "#5784EF"), (x2, "#059578")):
                p.setPen(QPen(QColor(color), 3))
                p.setBrush(Qt.white)
                p.drawEllipse(QPointF(x, 16), 6, 6)
        p.end()


class ChargeCurve(QWidget):
    """Plot cumulative mAh at actual monotonic timestamps, including uneven intervals."""

    def __init__(self):
        super().__init__()
        self.points = []
        self.comparison = []
        self.setMinimumHeight(145)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setFont(theme.make_font(12, QFont.Medium, numeric=True))
        box = QRectF(62, 13, self.width()-96, self.height()-44)
        if len(self.points) < 2:
            p.setPen(QColor(theme.MUT))
            p.setFont(theme.make_font(14))
            p.drawText(box, Qt.AlignCenter, "开始测容后，这里会显示电池净充入量的变化")
            p.end()
            return
        elapsed = self.points[-1][0]
        values = [v for _, v in self.points + self.comparison]
        low, high = min(0, min(values)), max(1, max(values))
        ticks = _nice_ticks(low, high, 4)
        if ticks[-1] < high:
            ticks.append(2*ticks[-1] - ticks[-2])
        def y_at(v):
            return box.bottom() - (v-ticks[0])/(ticks[-1]-ticks[0])*box.height()
        for v in ticks:
            y = y_at(v)
            p.setPen(QPen(QColor(97, 122, 159, 51), 1, Qt.DashLine))
            p.drawLine(QPointF(box.left(), y), QPointF(box.right(), y))
            p.setPen(QColor(theme.MUT))
            p.drawText(QRectF(0, y-10, 52, 20), Qt.AlignRight | Qt.AlignVCenter, f"{v:g}")
        for i in range(5):
            x = box.left() + box.width()*i/4
            minutes, sec = divmod(round(elapsed*i/4), 60)
            label = f"{minutes:02d}:{sec:02d}"
            p.drawText(QRectF(x-34, box.bottom()+7, 68, 22), Qt.AlignCenter, label)
        path = QPainterPath()
        for i, (t, v) in enumerate(self.points):
            x, y = box.left() + box.width()*t/elapsed, y_at(v)
            if i:
                path.lineTo(x, y)
            else:
                path.moveTo(x, y)
        fill = QPainterPath(path)
        fill.lineTo(box.right(), box.bottom())
        fill.lineTo(box.left(), box.bottom())
        shade = QLinearGradient(0, box.top(), 0, box.bottom())
        shade.setColorAt(0, QColor(25, 202, 166, 88))
        shade.setColorAt(1, QColor(74, 146, 226, 9))
        p.fillPath(fill, shade)
        stroke = QLinearGradient(box.topLeft(), box.topRight())
        stroke.setColorAt(0, QColor("#5784EF"))
        stroke.setColorAt(1, QColor("#029574"))
        p.setPen(QPen(QBrush(stroke), 3, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(path)
        if self.comparison:
            other = QPainterPath()
            for i, (t, v) in enumerate(self.comparison):
                pt = QPointF(box.left() + box.width()*t/elapsed, y_at(v))
                if i:
                    other.lineTo(pt)
                else:
                    other.moveTo(pt)
            p.setPen(QPen(QColor("#8C65D7"), 1.8, Qt.DashLine, Qt.RoundCap))
            p.drawPath(other)
            p.setPen(QPen(QColor("#029574"), 3))
        p.setBrush(Qt.white)
        p.drawEllipse(path.currentPosition(), 5, 5)
        p.end()


def _nice_ticks(lo: float, hi: float, target: int = 5) -> list[float]:
    if hi <= lo:
        return [lo]
    raw = (hi - lo) / max(1, target)
    magnitude = 10 ** math.floor(math.log10(raw)) if raw > 0 else 1
    step = raw
    for mult in (1, 2, 2.5, 5, 10):
        step = mult * magnitude
        if (hi - lo) / step <= target + 1:
            break
    start = math.floor(lo / step) * step
    ticks: list[float] = []
    v = start
    while v <= hi + step * 0.5:
        ticks.append(round(v, 6))
        if v + step <= v or len(ticks) > 30:
            break
        v += step
    return ticks


def power_ticks(values=None, peak: float | None = None) -> list[float]:
    """实时监控功率纵轴：固定 10 W 一格，从 0 起随峰值向上扩展、不设固定上限。"""
    if peak is None:
        finite = []
        for value in values or ():
            try:
                num = float(value)
            except (TypeError, ValueError):
                continue
            if math.isfinite(num) and num >= 0:
                finite.append(num)
        peak = max(finite) if finite else 0.0
    try:
        peak = max(0.0, float(peak))
    except (TypeError, ValueError):
        peak = 0.0
    top = max(10.0, (math.floor(peak / 10.0) + 1) * 10.0)
    top = min(top, 2000.0)
    return [float(v) for v in range(0, int(round(top)) + 1, 10)]


SOC_TICKS = [0.0, 20.0, 40.0, 60.0, 80.0, 100.0]


def _monotone_spline_path(points: list[QPointF]) -> QPainterPath:
    """单调三次 Hermite 插值曲线（平滑自然，不产生虚假过冲）。"""
    path = QPainterPath()
    n = len(points)
    if n == 0:
        return path
    path.moveTo(points[0])
    if n == 1:
        return path
    if n == 2:
        path.lineTo(points[1])
        return path

    xs = [pt.x() for pt in points]
    ys = [pt.y() for pt in points]
    dx = [xs[i + 1] - xs[i] for i in range(n - 1)]
    dy = [ys[i + 1] - ys[i] for i in range(n - 1)]
    m = [dy[i] / dx[i] if abs(dx[i]) > 1e-6 else 0.0 for i in range(n - 1)]

    t = [0.0] * n
    t[0] = m[0]
    t[-1] = m[-1]
    for i in range(1, n - 1):
        if m[i - 1] * m[i] <= 0.0:
            t[i] = 0.0
        else:
            t[i] = 0.5 * (m[i - 1] + m[i])

    # Fritsch-Carlson 单调性约束
    for i in range(n - 1):
        if abs(m[i]) < 1e-9:
            t[i] = 0.0
            t[i + 1] = 0.0
        else:
            a = t[i] / m[i]
            b = t[i + 1] / m[i]
            h = math.hypot(a, b)
            if h > 3.0:
                s = 3.0 / h
                t[i] = s * a * m[i]
                t[i + 1] = s * b * m[i]

    for i in range(n - 1):
        seg = dx[i] / 3.0
        c1 = QPointF(xs[i] + seg, ys[i] + t[i] * seg)
        c2 = QPointF(xs[i + 1] - seg, ys[i + 1] - t[i + 1] * seg)
        path.cubicTo(c1, c2, points[i + 1])
    return path


# ── 共享评级尺矢量绘制（控件 / PNG / PDF 共用） ──
RATING_SEGMENTS = (
    ("优秀", "≥90%", "#0E9F6E", "#19BD84", 0.10),
    ("良好", "80–89%", "#27C48B", "#4EDEA8", 0.10),
    ("建议更换电池", "<80%", "#F15A6C", "#DC384C", 0.80),
)


def paint_rating_bar(
    p: QPainter,
    area: QRectF,
    pct: float | None,
    rated: bool = True,
    compact: bool = False,
) -> None:
    """绘制高精度 Apple 液态玻璃横向评级尺（100 在最左，0 在最右，真实比例）。"""
    p.save()
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.TextAntialiasing, True)

    ox = area.left()
    oy = area.top()
    w = area.width()
    h = area.height()

    pad_x = 8.0 if compact else 10.0
    left = ox + pad_x
    right = ox + w - pad_x
    track_w = max(40.0, right - left)

    has_val = pct is not None
    clamped = max(0.0, min(100.0, float(pct))) if has_val else 0.0

    bar_h = 14.0 if compact else 18.0
    bubble_h = 19.0 if compact else 22.0
    bar_y = oy + (26.0 if compact else 31.0)

    if has_val and rated:
        if clamped >= 90.0:
            active = 0
        elif clamped >= 80.0:
            active = 1
        else:
            active = 2
    else:
        active = -1

    active_color = RATING_SEGMENTS[active][2] if active >= 0 else theme.MUT

    track = QRectF(left, bar_y, track_w, bar_h)
    r = bar_h * 0.5
    track_path = QPainterPath()
    track_path.addRoundedRect(track, r, r)

    # 轨道外部柔光阴影
    p.setPen(Qt.NoPen)
    sh_path = QPainterPath()
    sh_path.addRoundedRect(track.adjusted(0.0, 2.0, 0.0, 3.2), r + 1.0, r + 1.0)
    p.fillPath(sh_path, QColor(42, 58, 108, 22))

    # 激活段下方柔和彩色漫反射光晕
    if active >= 0:
        ax = left
        for idx, (_, _, c_lo, _, frac) in enumerate(RATING_SEGMENTS):
            sw = track_w * frac
            if idx == active:
                gc = QColor(c_lo)
                gc.setAlpha(46)
                glow_r = QRectF(ax - 2, bar_y + 3.0, sw + 4, bar_h + 4.0)
                gp = QPainterPath()
                gp.addRoundedRect(glow_r, r + 2, r + 2)
                p.fillPath(gp, gc)
                break
            ax += sw

    # 未评级/空态底层磨砂轨道
    p.fillPath(track_path, QColor(255, 255, 255, 105))

    # 三段真实比例彩色液态晶体填充
    p.save()
    p.setClipPath(track_path)
    x_cur = left
    for i, (_, _, c_start, c_end, frac) in enumerate(RATING_SEGMENTS):
        ww = track_w * frac
        ca = QColor(c_start)
        cb = QColor(c_end)
        if not has_val:
            ca.setAlpha(105)
            cb.setAlpha(85)
        elif not rated:
            ca.setAlpha(138)
            cb.setAlpha(111)
        elif i == active:
            ca.setAlpha(205)
            cb.setAlpha(174)
        else:
            ca.setAlpha(155)
            cb.setAlpha(136)
        seg_grad = QLinearGradient(x_cur, bar_y, x_cur + ww, bar_y + bar_h * 0.65)
        seg_grad.setColorAt(0.0, cb)
        seg_grad.setColorAt(1.0, ca)
        p.fillRect(QRectF(x_cur, bar_y, ww + 0.6, bar_h), seg_grad)
        x_cur += ww

    # 90% 与 80% 处的半透明晶体分隔细线
    p.setPen(QPen(QColor(255, 255, 255, 210 if (has_val and rated) else 155), 1.35))
    for boundary in (0.10, 0.20):
        bx_line = left + track_w * boundary
        p.drawLine(QPointF(bx_line, bar_y), QPointF(bx_line, bar_y + bar_h))

    # 圆柱形液态玻璃顶部弧面高光
    gloss = QLinearGradient(0, bar_y, 0, bar_y + bar_h)
    gloss.setColorAt(0.00, QColor(255, 255, 255, 195))
    gloss.setColorAt(0.28, QColor(255, 255, 255, 62))
    gloss.setColorAt(0.54, QColor(255, 255, 255, 8))
    gloss.setColorAt(0.84, QColor(54, 49, 111, 16))
    gloss.setColorAt(1.00, QColor(255, 255, 255, 48))
    p.fillRect(track, gloss)
    p.restore()

    # 轨道外细描边 + 镜面亮边
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QColor(52, 68, 112, 26), 0.7))
    p.drawRoundedRect(track.adjusted(-0.2, -0.2, 0.2, 0.2), r + 0.2, r + 0.2)
    rim = QLinearGradient(track.topLeft(), track.bottomRight())
    rim.setColorAt(0.0, QColor(255, 255, 255, 235))
    rim.setColorAt(0.5, QColor(255, 255, 255, 130))
    rim.setColorAt(1.0, QColor(255, 255, 255, 215))
    p.setPen(QPen(QBrush(rim), 1.15))
    p.drawRoundedRect(track.adjusted(0.55, 0.55, -0.55, -0.55), r - 0.55, r - 0.55)

    # 游标 & 悬浮液态玻璃数值气泡
    if has_val:
        x_pos = left + (100.0 - clamped) / 100.0 * track_w
        cy_bar = bar_y + bar_h * 0.5

        # 悬浮气泡文字
        b_text = f"{float(pct):.1f}%" if rated else f"参考 {float(pct):.1f}%"
        fb = theme.make_font(10 if compact else 11, QFont.Bold, numeric=True)
        p.setFont(fb)
        fm_b = QFontMetrics(fb)
        dot_space = 10.0 if rated else 0.0
        bw = fm_b.horizontalAdvance(b_text) + (15.0 if compact else 18.0) + dot_space
        bx = max(left - 2.0, min(x_pos - bw * 0.5, right - bw + 2.0))
        by = bar_y - bubble_h - (6.0 if compact else 7.5)
        bubble = QRectF(bx, by, bw, bubble_h)
        br = bubble_h * 0.5

        # 气泡投影
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(34, 48, 92, 26))
        p.drawRoundedRect(bubble.adjusted(-0.5, 1.8, 0.5, 2.8), br, br)
        p.setBrush(QColor(34, 48, 92, 14))
        p.drawRoundedRect(bubble.adjusted(-1.5, 3.0, 1.5, 4.5), br + 1.0, br + 1.0)

        # 气泡底部小尖角（带白边，位置贴合游标 x_pos 但限位在气泡圆角内）
        tip_x = max(bx + br * 0.85, min(x_pos, bx + bw - br * 0.85))
        tri = QPainterPath()
        tri.moveTo(tip_x - 4.2, bubble.bottom() - 1.2)
        tri.lineTo(tip_x + 4.2, bubble.bottom() - 1.2)
        tri.lineTo(tip_x, bubble.bottom() + 4.0)
        tri.closeSubpath()
        p.fillPath(tri, QColor(252, 255, 255, 198))

        # 气泡珍珠白玻璃体
        b_grad = QLinearGradient(0, bubble.top(), 0, bubble.bottom())
        b_grad.setColorAt(0.0, QColor(255, 255, 255, 211))
        b_grad.setColorAt(1.0, QColor(243, 247, 255, 150))
        p.setBrush(b_grad)
        p.setPen(QPen(QColor(72, 88, 134, 34), 0.75))
        p.drawRoundedRect(bubble, br, br)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 250), 1.0))
        p.drawRoundedRect(bubble.adjusted(0.6, 0.6, -0.6, -0.6), br - 0.6, br - 0.6)

        # 气泡内彩色状态圆点 + 数值
        if rated:
            dot_c = QColor(active_color)
            p.setPen(Qt.NoPen)
            p.setBrush(dot_c)
            p.drawEllipse(QPointF(bubble.left() + 9.5, bubble.center().y()), 3.1, 3.1)
            txt_rect = QRectF(bubble.left() + 14.5, bubble.top(), bubble.width() - 19.0, bubble.height())
            p.setPen(QColor(theme.INK))
            p.drawText(txt_rect, Qt.AlignCenter, b_text)
        else:
            p.setPen(QColor(theme.MUT))
            p.drawText(bubble, Qt.AlignCenter, b_text)

        # 液态玻璃圆钮游标（Loupe Thumb）
        knob_r = 7.4 if compact else 8.8
        p.setPen(Qt.NoPen)
        # 柔光外影
        p.setBrush(QColor(30, 42, 80, 38))
        p.drawEllipse(QPointF(x_pos, cy_bar + 1.8), knob_r + 1.4, knob_r + 1.4)
        # 彩色折射光圈
        halo = QColor(active_color)
        halo.setAlpha(65 if rated else 36)
        p.setBrush(halo)
        p.drawEllipse(QPointF(x_pos, cy_bar), knob_r + 2.6, knob_r + 2.6)
        # 纯白厚玻璃外环
        kg = QLinearGradient(x_pos, cy_bar - knob_r, x_pos, cy_bar + knob_r)
        kg.setColorAt(0.0, QColor(255, 255, 255, 241))
        kg.setColorAt(1.0, QColor(236, 244, 255, 210))
        p.setBrush(kg)
        p.setPen(QPen(QColor(46, 62, 110, 44), 0.7))
        p.drawEllipse(QPointF(x_pos, cy_bar), knob_r, knob_r)
        # 中心宝石色圆芯 + 顶部亮点
        core_r = 3.6 if compact else 4.2
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(active_color if rated else theme.MUT))
        p.drawEllipse(QPointF(x_pos, cy_bar), core_r, core_r)
        p.setBrush(QColor(255, 255, 255, 170))
        p.drawEllipse(QPointF(x_pos - core_r * 0.30, cy_bar - core_r * 0.30), core_r * 0.36, core_r * 0.36)

    # 轨道正下方精细刻度数字（100% / 90% / 80% / 0%），防重叠自适应
    tick_y = bar_y + bar_h + (3.5 if compact else 4.5)
    ft = theme.make_font(9 if compact else 9.5, QFont.Medium, numeric=True)
    p.setFont(ft)
    fm_t = QFontMetrics(ft)
    p.setPen(QColor(theme.MUT_SOFT))
    last_right = -1e9
    ticks_spec = [
        (0.00, "100%", Qt.AlignLeft),
        (0.10, "90%", Qt.AlignHCenter),
        (0.20, "80%", Qt.AlignHCenter),
        (1.00, "0%", Qt.AlignRight),
    ]
    for frac, label, align in ticks_spec:
        tx = left + track_w * frac
        tw = fm_t.horizontalAdvance(label) + 4
        if align == Qt.AlignLeft:
            rx = tx
        elif align == Qt.AlignRight:
            rx = tx - tw
        else:
            rx = tx - tw * 0.5
        if rx < last_right + 4.0 and frac not in (0.0, 1.0):
            continue
        p.drawText(QRectF(rx, tick_y, tw, 12.0), align | Qt.AlignVCenter, label)
        last_right = rx + tw

    # 下方三档液态玻璃图例胶囊（宽松不拥挤，当前档位高亮强调）
    pill_y = tick_y + (14.0 if compact else 18.0)
    pill_h = 24.0 if compact else 23.0
    if pill_y + pill_h <= oy + h + 2.5:
        f_name = theme.make_font(11.0 if compact else 10.5, QFont.DemiBold)
        f_hint = theme.make_font(10.2 if compact else 10.0, QFont.Medium, numeric=True)
        fm_n = QFontMetrics(f_name)
        fm_h = QFontMetrics(f_hint)

        cx_cursor = left
        gap = 9.0 if compact else 10.0
        name_x = 22.0 if compact else 20.0
        name_gap = 6.0 if compact else 5.0
        tail_pad = 12.0 if compact else 10.0
        dot_x = 13.2 if compact else 12.0
        dot_r = 3.8 if compact else 3.4
        for i, (name, hint, c_lo, c_hi, _) in enumerate(RATING_SEGMENTS):
            is_act = (i == active) and has_val and rated
            nw = fm_n.horizontalAdvance(name)
            hw = fm_h.horizontalAdvance(hint)
            pw = name_x + nw + name_gap + hw + tail_pad
            pr = QRectF(cx_cursor, pill_y, pw, pill_h)
            pr_rad = pill_h * 0.5

            sc = QColor(c_lo)
            if is_act:
                bg = QColor(sc.red(), sc.green(), sc.blue(), 34)
                bd = QColor(sc.red(), sc.green(), sc.blue(), 118)
                p.setPen(QPen(bd, 1.0))
                p.setBrush(bg)
                p.drawRoundedRect(pr, pr_rad, pr_rad)
                # 顶部微高光
                p.setPen(QPen(QColor(255, 255, 255, 190), 0.8))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(pr.adjusted(0.8, 0.8, -0.8, -0.8), pr_rad - 0.8, pr_rad - 0.8)
            else:
                p.setPen(QPen(QColor(255, 255, 255, 175), 0.9))
                p.setBrush(QColor(255, 255, 255, 86))
                p.drawRoundedRect(pr, pr_rad, pr_rad)

            # 彩色圆点
            dot_c = QColor(c_lo)
            if not is_act and has_val and rated:
                dot_c.setAlpha(185)
            elif not has_val or not rated:
                dot_c.setAlpha(135)
            p.setPen(Qt.NoPen)
            p.setBrush(dot_c)
            p.drawEllipse(QPointF(cx_cursor + dot_x, pr.center().y()), dot_r, dot_r)

            # 档位名
            p.setFont(f_name)
            p.setPen(QColor(c_lo) if is_act else QColor(theme.INK2 if has_val else theme.MUT))
            p.drawText(QRectF(cx_cursor + name_x, pill_y, nw + 2, pill_h), Qt.AlignLeft | Qt.AlignVCenter, name)

            # 阈值区间
            p.setFont(f_hint)
            hc = QColor(c_lo) if is_act else QColor(theme.MUT_SOFT)
            if is_act:
                hc.setAlpha(210)
            p.setPen(hc)
            p.drawText(
                QRectF(cx_cursor + name_x + nw + name_gap, pill_y, hw + 2, pill_h),
                Qt.AlignLeft | Qt.AlignVCenter,
                hint,
            )
            cx_cursor += pw + gap

        # 最右侧极简说明：100% → 0% 比例提示（空间充足时显示）
        tip = "按真实容量比例映射 · 左优右差"
        f_tip = theme.make_font(9 if compact else 9.5, QFont.Normal)
        p.setFont(f_tip)
        tw_tip = QFontMetrics(f_tip).horizontalAdvance(tip)
        if right - cx_cursor > tw_tip + 12.0:
            p.setPen(QColor(theme.MUT_SOFT))
            p.drawText(
                QRectF(right - tw_tip, pill_y, tw_tip, pill_h),
                Qt.AlignRight | Qt.AlignVCenter,
                tip,
            )

    p.restore()


# ── 共享环形健康度表盘矢量绘制（控件 / PNG / PDF 共用） ──
def paint_donut_gauge(
    p: QPainter,
    area: QRectF,
    pct: float | None,
    label: str = "SOH",
    sub: str = "",
    danger: bool | None = None,
    pulse: float = 0.0,
    muted: bool = False,
) -> None:
    """绘制 Apple iOS 26 液态玻璃环形健康度表盘。"""
    p.save()
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.TextAntialiasing, True)

    side = min(area.width(), area.height())
    cx = area.center().x()
    cy = area.center().y()
    pad = side * 0.115
    ring_d = max(20.0, side - pad * 2.0)
    ring_r = ring_d * 0.5
    rect = QRectF(cx - ring_r, cy - ring_r, ring_d, ring_d)
    thickness = max(11.0, side * 0.088)

    # Colour contract for every SOH dial (UI and exports):
    #   未满充 → 灰色；满充且 < 80% → 红色；满充且 >= 80% → 默认紫色。
    is_muted = bool(muted)
    is_danger = (not is_muted) and pct is not None and pct < 80.0
    is_ref = (pct is not None) and ("参考" in sub)
    is_excellent = (pct is not None) and (not is_muted) and (not is_danger) and (not is_ref) and (pct >= 90.0)
    level = max(0.0, min(100.0, float(pct))) if pct is not None else 0.0

    # 1. 外围精密 60 分度刻度环（柔和淡雅，已达区间微亮）
    tick_outer = ring_r + thickness * 0.5 + side * 0.036
    tick_inner_minor = tick_outer - side * 0.015
    tick_inner_major = tick_outer - side * 0.025
    active_ticks = int(round(level / 100.0 * 60)) if pct is not None else 0
    for k in range(60):
        ang = math.radians(-90.0 + k * 6.0)
        cos_a, sin_a = math.cos(ang), math.sin(ang)
        is_major = (k % 5 == 0)
        ti = tick_inner_major if is_major else tick_inner_minor
        if pct is not None and k <= active_ticks:
            tc = QColor("#8E9AB0" if is_muted else (theme.BAD if is_danger else (theme.GOOD if is_excellent else theme.ACCENT)))
            tc.setAlpha(92 if is_major else 46)
        else:
            tc = QColor(92, 108, 152, 54 if is_major else 28)
        p.setPen(QPen(tc, 1.15 if is_major else 0.75, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(
            QPointF(cx + cos_a * ti, cy + sin_a * ti),
            QPointF(cx + cos_a * tick_outer, cy + sin_a * tick_outer),
        )

    # 2. 外圈柔和环境光晕
    if pct is not None:
        aura_c = QColor("#98A4B8" if is_muted else (theme.BAD if is_danger else (theme.ACCENT if not is_ref else "#7C8BB5")))
        aura_r = ring_r + thickness * 1.15 + pulse * 7.0
        aura = QRadialGradient(QPointF(cx, cy), aura_r)
        aura.setColorAt(0.56, QColor(aura_c.red(), aura_c.green(), aura_c.blue(), 0))
        aura.setColorAt(0.76, QColor(aura_c.red(), aura_c.green(), aura_c.blue(), int(30 + pulse * 36)))
        aura.setColorAt(1.00, QColor(aura_c.red(), aura_c.green(), aura_c.blue(), 0))
        p.setPen(Qt.NoPen)
        p.setBrush(aura)
        p.drawEllipse(QPointF(cx, cy), aura_r, aura_r)

    # 3. 凹陷磨砂水晶轨道底槽
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QColor(72, 90, 140, 26), thickness + 2.2, Qt.SolidLine, Qt.RoundCap))
    p.drawArc(rect, 90 * 16, -360 * 16)
    p.setPen(QPen(QColor(255, 255, 255, 198), thickness, Qt.SolidLine, Qt.RoundCap))
    p.drawArc(rect, 90 * 16, -360 * 16)
    # 轨道内部柔暗弧线增加凹槽立体感
    p.setPen(QPen(QColor(132, 148, 190, 32), thickness * 0.42, Qt.SolidLine, Qt.RoundCap))
    p.drawArc(rect.adjusted(0, 0.7, 0, 0.7), 90 * 16, -360 * 16)

    # 4. 进度液态光环
    if pct is not None and level > 0.01:
        span = int(round(-360.0 * level / 100.0 * 16.0))
        if is_muted:
            c1, cm, c2 = QColor("#AAB4C7"), QColor("#B9C2D3"), QColor("#8F9BB1")
        elif is_danger:
            c1, cm, c2 = QColor("#DF3F52"), QColor("#F25C6E"), QColor("#FF8994")
        elif is_ref:
            c1, cm, c2 = QColor("#7B88B8"), QColor("#9AA5CE"), QColor("#B4BCE0")
        elif is_excellent:
            c1, cm, c2 = QColor("#4A6CF7"), QColor("#28B59B"), QColor("#18B87E")
        else:
            c1, cm, c2 = QColor(theme.ACCENT), QColor("#766CF8"), QColor(theme.ACCENT_2)

        grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        grad.setColorAt(0.0, c1)
        grad.setColorAt(0.52, cm)
        grad.setColorAt(1.0, c2)

        # 扩散折射彩影
        glow = QColor(c1)
        glow.setAlpha(44 + int(56 * pulse))
        p.setPen(QPen(glow, thickness + 8.5 + 12.0 * pulse, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(rect, 90 * 16, span)

        # 主渐变弧
        p.setPen(QPen(QBrush(grad), thickness, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(rect, 90 * 16, span)

        # 管状液态玻璃顶面高光带
        spec = QLinearGradient(rect.left(), rect.top(), rect.right(), rect.bottom())
        spec.setColorAt(0.0, QColor(255, 255, 255, 138))
        spec.setColorAt(0.45, QColor(255, 255, 255, 55))
        spec.setColorAt(1.0, QColor(255, 255, 255, 92))
        p.setPen(QPen(QBrush(spec), thickness * 0.28, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(rect, 90 * 16, span)

        # 终点发光宝石珠
        end_ang = math.radians(-90.0 + 360.0 * level / 100.0)
        ex = cx + math.cos(end_ang) * ring_r
        ey = cy + math.sin(end_ang) * ring_r
        p.setPen(Qt.NoPen)
        tip_halo = QColor(c2)
        tip_halo.setAlpha(110 + int(90 * pulse))
        p.setBrush(tip_halo)
        p.drawEllipse(QPointF(ex, ey), thickness * 0.56, thickness * 0.56)
        p.setBrush(QColor(255, 255, 255, 238))
        p.drawEllipse(QPointF(ex, ey), thickness * 0.25, thickness * 0.25)

    # 5. 中央悬浮液态玻璃透镜圆盘
    lens_r = max(10.0, ring_r - thickness * 0.62)
    lens_rect = QRectF(cx - lens_r, cy - lens_r, lens_r * 2.0, lens_r * 2.0)

    # 透镜柔影
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(46, 62, 112, 18))
    p.drawEllipse(lens_rect.adjusted(-1, 2.5, 1, 3.8))

    lens_fill = QRadialGradient(QPointF(cx - lens_r * 0.25, cy - lens_r * 0.35), lens_r * 1.45)
    lens_fill.setColorAt(0.00, QColor(255, 255, 255, 244))
    lens_fill.setColorAt(0.62, QColor(248, 251, 255, 214))
    lens_fill.setColorAt(1.00, QColor(236, 242, 255, 182))
    p.setBrush(lens_fill)
    p.drawEllipse(lens_rect)

    # 透镜顶部弧形高光
    lp = QPainterPath()
    lp.addEllipse(lens_rect)
    p.save()
    p.setClipPath(lp)
    lg = QLinearGradient(0, lens_rect.top(), 0, lens_rect.top() + lens_r * 0.95)
    lg.setColorAt(0.0, QColor(255, 255, 255, 150))
    lg.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillRect(lens_rect, lg)
    p.restore()

    # 透镜对角线镜面细环
    l_rim = QLinearGradient(lens_rect.topLeft(), lens_rect.bottomRight())
    l_rim.setColorAt(0.0, QColor(255, 255, 255, 252))
    l_rim.setColorAt(0.5, QColor(198, 212, 246, 110))
    l_rim.setColorAt(1.0, QColor(255, 255, 255, 228))
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QBrush(l_rim), 1.25))
    p.drawEllipse(lens_rect)

    # 6. 中心精密排版：大号数字 + 精致 % 后缀 + SOH 小标 + 玻璃评级徽章
    if pct is None:
        num_str = "—"
        has_pct = False
    elif abs(pct - round(pct)) < 0.05:
        num_str = f"{pct:.0f}"
        has_pct = True
    else:
        num_str = f"{pct:.1f}"
        has_pct = True

    big_px = max(20, int(side * 0.195))
    pct_px = max(11, int(big_px * 0.48))
    f_big = theme.make_font(big_px, QFont.Bold, numeric=True, letter_spacing=-0.8)
    f_pct = theme.make_font(pct_px, QFont.DemiBold, numeric=True)
    fm_big = QFontMetrics(f_big)
    fm_pct = QFontMetrics(f_pct)

    ink_main = QColor("#4B5565" if is_muted else (theme.BAD if (pct is not None and is_danger) else (theme.INK if pct is not None else theme.MUT)))
    num_w = fm_big.horizontalAdvance(num_str)
    pct_w = fm_pct.horizontalAdvance("%") + 1.5 if has_pct else 0.0
    total_w = num_w + pct_w
    base_y = cy + big_px * 0.12 - (side * 0.032 if sub else side * 0.01)

    p.setFont(f_big)
    p.setPen(ink_main)
    start_x = cx - total_w * 0.5
    p.drawText(QPointF(start_x, base_y), num_str)

    if has_pct:
        p.setFont(f_pct)
        pc = QColor(ink_main)
        pc.setAlpha(185)
        p.setPen(pc)
        p.drawText(QPointF(start_x + num_w + 1.5, base_y - big_px * 0.04), "%")

    # SOH 口径副标签
    lbl_px = max(9, int(side * 0.055))
    f_lbl = theme.make_font(lbl_px, QFont.Medium)
    p.setFont(f_lbl)
    p.setPen(QColor(theme.MUT))
    lbl_y = base_y + side * 0.032
    p.drawText(
        QRectF(lens_rect.left() + 6, lbl_y, lens_rect.width() - 12, lbl_px + 6),
        Qt.AlignHCenter | Qt.AlignTop,
        label,
    )

    # 底部内置液态玻璃评级胶囊
    if sub:
        sub_px = max(9, int(side * 0.054))
        f_sub = theme.make_font(sub_px, QFont.DemiBold)
        p.setFont(f_sub)
        fm_sub = QFontMetrics(f_sub)
        pill_w = min(lens_rect.width() - 18.0, fm_sub.horizontalAdvance(sub) + 18.0)
        pill_h = max(17.0, sub_px + 8.0)
        pill_y = lbl_y + lbl_px + 7.5
        pill_r = QRectF(cx - pill_w * 0.5, pill_y, pill_w, pill_h)

        if pct is None or is_muted:
            bc = QColor("#6F7C91" if is_muted else theme.MUT)
        elif is_danger:
            bc = QColor(theme.BAD)
        elif is_ref:
            bc = QColor(theme.WARN)
        else:
            bc = QColor(theme.GOOD)

        p.setPen(QPen(QColor(bc.red(), bc.green(), bc.blue(), 75), 0.85))
        p.setBrush(QColor(bc.red(), bc.green(), bc.blue(), 26))
        p.drawRoundedRect(pill_r, pill_h * 0.5, pill_h * 0.5)
        p.setPen(bc)
        p.drawText(pill_r, Qt.AlignCenter, sub)

    p.restore()


class RatingBar(QWidget):
    """横向评级尺：左优右差，真实比例三段，液态玻璃游标与数值气泡。"""

    SEGMENTS = (
        ("优秀", "≥90", "#0E9F6E", 0.10),
        ("良好", "80–89", "#27C48B", 0.10),
        ("建议更换电池", "<80", "#E24458", 0.80),
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pct: float = 0.0
        self._has_value: bool = False
        self._rated: bool = True
        self.setMinimumHeight(84)
        self.setMaximumHeight(84)
        self._anim = QPropertyAnimation(self, b"pct", self)
        self._anim.setDuration(780)
        self._anim.setEasingCurve(QEasingCurve.OutQuart)

    def get_pct(self) -> float:
        return self._pct

    def set_pct(self, value: float):
        self._pct = float(value)
        self.update()

    pct = Property(float, get_pct, set_pct)

    def set_value(self, pct, rated: bool = True, animate: bool = True):
        if pct is None:
            self._anim.stop()
            self._has_value = False
            self._pct = 0.0
            self._rated = bool(rated)
            self.update()
            return
        target = max(0.0, float(pct))
        was_empty = not self._has_value
        self._has_value = True
        self._rated = bool(rated)
        if animate and self.isVisible():
            self._anim.stop()
            self._anim.setStartValue(target if was_empty else self._pct)
            self._anim.setEndValue(target)
            self._anim.start()
        else:
            self._anim.stop()
            self._pct = target
            self.update()

    def finish_animation(self):
        if self._anim.state() == QPropertyAnimation.Running:
            end_v = self._anim.endValue()
            self._anim.stop()
            if end_v is not None:
                self._pct = float(end_v)
        self.update()

    def _pos(self, pct: float, left: float, width: float) -> float:
        """按真实比例映射：100 在最左，0 在最右。"""
        return left + (100.0 - max(0.0, min(100.0, pct))) / 100.0 * width

    def paintEvent(self, event):
        p = QPainter(self)
        paint_rating_bar(
            p,
            QRectF(0.0, 0.0, float(self.width()), float(self.height())),
            self._pct if self._has_value else None,
            rated=self._rated,
            compact=True,
        )
        p.end()


class DonutGauge(QWidget):
    """圆环式 SOH 表盘：渐变液态光环 + 精密刻度 + 悬浮玻璃透镜内圈。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pct: float | None = None
        self._target_pct: float | None = None
        self._label: str = "SOH"
        self._sub: str = ""
        self._danger: bool | None = None
        self.setMinimumSize(172, 172)

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(720)
        self._anim.setEasingCurve(QEasingCurve.OutQuart)
        self._anim.valueChanged.connect(self._on_anim)

        self._pulse: float = 0.0
        self._pulse_anim = QVariantAnimation(self)
        self._pulse_anim.setDuration(760)
        self._pulse_anim.setEasingCurve(QEasingCurve.InOutSine)
        self._pulse_anim.setStartValue(0.0)
        self._pulse_anim.setKeyValueAt(0.32, 1.0)
        self._pulse_anim.setEndValue(0.0)
        self._pulse_anim.valueChanged.connect(self._on_pulse)
        self._anim.finished.connect(self._pulse_anim.start)

    def _on_pulse(self, value):
        self._pulse = float(value)
        self.update()

    def _on_anim(self, value):
        self._pct = float(value)
        self.update()

    def set_value(self, pct, label="SOH", sub="", animated=True, danger=None, muted: bool = False):
        self._label = label
        self._sub = sub
        self._danger = danger
        self._muted = bool(muted)
        if pct is None:
            self._anim.stop()
            self._pulse_anim.stop()
            self._pulse = 0.0
            self._pct = None
            self._target_pct = None
            self.update()
            return
        self._target_pct = float(pct)
        if not animated:
            self._anim.stop()
            self._pulse_anim.stop()
            self._pulse = 0.0
            self._pct = float(pct)
            self.update()
            return
        start_v = self._pct if self._pct is not None else 0.0
        self._anim.stop()
        self._anim.setStartValue(float(start_v))
        self._anim.setEndValue(float(pct))
        self._anim.start()

    def finish_animation(self):
        if self._target_pct is not None:
            self._anim.stop()
            self._pulse_anim.stop()
            self._pulse = 0.0
            self._pct = self._target_pct
            self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        paint_donut_gauge(
            p,
            QRectF(0.0, 0.0, float(self.width()), float(self.height())),
            self._pct,
            label=self._label,
            sub=self._sub,
            danger=self._danger,
            pulse=self._pulse,
            muted=getattr(self, "_muted", False),
        )
        p.end()


class LineChart(QWidget):
    """多序列平滑曲线图，带液态玻璃面积渐变、实时徽章与悬停读数气泡。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._series: list[dict] = []
        self._suffix: str = ""
        self._title: str = ""
        self._y_ticks: list[float] | None = None
        self._hover_idx: int | None = None
        self._plot = QRectF()
        self._n: int = 0
        self._reveal: float = 1.0
        self.setMinimumHeight(230)
        self.setMouseTracking(True)

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(520)
        self._anim.setEasingCurve(QEasingCurve.OutQuart)
        self._anim.valueChanged.connect(self._on_reveal)

    def _on_reveal(self, value):
        self._reveal = float(value)
        self.update()

    def set_series(self, series: list[dict], suffix: str = "", title: str = "", animate: bool = True,
                   y_ticks: list[float] | None = None):
        self._series = series or []
        self._suffix = suffix
        self._title = title
        self._y_ticks = [float(v) for v in y_ticks] if y_ticks and len(y_ticks) >= 2 else None
        self._hover_idx = None
        self._n = max((len(s.get("points", [])) for s in self._series), default=0)
        if animate and self._n >= 2:
            self._anim.stop()
            self._reveal = 0.0
            self._anim.setStartValue(0.0)
            self._anim.setEndValue(1.0)
            self._anim.start()
        else:
            self._anim.stop()
            self._reveal = 1.0
        self.update()

    def finish_animation(self):
        """立即结束揭示动画，供截图/导出前调用。"""
        self._anim.stop()
        self._reveal = 1.0
        self.update()

    def _visible_points(self, pts: list) -> list[tuple[float, float]]:
        """按揭示进度返回应绘制的点（最后一个为插值点）。"""
        if not pts:
            return []
        if self._reveal >= 1.0:
            return [(float(i), v) for i, (_, v) in enumerate(pts) if v is not None]
        lim = self._reveal * max(0, len(pts) - 1)
        out = [(float(i), v) for i, (_, v) in enumerate(pts) if i <= lim and v is not None]
        i0 = int(lim)
        if i0 + 1 < len(pts) and pts[i0][1] is not None and pts[i0 + 1][1] is not None:
            frac = lim - i0
            if frac <= 0:
                return out
            v = pts[i0][1] + (pts[i0 + 1][1] - pts[i0][1]) * frac
            out.append((lim, v))
        return out

    def _segments(self, pts):
        groups = []
        for i, value in self._visible_points(pts):
            if not groups or i - groups[-1][-1][0] > 1.000001:
                groups.append([])
            groups[-1].append((i, value))
        return groups

    def _layout(self) -> QRectF:
        left, right, top, bottom = (71 if "mAh" in self._suffix else 56), 20, 46, 34
        self._plot = QRectF(
            left,
            top,
            max(1.0, self.width() - left - right),
            max(1.0, self.height() - top - bottom),
        )
        return self._plot

    def _collect_values(self) -> list[float]:
        vals: list[float] = []
        for s in self._series:
            for _, v in s.get("points", []):
                if v is not None:
                    vals.append(float(v))
        return vals

    def _x_at(self, idx: int | float) -> float:
        if self._n <= 1:
            return self._plot.left() + self._plot.width() / 2.0
        return self._plot.left() + self._plot.width() * idx / (self._n - 1)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        plot = self._layout()

        base_font = theme.make_font(10.5, QFont.Medium, numeric=True)
        fm = QFontMetrics(base_font)
        p.setFont(base_font)

        # 标题行 + 右上角最新值液态玻璃徽章
        if self._title:
            accent_c = QColor(self._series[0]["color"]) if self._series else QColor(theme.ACCENT)
            p.setPen(Qt.NoPen)
            p.setBrush(accent_c)
            p.drawEllipse(QPointF(16.0, 20.0), 3.8, 3.8)
            f_title = theme.make_font(13, QFont.DemiBold)
            p.setFont(f_title)
            p.setPen(QColor(theme.INK))
            p.drawText(QRectF(26.0, 7.0, self.width() - 140.0, 26.0), Qt.AlignLeft | Qt.AlignVCenter, self._title)

            # 单序列时右上角展示最新值胶囊
            if len(self._series) == 1:
                pts0 = self._series[0].get("points", [])
                last_v = pts0[-1][1] if pts0 else None
                if last_v is not None:
                    badge_txt = format_power_w(last_v) if self._suffix == " W" else f"{last_v:.1f}{self._suffix}"
                    fb = theme.make_font(11, QFont.Bold, numeric=True)
                    p.setFont(fb)
                    bw = QFontMetrics(fb).horizontalAdvance(badge_txt) + 18.0
                    bh = 22.0
                    br = QRectF(plot.right() - bw, 9.0, bw, bh)
                    p.setPen(QPen(QColor(accent_c.red(), accent_c.green(), accent_c.blue(), 82), 0.9))
                    p.setBrush(QColor(accent_c.red(), accent_c.green(), accent_c.blue(), 26))
                    p.drawRoundedRect(br, bh * 0.5, bh * 0.5)
                    p.setPen(accent_c)
                    p.drawText(br, Qt.AlignCenter, badge_txt)
            p.setFont(base_font)

        vals = self._collect_values()
        if not vals or self._n == 0:
            # 精致空态占位虚线框
            p.setPen(QPen(QColor(110, 126, 168, 42), 1.0, Qt.DashLine))
            p.setBrush(QColor(255, 255, 255, 42))
            p.drawRoundedRect(plot.adjusted(0, 6, 0, -6), 14, 14)
            p.setPen(QColor(theme.MUT))
            p.setFont(theme.make_font(12, QFont.Normal))
            p.drawText(plot, Qt.AlignCenter, "暂无采样数据")
            p.end()
            return

        lo, hi = min(vals), max(vals)
        if self._y_ticks:
            ticks = list(self._y_ticks)
            lo, hi = ticks[0], ticks[-1]
        else:
            if hi - lo < 1e-9:
                lo, hi = lo - 1.0, hi + 1.0
            margin = (hi - lo) * 0.18
            lo -= margin
            hi += margin
            ticks = _nice_ticks(lo, hi, 4)
            lo = min(lo, ticks[0])
            hi = max(hi, ticks[-1])
        span = (hi - lo) if hi > lo else 1.0

        def y_at(v: float) -> float:
            return plot.bottom() - (float(v) - lo) / span * plot.height()

        # 柔和虚线水平网格 & Y 轴刻度
        grid_pen = QPen(QColor(84, 102, 148, 34), 1.0, Qt.DashLine)
        grid_pen.setDashPattern([3.0, 4.0])
        for i_t, t in enumerate(ticks):
            y = y_at(t)
            p.setPen(QPen(QColor(84, 102, 148, 52), 1.0) if i_t == 0 else grid_pen)
            p.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            txt = f"{t:g}{self._suffix}"
            p.setPen(QColor(theme.MUT_SOFT))
            p.drawText(QRectF(0.0, y - 9.0, plot.left() - 9.0, 18.0), Qt.AlignRight | Qt.AlignVCenter, txt)

        # X 轴时间刻度
        if self._series:
            labels = self._series[0].get("points", [])
            n = len(labels)
            k = max(2, min(6, int(plot.width() / 110) + 1)) if n > 1 else 1
            k = min(k, n)
            if k <= 1:
                idxs = [0] if n else []
            else:
                idxs = sorted({round(i * (n - 1) / (k - 1)) for i in range(k)})
            p.setPen(QColor(theme.MUT_SOFT))
            for i in idxs:
                x = self._x_at(i)
                lx = min(max(x - 42.0, 0.0), self.width() - 84.0)
                p.drawText(
                    QRectF(lx, plot.bottom() + 9.0, 84.0, 18.0),
                    Qt.AlignHCenter | Qt.AlignTop,
                    str(labels[i][0]),
                )

        # 单序列液态面积渐变填充
        if len(self._series) == 1 and self._n >= 2:
            s0 = self._series[0]
            for vis in self._segments(s0.get("points", [])):
                if len(vis) < 2:
                    continue
                qpts = [QPointF(self._x_at(idx), y_at(v)) for idx, v in vis]
                curve = _monotone_spline_path(qpts)
                area_path = QPainterPath(curve)
                area_path.lineTo(qpts[-1].x(), plot.bottom())
                area_path.lineTo(qpts[0].x(), plot.bottom())
                area_path.closeSubpath()

                grad = QLinearGradient(0, plot.top(), 0, plot.bottom())
                base_c = QColor(s0["color"])
                c1 = QColor(base_c.red(), base_c.green(), base_c.blue(), 78)
                cm = QColor(base_c.red(), base_c.green(), base_c.blue(), 26)
                c2 = QColor(base_c.red(), base_c.green(), base_c.blue(), 0)
                grad.setColorAt(0.0, c1)
                grad.setColorAt(0.62, cm)
                grad.setColorAt(1.0, c2)
                p.setPen(Qt.NoPen)
                p.setBrush(QBrush(grad))
                p.drawPath(area_path)
                p.setBrush(Qt.NoBrush)

        # 曲线本体（带柔和辉光层）
        for s in self._series:
            color = QColor(s["color"])
            for vis in self._segments(s.get("points", [])):
                qpts = [QPointF(self._x_at(idx), y_at(v)) for idx, v in vis]
                path = _monotone_spline_path(qpts)

                # 柔和底层发光
                glow_c = QColor(color.red(), color.green(), color.blue(), 46)
                p.setPen(QPen(glow_c, 6.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                p.drawPath(path)

                # 主曲线
                p.setPen(QPen(color, 2.35, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                p.drawPath(path)

                if self._n <= 24:
                    p.setBrush(QColor("#FFFFFF"))
                    p.setPen(QPen(color, 1.8))
                    for idx, v in vis:
                        if abs(idx - round(idx)) > 1e-6:
                            continue
                        p.drawEllipse(QPointF(self._x_at(idx), y_at(v)), 3.2, 3.2)
                    p.setBrush(Qt.NoBrush)
                else:
                    # 末端实时发光点
                    last_pt = qpts[-1]
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor(color.red(), color.green(), color.blue(), 52))
                    p.drawEllipse(last_pt, 7.2, 7.2)
                    p.setBrush(QColor("#FFFFFF"))
                    p.setPen(QPen(color, 2.0))
                    p.drawEllipse(last_pt, 3.6, 3.6)
                    p.setBrush(Qt.NoBrush)

        # 多序列图例
        if len(self._series) > 1:
            lx = plot.left() + 4.0
            ly = plot.top() + 6.0
            for s in self._series:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(s["color"]))
                p.drawRoundedRect(QRectF(lx, ly + 3, 10, 10), 3, 3)
                p.setBrush(Qt.NoBrush)
                p.setPen(QColor(theme.INK2))
                name_s = str(s["name"])
                p.drawText(QRectF(lx + 15, ly - 3, 110, 20), Qt.AlignLeft | Qt.AlignVCenter, name_s)
                lx += 15 + fm.horizontalAdvance(name_s) + 22

        # 悬停十字参考线 & 液态玻璃浮窗气泡
        if self._reveal >= 1.0 and self._hover_idx is not None and 0 <= self._hover_idx < self._n:
            hx = self._x_at(self._hover_idx)
            guide_pen = QPen(QColor(90, 108, 246, 95), 1.1, Qt.DashLine)
            guide_pen.setDashPattern([3.0, 3.0])
            p.setPen(guide_pen)
            p.drawLine(QPointF(hx, plot.top()), QPointF(hx, plot.bottom()))

            for s in self._series:
                pts = s.get("points", [])
                if self._hover_idx < len(pts) and pts[self._hover_idx][1] is not None:
                    sc = QColor(s["color"])
                    pt_h = QPointF(hx, y_at(pts[self._hover_idx][1]))
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor(sc.red(), sc.green(), sc.blue(), 58))
                    p.drawEllipse(pt_h, 9.0, 9.0)
                    p.setBrush(QColor("#FFFFFF"))
                    p.setPen(QPen(sc, 2.3))
                    p.drawEllipse(pt_h, 4.4, 4.4)
            p.setBrush(Qt.NoBrush)

            rows_tip: list[tuple[str | None, str]] = []
            if self._series:
                pts0 = self._series[0].get("points", [])
                if self._hover_idx < len(pts0):
                    rows_tip.append((None, str(pts0[self._hover_idx][0])))
            for s in self._series:
                pts = s.get("points", [])
                if self._hover_idx < len(pts) and pts[self._hover_idx][1] is not None:
                    v = pts[self._hover_idx][1]
                    v_txt = format_power_w(v) if self._suffix == " W" else f"{v:g}{self._suffix}"
                    rows_tip.append((s["color"], f"{s['name']}  {v_txt}"))

            f_tip_t = theme.make_font(10, QFont.Medium, numeric=True)
            f_tip_v = theme.make_font(11, QFont.DemiBold, numeric=True)
            fm_tv = QFontMetrics(f_tip_v)
            box_w = (max(fm_tv.horizontalAdvance(t) + (12 if c else 0) for c, t in rows_tip) + 22) if rows_tip else 68
            box_h = len(rows_tip) * 18 + 14
            bx = hx + 12.0
            if bx + box_w > plot.right():
                bx = hx - box_w - 12.0
            bx = max(plot.left(), bx)
            by = plot.top() + 8.0
            box = QRectF(bx, by, box_w, box_h)

            theme.draw_liquid_glass(
                p, box, radius=11.0, strength=1.22, shadow=True, shadow_alpha=0.95, rim_boost=1.0
            )
            ty = by + 7.0
            for c_hex, txt in rows_tip:
                if c_hex:
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor(c_hex))
                    p.drawEllipse(QPointF(bx + 13.0, ty + 9.0), 3.0, 3.0)
                    p.setFont(f_tip_v)
                    p.setPen(QColor(theme.INK))
                    p.drawText(QRectF(bx + 20.0, ty, box_w - 28.0, 18.0), Qt.AlignLeft | Qt.AlignVCenter, txt)
                else:
                    p.setFont(f_tip_t)
                    p.setPen(QColor(theme.MUT))
                    p.drawText(QRectF(bx + 11.0, ty, box_w - 20.0, 18.0), Qt.AlignLeft | Qt.AlignVCenter, txt)
                ty += 18.0

        p.end()

    def mouseMoveEvent(self, event):
        if self._reveal < 1.0:
            return
        plot = self._plot
        if self._n > 0 and plot.width() > 0:
            x = event.position().x()
            if plot.left() - 6 <= x <= plot.right() + 6:
                if self._n == 1:
                    idx = 0
                else:
                    idx = round((x - plot.left()) / plot.width() * (self._n - 1))
                    idx = max(0, min(self._n - 1, int(idx)))
                if idx != self._hover_idx:
                    self._hover_idx = idx
                    self.update()
                return
        if self._hover_idx is not None:
            self._hover_idx = None
            self.update()

    def leaveEvent(self, event):
        if self._hover_idx is not None:
            self._hover_idx = None
            self.update()
