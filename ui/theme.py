# SPDX-License-Identifier: GPL-3.0-only
"""界面主题：Apple iOS 26 液态玻璃（Liquid Glass）视觉系统。

保留原有的冷光浅色玻璃基因（冰蓝 / 淡紫 / 薄荷 / 柔粉光晕），全面升级为
多层光学折射质感：柔和多层投影、半透明珍珠白磨砂主体、顶部凸透镜高光、
对角线镜面亮边、细微棱镜折射内晕，以及精细的矢量图标与字体搭配。
"""

from __future__ import annotations

import math
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontDatabase,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)

# ── 色彩体系（高通透冷调极光 + 高对比深墨字色 + Apple 宝石态语义色） ──
BG_TOP = "#F3F6FE"
BG_MID = "#E8EEFB"
BG_BOTTOM = "#DCE5F8"

INK = "#161B2E"
INK2 = "#3B4359"
MUT = "#525F79"
MUT_SOFT = "#66758F"

RULE = "#DCE2F0"
RULE_SOFT = "#E9EEF8"

ACCENT = "#5A6CF6"
ACCENT_2 = "#8E6DF7"
ACCENT_3 = "#67A9FF"
ACCENT_SOFT = "#ECEDFF"

GOOD = "#07855F"
GOOD_BRIGHT = "#30D194"
GOOD_DEEP = "#0D8A5E"
MINT = "#2AC78E"

WARN = "#D98A16"
WARN_DEEP = "#9A5E08"
WARN_TEXT = "#6D4C1E"
WARN_SOFT = "#FFF6E5"

BAD = "#DF3F52"
BAD_BRIGHT = "#F56B7C"

# 极光折射柔光斑
BLOB_1 = "#A8BEFF"   # 冰蓝靛（左上）
BLOB_2 = "#9CEAD2"   # 极光薄荷（右上）
BLOB_3 = "#F1C0EA"   # 淡兰柔粉（右下）
BLOB_4 = "#B2D7FF"   # 晴空青蓝（左下）
BLOB_5 = "#D8CCFF"   # 紫晶轻雾（中景）

# 兼容原有常量名
FONT_UI = '"Microsoft YaHei UI", "Microsoft YaHei", "BatteryScope UI SC", "Segoe UI", sans-serif'
FONT_MONO = '"Cascadia Mono", "Consolas", monospace'
GLASS = "rgba(255, 255, 255, 0.44)"
GLASS_STRONG = "rgba(255, 255, 255, 0.62)"
GLASS_BORDER = "rgba(255, 255, 255, 0.88)"
SHADOW_COLOR = (46, 62, 112, 34)

_FONT_CACHE: dict[str, str] = {}


def _pick_font(key: str, candidates: tuple[str, ...], fallback: str) -> str:
    cached = _FONT_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        fams = set(QFontDatabase.families())
    except Exception:
        fams = set()
    for name in candidates:
        if name in fams:
            _FONT_CACHE[key] = name
            return name
    _FONT_CACHE[key] = fallback
    return fallback


def load_fallback_font(path, verify=False):
    """Use a bundled, OFL-licensed subset when Windows lacks Chinese fonts."""
    native = {"Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "HarmonyOS Sans SC", "MiSans"}
    if not verify and native.intersection(QFontDatabase.families()):
        return True
    idx = QFontDatabase.addApplicationFont(str(path))
    families = QFontDatabase.applicationFontFamilies(idx) if idx >= 0 else []
    if "BatteryScope UI SC" not in families:
        return False
    _FONT_CACHE.clear()
    _FONT_OBJ_CACHE.clear()
    return True


def ui_font_family() -> str:
    return _pick_font(
        "ui",
        ("PingFang SC", "HarmonyOS Sans SC", "MiSans", "Microsoft YaHei UI", "Microsoft YaHei", "BatteryScope UI SC", "Segoe UI"),
        "Microsoft YaHei UI",
    )


def num_font_family() -> str:
    return _pick_font(
        "num",
        ("SF Pro Display", "Segoe UI Variable Display", "Segoe UI", "DIN Next LT Pro", "Microsoft YaHei UI", "BatteryScope UI SC"),
        "Segoe UI",
    )


def mono_font_family() -> str:
    return _pick_font(
        "mono",
        ("SF Mono", "Cascadia Mono", "Consolas", "Microsoft YaHei UI"),
        "Consolas",
    )


_FONT_OBJ_CACHE: dict[tuple[str, int, int, float], QFont] = {}


def make_font(
    px: int,
    weight: QFont.Weight = QFont.Normal,
    numeric: bool = False,
    mono: bool = False,
    letter_spacing: float = 0.0,
) -> QFont:
    fam = mono_font_family() if mono else (num_font_family() if numeric else ui_font_family())
    size_px = max(6, int(px))
    w_val = int(weight) if not isinstance(weight, int) else weight
    ls_val = round(float(letter_spacing), 2) if letter_spacing else 0.0
    key = (fam, size_px, w_val, ls_val)
    cached = _FONT_OBJ_CACHE.get(key)
    if cached is not None:
        return QFont(cached)
    f = QFont(fam)
    f.setPixelSize(size_px)
    f.setWeight(weight)
    f.setHintingPreference(QFont.PreferNoHinting)
    if ls_val:
        f.setLetterSpacing(QFont.AbsoluteSpacing, ls_val)
    if len(_FONT_OBJ_CACHE) < 256:
        _FONT_OBJ_CACHE[key] = f
    return QFont(f)


def health_color(pct: float | None) -> str:
    if pct is None:
        return MUT
    if pct >= 80:
        return GOOD
    return BAD


def mix_color(hex_a: str | QColor, hex_b: str | QColor, t: float) -> QColor:
    a = QColor(hex_a)
    b = QColor(hex_b)
    t = max(0.0, min(1.0, float(t)))
    return QColor(
        int(a.red() + (b.red() - a.red()) * t),
        int(a.green() + (b.green() - a.green()) * t),
        int(a.blue() + (b.blue() - a.blue()) * t),
        int(a.alpha() + (b.alpha() - a.alpha()) * t),
    )


def draw_aurora_backdrop(
    p: QPainter,
    rect: QRectF,
    phase: float = 0.0,
    intensity: float = 1.0,
    for_print: bool = False,
) -> None:
    """绘制 iOS 26 液态玻璃底层极光网格背景。"""
    w = rect.width()
    h = rect.height()
    ox = rect.left()
    oy = rect.top()
    base_scale = max(w, h)

    grad = QLinearGradient(ox, oy, ox + w * 0.25, oy + h)
    if for_print:
        grad.setColorAt(0.0, QColor("#F7F9FF"))
        grad.setColorAt(0.5, QColor("#F1F5FD"))
        grad.setColorAt(1.0, QColor("#EBF0FB"))
    else:
        grad.setColorAt(0.0, QColor(BG_TOP))
        grad.setColorAt(0.52, QColor(BG_MID))
        grad.setColorAt(1.0, QColor(BG_BOTTOM))
    p.fillRect(rect, grad)

    dx1 = math.sin(phase * 0.9) * 0.032
    dy1 = math.cos(phase * 0.7) * 0.026
    dx2 = math.cos(phase * 0.8 + 1.4) * 0.030
    dy2 = math.sin(phase * 0.65 + 0.8) * 0.024
    dx3 = math.sin(phase * 0.75 + 2.6) * 0.028
    dy3 = math.cos(phase * 0.6 + 1.9) * 0.025
    dx4 = math.cos(phase * 0.65 + 4.1) * 0.026
    dy4 = math.sin(phase * 0.85 + 3.2) * 0.022

    blobs = [
        (0.11 + dx1, 0.09 + dy1, 0.56, BLOB_1, 195),
        (0.89 + dx2, 0.06 + dy2, 0.50, BLOB_2, 185),
        (0.80 + dx3, 0.88 + dy3, 0.54, BLOB_3, 175),
        (0.06 + dx4, 0.86 + dy4, 0.48, BLOB_4, 170),
        (0.47 - dx1 * 0.7, 0.40 + dy2 * 0.8, 0.42, BLOB_5, 118),
        (0.52 + dx2 * 0.5, 0.14 - dy1 * 0.5, 0.36, "#FFFFFF", 145),
    ]
    p.setPen(Qt.NoPen)
    for fx, fy, fr, col, alpha in blobs:
        a = max(0, min(255, int(alpha * intensity)))
        if a <= 0:
            continue
        center = QPointF(ox + w * fx, oy + h * fy)
        rad = base_scale * fr
        rg = QRadialGradient(center, rad)
        c0 = QColor(col)
        c0.setAlpha(a)
        cm = QColor(col)
        cm.setAlpha(int(a * 0.42))
        c1 = QColor(col)
        c1.setAlpha(0)
        rg.setColorAt(0.0, c0)
        rg.setColorAt(0.52, cm)
        rg.setColorAt(1.0, c1)
        p.setBrush(QBrush(rg))
        p.drawRect(rect)

    # 极细斜向珍珠光晕，增强玻璃背景通透纵深
    if not for_print:
        sheen = QLinearGradient(ox, oy, ox + w, oy + h)
        sheen.setColorAt(0.0, QColor(255, 255, 255, int(46 * intensity)))
        sheen.setColorAt(0.45, QColor(255, 255, 255, 0))
        sheen.setColorAt(0.75, QColor(142, 168, 255, int(18 * intensity)))
        sheen.setColorAt(1.0, QColor(255, 255, 255, int(34 * intensity)))
        p.fillRect(rect, sheen)


def draw_liquid_glass(
    p: QPainter,
    rect: QRectF,
    radius: float = 22.0,
    strength: float = 1.0,
    hover: float = 0.0,
    hover_pos: QPointF | None = None,
    tint: str | QColor | None = None,
    tint_alpha: int = 0,
    shadow: bool = True,
    shadow_alpha: float = 1.0,
    rim_boost: float = 1.0,
    elevated: bool = False,
) -> None:
    """绘制 Apple iOS 26 液态玻璃光学表面（7 层纯 QPainter 渲染，零离屏闪烁）。"""
    st = max(0.25, min(1.35, float(strength)))
    hv = max(0.0, min(1.0, float(hover)))
    rad = min(float(radius), rect.width() * 0.5, rect.height() * 0.5)

    p.save()
    p.setRenderHint(QPainter.Antialiasing, True)

    # 1. 多层柔和冷调投影（环境漫反射 + 贴底接触阴影）
    if shadow and shadow_alpha > 0.01:
        p.setPen(Qt.NoPen)
        layers = [
            (5.5, 4.8, 7),
            (3.6, 3.2, 11),
            (2.0, 1.9, 14),
            (0.9, 0.9, 12),
        ] if elevated else [
            (3.6, 3.2, 7),
            (2.2, 2.0, 11),
            (1.1, 1.1, 13),
        ]
        hv_mul = 1.0 + hv * 0.35
        for spread, dy, base_a in layers:
            sa = max(0, min(60, int(base_a * shadow_alpha * hv_mul)))
            if sa <= 0:
                continue
            sr = rect.adjusted(-spread * 0.45, dy * 0.35, spread * 0.45, dy + spread * 0.35)
            sp = QPainterPath()
            sp.addRoundedRect(sr, rad + spread * 0.3, rad + spread * 0.3)
            p.fillPath(sp, QColor(26, 68, 90, int(sa*.58)))

    path = QPainterPath()
    path.addRoundedRect(rect, rad, rad)

    # 2. 半透明珍珠白磨砂玻璃主体
    body = QLinearGradient(rect.left(), rect.top(), rect.left() + rect.width() * 0.18, rect.bottom())
    a_top = min(238, int((191 + hv * 28) * st))
    a_mid = min(224, int((154 + hv * 22) * st))
    a_bot = min(228, int((177 + hv * 20) * st))
    body.setColorAt(0.0, QColor(255, 255, 255, a_top))
    body.setColorAt(0.48, QColor(248, 251, 255, a_mid))
    body.setColorAt(1.0, QColor(244, 248, 255, a_bot))
    p.fillPath(path, body)

    # 可选微弱语义色调染色（如暖琥珀警示条 / 激活徽章）
    if tint is not None and tint_alpha > 0:
        tc = QColor(tint)
        tc.setAlpha(max(0, min(200, int(tint_alpha))))
        p.fillPath(path, tc)

    # 内部折射与高光均裁剪于圆角路径内
    p.save()
    p.setClipPath(path)

    # 3. 顶部凸透镜弧面高光液膜
    dome_h = max(14.0, rect.height() * 0.48)
    hl = QLinearGradient(0, rect.top(), 0, rect.top() + dome_h)
    hl.setColorAt(0.0, QColor(255, 255, 255, min(220, int((106 + hv * 32) * min(st, 1.15)))))
    hl.setColorAt(0.32, QColor(255, 255, 255, min(140, int((40 + hv * 16) * min(st, 1.15)))))
    hl.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillRect(QRectF(rect.left(), rect.top(), rect.width(), dome_h), hl)

    # 4. iOS 26 标志性边角棱镜折射内晕（左上冰青白 / 右下淡紫光）
    tl_rad = max(rect.width(), rect.height()) * 0.55
    tl_glow = QRadialGradient(QPointF(rect.left() + rad * 0.4, rect.top() + rad * 0.25), tl_rad)
    tl_glow.setColorAt(0.0, QColor(255, 255, 255, int(52 + hv * 28)))
    tl_glow.setColorAt(0.45, QColor(218, 236, 255, int(18 + hv * 12)))
    tl_glow.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillRect(rect, tl_glow)

    br_glow = QRadialGradient(QPointF(rect.right() - rad * 0.35, rect.bottom() - rad * 0.25), tl_rad * 0.72)
    br_glow.setColorAt(0.0, QColor(202, 212, 255, int(28 + hv * 18)))
    br_glow.setColorAt(0.55, QColor(235, 224, 255, int(12 + hv * 10)))
    br_glow.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillRect(rect, br_glow)

    # 交互式光标追踪镜面光斑
    if hv > 0.01 and hover_pos is not None:
        sr = max(110.0, min(rect.width(), rect.height()) * 1.15)
        sp_grad = QRadialGradient(hover_pos, sr)
        sp_grad.setColorAt(0.0, QColor(255, 255, 255, int(74 * hv)))
        sp_grad.setColorAt(0.45, QColor(232, 240, 255, int(26 * hv)))
        sp_grad.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.fillRect(rect, sp_grad)

    # 5. 底部内折射阴影 + 贴边反光唇
    bot_h = max(10.0, min(28.0, rect.height() * 0.24))
    bs = QLinearGradient(0, rect.bottom() - bot_h, 0, rect.bottom())
    bs.setColorAt(0.0, QColor(112, 128, 172, 0))
    bs.setColorAt(0.76, QColor(112, 128, 172, int(14 * min(st, 1.1))))
    bs.setColorAt(1.0, QColor(255, 255, 255, int(52 + hv * 22)))
    p.fillRect(QRectF(rect.left(), rect.bottom() - bot_h, rect.width(), bot_h), bs)

    # 内侧柔和顶部弧边高光线（贴合圆角，不生硬截断）
    inner_r = rect.adjusted(1.25, 1.25, -1.25, -1.25)
    if inner_r.width() > 4 and inner_r.height() > 4:
        inner_path = QPainterPath()
        ir = max(1.0, rad - 1.25)
        inner_path.addRoundedRect(inner_r, ir, ir)
        inner_grad = QLinearGradient(inner_r.left(), inner_r.top(), inner_r.right(), inner_r.bottom())
        inner_grad.setColorAt(0.0, QColor(255, 255, 255, min(255, int((155 + hv * 55) * rim_boost))))
        inner_grad.setColorAt(0.24, QColor(214, 234, 255, min(255, int((55 + hv * 25) * rim_boost))))
        inner_grad.setColorAt(0.55, QColor(255, 255, 255, 0))
        inner_grad.setColorAt(0.84, QColor(225, 218, 255, min(255, int((36 + hv * 20) * rim_boost))))
        inner_grad.setColorAt(1.0, QColor(255, 255, 255, min(255, int((110 + hv * 45) * rim_boost))))
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QBrush(inner_grad), 1.0))
        p.drawPath(inner_path)

    p.restore()  # end clip

    # 6. 极细外轮廓冷灰描边（在极浅背景下依然界定清晰玻璃边缘）
    p.setBrush(Qt.NoBrush)
    outer_r = rect.adjusted(-0.25, -0.25, 0.25, 0.25)
    outer_path = QPainterPath()
    outer_path.addRoundedRect(outer_r, rad + 0.25, rad + 0.25)
    p.setPen(QPen(QColor(54, 72, 122, int(24 + hv * 12)), 0.75))
    p.drawPath(outer_path)

    # 7. iOS 26 标志性对角线镜面高光玻璃边框（11 点与 5 点钟方向最亮，腰部通透）
    rim = QLinearGradient(rect.topLeft(), rect.bottomRight())
    rim.setColorAt(0.00, QColor(255, 255, 255, min(255, int((248) * rim_boost))))
    rim.setColorAt(0.22, QColor(255, 255, 255, min(255, int((168 + hv * 48) * rim_boost))))
    rim.setColorAt(0.50, QColor(222, 232, 255, min(255, int((84 + hv * 48) * rim_boost))))
    rim.setColorAt(0.78, QColor(255, 255, 255, min(255, int((145 + hv * 46) * rim_boost))))
    rim.setColorAt(1.00, QColor(255, 255, 255, min(255, int((232 + hv * 23) * rim_boost))))
    p.setPen(QPen(QBrush(rim), 1.25))
    p.drawPath(path)

    p.restore()


def draw_icon(
    p: QPainter,
    name: str,
    rect: QRectF,
    color: str | QColor,
    pen_w: float = 1.55,
) -> None:
    """绘制 SF Symbols 风格的极简圆角矢量图标（纯 QPainter，高清无锯齿）。"""
    c = QColor(color)
    cx = rect.center().x()
    cy = rect.center().y()
    s = min(rect.width(), rect.height())
    u = s / 16.0  # 16x16 逻辑栅格

    def pt(x: float, y: float) -> QPointF:
        return QPointF(cx + (x - 8.0) * u, cy + (y - 8.0) * u)

    def rf(x: float, y: float, w: float, h: float) -> QRectF:
        return QRectF(cx + (x - 8.0) * u, cy + (y - 8.0) * u, w * u, h * u)

    p.save()
    p.setRenderHint(QPainter.Antialiasing, True)
    pen = QPen(c, pen_w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)

    if name == "overview":
        p.drawRoundedRect(rf(2.2, 2.2, 4.9, 4.9), 1.5 * u, 1.5 * u)
        p.drawRoundedRect(rf(8.9, 2.2, 4.9, 4.9), 1.5 * u, 1.5 * u)
        p.drawRoundedRect(rf(2.2, 8.9, 4.9, 4.9), 1.5 * u, 1.5 * u)
        p.drawRoundedRect(rf(8.9, 8.9, 4.9, 4.9), 1.5 * u, 1.5 * u)
    elif name == "history":
        p.drawArc(rf(2,2,12,12), 135*16, -320*16)
        p.drawLine(pt(1.5, 2), pt(1.5, 6))
        p.drawLine(pt(1.5, 6), pt(5.5, 6))
        p.drawLine(pt(8, 4.5), pt(8, 8))
        p.drawLine(pt(8, 8), pt(10.5, 9.5))
    elif name == "monitor":
        path = QPainterPath()
        path.moveTo(pt(1.6, 8.8))
        path.lineTo(pt(4.3, 8.8))
        path.lineTo(pt(6.0, 3.6))
        path.lineTo(pt(9.1, 12.6))
        path.lineTo(pt(11.1, 6.8))
        path.lineTo(pt(12.2, 8.8))
        path.lineTo(pt(14.4, 8.8))
        p.drawPath(path)
    elif name == "settings":
        # 苹果风格三条调节滑杆
        for yy, kx in ((4.2, 10.6), (8.0, 5.4), (11.8, 9.8)):
            p.drawLine(pt(2.0, yy), pt(kx - 1.6, yy))
            p.drawLine(pt(kx + 1.6, yy), pt(14.0, yy))
            p.drawEllipse(pt(kx, yy), 1.45 * u, 1.45 * u)
    elif name == "refresh":
        p.drawArc(rf(2.6, 2.6, 10.8, 10.8), 35 * 16, 285 * 16)
        path = QPainterPath()
        path.moveTo(pt(10.8, 2.5))
        path.lineTo(pt(13.2, 4.6))
        path.lineTo(pt(10.3, 5.7))
        p.drawPath(path)
    elif name == "bolt":
        path = QPainterPath()
        path.moveTo(pt(9.3, 1.7))
        path.lineTo(pt(3.7, 8.9))
        path.lineTo(pt(7.8, 8.9))
        path.lineTo(pt(6.7, 14.3))
        path.lineTo(pt(12.3, 7.1))
        path.lineTo(pt(8.2, 7.1))
        path.closeSubpath()
        p.setBrush(c)
        p.setPen(QPen(c, pen_w * 0.55, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(path)
    elif name == "export":
        # Share box + upward arrow
        path = QPainterPath()
        path.moveTo(pt(5.5, 6.4))
        path.lineTo(pt(3.5, 6.4))
        path.quadTo(pt(2.4, 6.4), pt(2.4, 7.5))
        path.lineTo(pt(2.4, 12.6))
        path.quadTo(pt(2.4, 13.7), pt(3.5, 13.7))
        path.lineTo(pt(12.5, 13.7))
        path.quadTo(pt(13.6, 13.7), pt(13.6, 12.6))
        path.lineTo(pt(13.6, 7.5))
        path.quadTo(pt(13.6, 6.4), pt(12.5, 6.4))
        path.lineTo(pt(10.5, 6.4))
        p.drawPath(path)
        p.drawLine(pt(8.0, 9.8), pt(8.0, 2.3))
        arr = QPainterPath()
        arr.moveTo(pt(5.4, 4.8))
        arr.lineTo(pt(8.0, 2.2))
        arr.lineTo(pt(10.6, 4.8))
        p.drawPath(arr)
    elif name == "chevron_down":
        path = QPainterPath()
        path.moveTo(pt(4.2, 6.2))
        path.lineTo(pt(8.0, 10.1))
        path.lineTo(pt(11.8, 6.2))
        p.drawPath(path)
    elif name == "image":
        p.drawRoundedRect(rf(2.0, 2.8, 12.0, 10.4), 2.2 * u, 2.2 * u)
        p.setBrush(c)
        p.setPen(Qt.NoPen)
        p.drawEllipse(pt(5.4, 6.1), 1.05 * u, 1.05 * u)
        p.setBrush(Qt.NoBrush)
        p.setPen(pen)
        m = QPainterPath()
        m.moveTo(pt(2.8, 11.7))
        m.lineTo(pt(6.2, 8.5))
        m.lineTo(pt(8.6, 10.8))
        m.lineTo(pt(10.6, 8.7))
        m.lineTo(pt(13.2, 11.6))
        p.drawPath(m)
    elif name == "pdf":
        path = QPainterPath()
        path.moveTo(pt(4.2, 2.0))
        path.lineTo(pt(9.6, 2.0))
        path.lineTo(pt(12.6, 5.0))
        path.lineTo(pt(12.6, 13.0))
        path.quadTo(pt(12.6, 14.0), pt(11.6, 14.0))
        path.lineTo(pt(4.2, 14.0))
        path.quadTo(pt(3.2, 14.0), pt(3.2, 13.0))
        path.lineTo(pt(3.2, 3.0))
        path.quadTo(pt(3.2, 2.0), pt(4.2, 2.0))
        p.drawPath(path)
        p.drawLine(pt(9.4, 2.2), pt(9.4, 5.1))
        p.drawLine(pt(9.4, 5.1), pt(12.4, 5.1))
        p.drawLine(pt(5.5, 8.3), pt(10.3, 8.3))
        p.drawLine(pt(5.5, 10.9), pt(8.8, 10.9))
    elif name == "battery":
        p.drawRoundedRect(rf(1.6, 4.4, 11.2, 7.2), 2.0 * u, 2.0 * u)
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        p.drawRoundedRect(rf(3.2, 6.0, 7.4, 4.0), 1.0 * u, 1.0 * u)
        p.drawRoundedRect(rf(13.4, 6.5, 1.3, 3.0), 0.6 * u, 0.6 * u)
    elif name == "cycles":
        p.drawArc(rf(2.5, 2.5, 11.0, 11.0), 25 * 16, 135 * 16)
        p.drawArc(rf(2.5, 2.5, 11.0, 11.0), 205 * 16, 135 * 16)
        a1 = QPainterPath()
        a1.moveTo(pt(11.2, 2.6))
        a1.lineTo(pt(13.2, 4.6))
        a1.lineTo(pt(10.6, 5.4))
        p.drawPath(a1)
        a2 = QPainterPath()
        a2.moveTo(pt(4.8, 13.4))
        a2.lineTo(pt(2.8, 11.4))
        a2.lineTo(pt(5.4, 10.6))
        p.drawPath(a2)
    elif name == "temp":
        p.drawRoundedRect(rf(6.4, 2.0, 3.2, 7.8), 1.6 * u, 1.6 * u)
        p.drawEllipse(pt(8.0, 11.5), 2.5 * u, 2.5 * u)
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        p.drawEllipse(pt(8.0, 11.5), 1.35 * u, 1.35 * u)
        p.drawRoundedRect(rf(7.35, 6.2, 1.3, 4.8), 0.6 * u, 0.6 * u)
    elif name == "volt":
        p.drawEllipse(pt(8.0, 8.0), 5.8 * u, 5.8 * u)
        vp = QPainterPath()
        vp.moveTo(pt(5.7, 5.6))
        vp.lineTo(pt(8.0, 10.8))
        vp.lineTo(pt(10.3, 5.6))
        p.drawPath(vp)
    elif name == "current":
        p.drawLine(pt(2.2, 8.0), pt(13.2, 8.0))
        ap = QPainterPath()
        ap.moveTo(pt(9.6, 4.6))
        ap.lineTo(pt(13.4, 8.0))
        ap.lineTo(pt(9.6, 11.4))
        p.drawPath(ap)
    elif name == "info":
        p.drawEllipse(pt(8.0, 8.0), 5.7 * u, 5.7 * u)
        p.drawLine(pt(8.0, 7.4), pt(8.0, 11.0))
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        p.drawEllipse(pt(8.0, 5.1), 0.85 * u, 0.85 * u)
    elif name == "scale":
        p.drawRoundedRect(rf(1.8, 5.7, 12.4, 4.6), 2.3 * u, 2.3 * u)
        p.drawLine(pt(5.4, 5.9), pt(5.4, 10.1))
        p.drawLine(pt(8.8, 5.9), pt(8.8, 10.1))
    elif name == "shield":
        sp = QPainterPath()
        sp.moveTo(pt(8.0, 2.0))
        sp.lineTo(pt(13.0, 4.2))
        sp.lineTo(pt(13.0, 8.2))
        sp.quadTo(pt(13.0, 12.2), pt(8.0, 14.2))
        sp.quadTo(pt(3.0, 12.2), pt(3.0, 8.2))
        sp.lineTo(pt(3.0, 4.2))
        sp.closeSubpath()
        p.drawPath(sp)
        ck = QPainterPath()
        ck.moveTo(pt(5.7, 8.1))
        ck.lineTo(pt(7.3, 9.7))
        ck.lineTo(pt(10.5, 6.4))
        p.drawPath(ck)
    elif name == "steps":
        for yy in (4.3, 8.0, 11.7):
            p.drawLine(pt(6.0, yy), pt(13.6, yy))
            p.setPen(Qt.NoPen)
            p.setBrush(c)
            p.drawEllipse(pt(3.2, yy), 1.0 * u, 1.0 * u)
            p.setBrush(Qt.NoBrush)
            p.setPen(pen)
    elif name == "wifi":
        for radius in (3.7, 7.2, 10.6):
            p.drawArc(rf(8-radius, 13-radius, radius*2, radius*2), 49*16, 82*16)
        p.setBrush(c)
        p.setPen(Qt.NoPen)
        p.drawEllipse(pt(8, 13), 1.15*u, 1.15*u)
    elif name == "usb":
        p.drawRoundedRect(rf(4.2, 2.0, 7.6, 12.0), 1.9 * u, 1.9 * u)
        p.drawLine(pt(6.8, 11.7), pt(9.2, 11.7))
    elif name == "folder":
        fp = QPainterPath()
        fp.moveTo(pt(2.0, 4.2))
        fp.quadTo(pt(2.0, 3.2), pt(3.0, 3.2))
        fp.lineTo(pt(6.2, 3.2))
        fp.lineTo(pt(7.6, 4.9))
        fp.lineTo(pt(13.0, 4.9))
        fp.quadTo(pt(14.0, 4.9), pt(14.0, 5.9))
        fp.lineTo(pt(14.0, 12.0))
        fp.quadTo(pt(14.0, 13.0), pt(13.0, 13.0))
        fp.lineTo(pt(3.0, 13.0))
        fp.quadTo(pt(2.0, 13.0), pt(2.0, 12.0))
        fp.closeSubpath()
        p.drawPath(fp)
    elif name == "book":
        p.drawRoundedRect(rf(2.8, 2.2, 10.4, 11.6), 1.8 * u, 1.8 * u)
        p.drawLine(pt(5.6, 2.4), pt(5.6, 13.6))
        p.drawLine(pt(7.6, 5.8), pt(10.8, 5.8))
        p.drawLine(pt(7.6, 8.6), pt(10.2, 8.6))
    elif name == "copy":
        p.drawRoundedRect(rf(5.4, 5.4, 8.0, 8.2), 1.6 * u, 1.6 * u)
        cp = QPainterPath()
        cp.moveTo(pt(10.5, 5.3))
        cp.lineTo(pt(10.5, 3.8))
        cp.quadTo(pt(10.5, 2.6), pt(9.3, 2.6))
        cp.lineTo(pt(3.8, 2.6))
        cp.quadTo(pt(2.6, 2.6), pt(2.6, 3.8))
        cp.lineTo(pt(2.6, 9.5))
        cp.quadTo(pt(2.6, 10.7), pt(3.8, 10.7))
        cp.lineTo(pt(5.2, 10.7))
        p.drawPath(cp)
    elif name == "check":
        ck = QPainterPath()
        ck.moveTo(pt(3.2, 8.3))
        ck.lineTo(pt(6.5, 11.6))
        ck.lineTo(pt(12.8, 4.6))
        p.drawPath(ck)
    elif name == "close":
        p.drawLine(pt(4.4, 4.4), pt(11.6, 11.6))
        p.drawLine(pt(11.6, 4.4), pt(4.4, 11.6))
    elif name == "alert":
        p.drawLine(pt(8.0, 4.2), pt(8.0, 8.9))
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        p.drawEllipse(pt(8.0, 11.5), 0.95 * u, 0.95 * u)
    elif name == "gauge":
        p.drawArc(rf(2.2, 2.2, 11.6, 11.6), -35 * 16, 250 * 16)
        p.drawLine(pt(8.0, 8.4), pt(11.1, 5.3))
        p.setPen(Qt.NoPen)
        p.setBrush(c)
        p.drawEllipse(pt(8.0, 8.4), 1.15 * u, 1.15 * u)
    elif name == "spark":
        sp = QPainterPath()
        sp.moveTo(pt(8.0, 1.8))
        sp.quadTo(pt(8.3, 7.7), pt(14.2, 8.0))
        sp.quadTo(pt(8.3, 8.3), pt(8.0, 14.2))
        sp.quadTo(pt(7.7, 8.3), pt(1.8, 8.0))
        sp.quadTo(pt(7.7, 7.7), pt(8.0, 1.8))
        p.setBrush(c)
        p.setPen(Qt.NoPen)
        p.drawPath(sp)

    p.restore()


def apply_windows_titlebar(window) -> None:
    """在 Windows 11/10 上同步亮色液态玻璃标题栏，消除突兀的黑色原生顶栏。"""
    try:
        import ctypes
        import sys

        if sys.platform != "win32":
            return
        hwnd = int(window.winId())
        if not hwnd:
            return
        dwm = ctypes.windll.dwmapi
        # DWMWA_USE_IMMERSIVE_DARK_MODE = 20 -> 0 (强制浅色标题栏)
        dark = ctypes.c_int(0)
        dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
        # DWMWA_WINDOW_CORNER_PREFERENCE = 33 -> 2 (DWMWCP_ROUND)
        corner = ctypes.c_int(2)
        dwm.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner), ctypes.sizeof(corner))
        # DWMWA_CAPTION_COLOR = 35 -> COLORREF (0x00BBGGRR) for #EFF3FC
        caption = ctypes.c_int(0x00FCF3EF)
        dwm.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(caption), ctypes.sizeof(caption))
        # DWMWA_TEXT_COLOR = 36 -> COLORREF for #12283C
        text_col = ctypes.c_int(0x002E1B16)
        dwm.DwmSetWindowAttribute(hwnd, 36, ctypes.byref(text_col), ctypes.sizeof(text_col))
        # DWMWA_BORDER_COLOR = 34 -> COLORREF for #CED8F0
        border_col = ctypes.c_int(0x00F0D8CE)
        dwm.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(border_col), ctypes.sizeof(border_col))
    except Exception:
        pass


STYLESHEET = f"""
* {{
    font-family: {FONT_UI};
    outline: none;
}}
QMainWindow {{
    background: {BG_BOTTOM};
}}
QWidget#Root {{
    background: transparent;
}}
QWidget {{
    color: {INK};
    font-size: 13px;
}}

/* ── 悬浮液态玻璃侧栏 ── */
QFrame#Sidebar {{
    background: transparent;
    border: none;
    border-radius: 26px;
}}
QLabel#Brand {{
    color: {INK};
    font-size: 16px;
    font-weight: 700;
    letter-spacing: 0.3px;
    background: transparent;
}}
QLabel#BrandSub {{
    color: {MUT};
    font-size: 10.5px;
    letter-spacing: 0.2px;
    background: transparent;
}}

/* ── 玻璃卡片容器 ── */
QFrame#Card, QFrame#CardHi, QFrame#Plain, QFrame#Stat {{
    background: transparent;
    border: none;
}}

QFrame#WarnBanner {{
    background: transparent;
    border: none;
    border-radius: 16px;
}}
QLabel#WarnIcon {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 #F3A833, stop:1 #D98A16);
    color: #FFFFFF;
    border-radius: 11px;
    font-size: 12.5px;
    font-weight: 700;
}}
QLabel#WarnText {{
    color: {WARN_TEXT};
    background: transparent;
}}

QFrame#Rule {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 rgba(88, 106, 154, 0.0),
        stop:0.06 rgba(88, 106, 154, 0.16),
        stop:0.50 rgba(255, 255, 255, 0.72),
        stop:0.94 rgba(88, 106, 154, 0.12),
        stop:1 rgba(88, 106, 154, 0.0));
    border: none;
    max-height: 1px;
    min-height: 1px;
}}

/* ── 字体层级 ── */
QLabel {{
    background: transparent;
}}
QLabel#CardTitle {{
    color: #414E6C;
    font-size: 13px;
    font-weight: 600;
    letter-spacing: 0.5px;
}}
QLabel#BigValue {{
    color: {INK};
    font-size: 27px;
    font-weight: 700;
    letter-spacing: -0.3px;
}}
QLabel#H1 {{
    color: {INK};
    font-size: 27px;
    font-weight: 700;
    letter-spacing: -0.2px;
}}
QLabel#H2 {{
    color: {INK};
    font-size: 16px;
    font-weight: 700;
    letter-spacing: 0.1px;
}}
QLabel#Muted {{
    color: {MUT};
    font-size: 12px;
}}
QLabel#Dim {{
    color: {INK2};
    font-size: 12.5px;
}}
QLabel#Mono {{
    color: {INK2};
    font-family: {FONT_MONO};
    font-size: 12px;
}}

/* ── 兜底 QPushButton 样式（LiquidButton 会接管自绘） ── */
QPushButton {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 rgba(255, 255, 255, 0.74), stop:1 rgba(244, 248, 255, 0.42));
    color: {INK};
    border: 1px solid rgba(255, 255, 255, 0.92);
    border-radius: 17px;
    padding: 8px 16px;
    font-size: 13px;
    font-weight: 500;
}}
QPushButton:hover {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 rgba(255, 255, 255, 0.90), stop:1 rgba(248, 251, 255, 0.62));
}}
QPushButton:pressed {{
    background: rgba(236, 241, 255, 0.58);
}}
QPushButton:disabled {{
    color: {MUT_SOFT};
    background: rgba(255, 255, 255, 0.28);
    border-color: rgba(255, 255, 255, 0.55);
}}
QPushButton#Primary {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 {ACCENT}, stop:1 {ACCENT_2});
    color: #FFFFFF;
    border: 1px solid rgba(255, 255, 255, 0.62);
    font-weight: 600;
}}
QPushButton#Primary:hover {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 #6879F8, stop:1 #9A7BF9);
}}
QPushButton#Primary:disabled {{
    background: rgba(90, 108, 246, 0.24);
    color: rgba(90, 108, 246, 0.85);
    border-color: rgba(255, 255, 255, 0.50);
}}

/* ── 液态玻璃下拉框 ── */
QComboBox {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 rgba(255, 255, 255, 0.72), stop:1 rgba(242, 247, 255, 0.38));
    color: {INK};
    border: 1px solid rgba(255, 255, 255, 0.92);
    border-radius: 17px;
    padding: 7px 14px;
    min-width: 62px;
    min-height: 20px;
    font-size: 12.5px;
    font-weight: 500;
}}
QComboBox:hover {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 rgba(255, 255, 255, 0.88), stop:1 rgba(246, 250, 255, 0.56));
    border-color: rgba(255, 255, 255, 0.98);
}}
QComboBox::drop-down {{
    border: none;
    width: 24px;
}}
QComboBox::down-arrow {{
    width: 0px;
    height: 0px;
    border-left: 4px solid transparent;
    border-right: 4px solid transparent;
    border-top: 5px solid {MUT};
    margin-right: 8px;
}}
QComboBox QAbstractItemView {{
    background: rgba(250, 252, 255, 0.96);
    border: 1px solid rgba(180, 194, 228, 0.55);
    border-radius: 14px;
    selection-background-color: {ACCENT_SOFT};
    selection-color: {ACCENT};
    padding: 5px;
    outline: none;
}}
QComboBox QAbstractItemView::item {{
    padding: 7px 12px;
    border-radius: 9px;
    min-height: 20px;
}}

/* ── 菜单 ── */
QMenu {{
    background: rgba(250, 252, 255, 0.94);
    border: 1px solid rgba(255, 255, 255, 0.95);
    border-radius: 14px;
    padding: 6px;
}}
QMenu::item {{
    color: {INK};
    padding: 8px 24px 8px 14px;
    border-radius: 9px;
}}
QMenu::item:selected {{
    background: {ACCENT_SOFT};
    color: {ACCENT};
}}

/* ── 表格 ── */
QTableWidget {{
    background: transparent;
    border: none;
    gridline-color: {RULE_SOFT};
    selection-background-color: {ACCENT_SOFT};
    selection-color: {INK};
}}
QTableWidget::item {{
    padding: 8px 10px;
    font-size: 12.5px;
}}
QHeaderView {{background:transparent;}}
QHeaderView::section {{
    background: rgba(232,237,255,0.52);
    color: {MUT};
    border: none;
    border-bottom: 1px solid {RULE};
    padding: 10px;
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.6px;
}}
QTableCornerButton::section {{
    background: transparent;
    border: none;
}}

/* ── 极简苹果风滚动条 ── */
QScrollBar:vertical {{
    background: transparent;
    width: 8px;
    margin: 6px 1px;
}}
QScrollBar::handle:vertical {{
    background: rgba(88, 102, 142, 0.22);
    border-radius: 4px;
    min-height: 36px;
}}
QScrollBar::handle:vertical:hover {{
    background: rgba(88, 102, 142, 0.42);
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: transparent;
    height: 0px;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 7px;
    margin: 1px 6px;
}}
QScrollBar::handle:horizontal {{
    background: rgba(88, 102, 142, 0.22);
    border-radius: 3px;
    min-width: 36px;
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    background: transparent;
    width: 0px;
}}

/* ── 液态玻璃输入框 ── */
QLineEdit {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 rgba(255, 255, 255, 0.72), stop:1 rgba(246, 249, 255, 0.46));
    color: {INK};
    border: 1px solid rgba(255, 255, 255, 0.94);
    border-radius: 13px;
    padding: 9px 14px;
    font-size: 13px;
    selection-background-color: rgba(90, 108, 246, 0.22);
    selection-color: {INK};
}}
QLineEdit:hover {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 rgba(255, 255, 255, 0.84), stop:1 rgba(249, 251, 255, 0.62));
}}
QLineEdit:focus {{
    background: rgba(255, 255, 255, 0.90);
    border: 1.5px solid {ACCENT};
}}
QLineEdit:read-only {{
    color: {INK2};
    background: rgba(255, 255, 255, 0.56);
}}

QToolTip {{
    background: rgba(24, 30, 48, 0.92);
    color: #F6F8FF;
    border: 1px solid rgba(255, 255, 255, 0.18);
    border-radius: 10px;
    padding: 6px 11px;
    font-size: 11.5px;
}}

QDialog {{
    background: transparent;
}}
QDialog QLabel {{
    background: transparent;
}}
"""
