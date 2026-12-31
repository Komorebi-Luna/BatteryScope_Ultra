# SPDX-License-Identifier: GPL-3.0-only
"""Resolution-independent ink, glass and instrument surfaces for the desktop UI."""
import math

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, QElapsedTimer
from PySide6.QtGui import (QBrush, QColor, QConicalGradient, QFont, QLinearGradient,
                           QPainter, QPainterPath, QPen, QRadialGradient)
from PySide6.QtWidgets import QFrame, QWidget
from ui import theme
from ui.charts import DonutGauge


def gradient(a, b, *colors):
    g = QLinearGradient(a, b)
    for i, c in enumerate(colors):
        g.setColorAt(i / (len(colors) - 1), QColor(c))
    return g


def halo(p, x, y, radius, color, alpha):
    c = QColor(color)
    g = QRadialGradient(QPointF(x, y), radius)
    c.setAlpha(alpha)
    g.setColorAt(0, c)
    c.setAlpha(0)
    g.setColorAt(1, c)
    p.setPen(Qt.NoPen)
    p.setBrush(g)
    p.drawEllipse(QPointF(x, y), radius, radius)


class DeepGlass(QFrame):
    def __init__(self, sidebar=False):
        super().__init__()
        self.sidebar = sidebar

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(2, 2, -2, -4)
        w, h = r.width(), r.height()
        shape = QPainterPath()
        shape.addRoundedRect(r, 24, 24)
        p.fillPath(shape.translated(0, 3), QColor(73, 81, 150, 23))
        p.setClipPath(shape)
        stops = ("#A8FFFFFF", "#42EEF2FF", "#70FFFAFF") if self.sidebar else ("#B6FFFFFF", "#78E8F0FF", "#63EEE1FF")
        p.fillPath(shape, gradient(r.topLeft(), r.bottomRight(), *stops))
        halo(p, w*.97, h*.12, w*.65, "#77F2D1", 72)
        halo(p, w*.09, h*.58, w*.51, "#A2B9FF", 74)
        halo(p, w*.85, h*.94, w*.51, "#F4A2D9", 72)
        p.setBrush(Qt.NoBrush)
        # Fine curved caustics along the glass edge.
        for i in range(19):
            arc = QPainterPath()
            y = h - (105 if self.sidebar else 15)
            arc.moveTo(-10, y - i * 2.3)
            arc.cubicTo(.42*w, y - 90 + i * 3, .67*w, y + 43 - i * 3, w+7, y - 26 - i * 3.6)
            p.setPen(QPen(QColor(255, 255, 255, 59 + i), .8))
            p.drawPath(arc)
        p.setClipping(False)
        p.setPen(QPen(QColor(255, 255, 255, 212), 1.2))
        p.drawPath(shape)
        p.end()


def liquid_selector(p, width, start, end, t, height):
    """One continuous liquid-glass capsule that glides with surface stretch.

    The previous version drew two lobes joined by a pinching waist; mid-flight
    it read as two capsules splitting apart. This keeps a single rounded body
    at every frame: it stretches slightly along the travel direction, narrows
    to conserve apparent volume, then settles into the destination row.
    """
    t = min(1.0, max(0.0, float(t)))
    eased = t * t * (3.0 - 2.0 * t)
    travel = end - start
    wave = math.sin(math.pi * t) ** 0.85
    extra = min(abs(travel) * 0.55, height * 1.15) * wave
    body_h = height + extra
    half_w = (width / 2.0 - 3.0) * (1.0 - 0.055 * wave)
    cx = width / 2.0
    cy = start + height / 2.0 + travel * eased
    rect = QRectF(cx - half_w, cy - body_h / 2.0, half_w * 2.0, body_h)
    radius = min(half_w, body_h / 2.0)
    shape = QPainterPath()
    shape.addRoundedRect(rect, radius, radius)

    # Soft colored caustic shadow under the single body.
    p.fillPath(shape.translated(0, 2.6), QColor(70, 86, 170, 24))
    p.fillPath(shape, gradient(rect.topLeft(), rect.bottomRight(),
                               "#96FFFFFF", "#437DAAFF", "#608F64E7"))
    gloss = QLinearGradient(0, rect.top(), 0, rect.bottom())
    gloss.setColorAt(0.0, QColor(255, 255, 255, 178))
    gloss.setColorAt(0.26, QColor(255, 255, 255, 46))
    gloss.setColorAt(0.66, QColor(239, 235, 255, 0))
    gloss.setColorAt(1.0, QColor(255, 255, 255, 88))
    p.fillPath(shape, gloss)

    p.save()
    p.setClipPath(shape)
    # Refractions stay inside the same body and travel with it.
    halo(p, cx - half_w * 0.60, rect.top() + body_h * 0.26, half_w * 0.92,
         "#EEFFFF", 84 - int(22 * wave))
    halo(p, cx + half_w * 0.54, rect.bottom() - body_h * 0.20, half_w * 0.82,
         "#A7D9FF", 50)
    halo(p, cx - half_w * 0.22, rect.top() + body_h * (0.34 + 0.16 * eased),
         half_w * 0.55, "#FFFFFF", 46)
    p.restore()

    rim = gradient(rect.topLeft(), rect.bottomRight(),
                   "#F8FFFFFF", "#ABA9EDFF", "#80A692E8", "#E5FFFFFF")
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QColor(62, 75, 144, 32), 2.8))
    p.drawPath(shape.translated(0, 1.2))
    p.setPen(QPen(QBrush(rim), 1.4))
    p.drawPath(shape)


class HealthDial(DonutGauge):
    """Gradient scale, optically aligned numeric readout and moving head."""
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.translate(self.width()/2, self.height()/2)
        size = min(self.width(), self.height(), 344) / 208
        p.scale(size, size)
        val = self._pct
        frac = 0 if val is None else max(0., min(1., val/100))
        # Colour contract: 未满充优先变灰；满充时 >= 80% 默认紫色，< 80% 红色。
        muted = bool(getattr(self, "_muted", False))
        danger = (not muted) and val is not None and val < 80.0
        hue = "#98A4B8" if muted else ("#EA496A" if danger else "#5D61EF")
        halo(p, 0, 0, 96, "#FFFFFF", 255)
        p.setPen(Qt.NoPen)
        p.setBrush(gradient(QPointF(-60,-60), QPointF(40,64), "#F6FFFFFF", "#83FFFFFF"))
        p.drawEllipse(QPointF(), 71, 71)
        halo(p, 0, 0, 105, hue, 20)
        tick_rgb = (128, 139, 158) if muted else (91, 96, 186)
        for i in range(60):
            p.setPen(QPen(QColor(*tick_rgb, 128 if muted and i % 5 == 0 else 70 if muted else (165 if i % 5 == 0 else 73)), 1.3))
            p.drawLine(QPointF(0, -100), QPointF(0, -94 if i % 5 == 0 else -97))
            p.rotate(6)
        p.setBrush(Qt.NoBrush)
        r = QRectF(-82, -82, 164, 164)
        p.setPen(QPen(QColor(105, 113, 212, 42), 13))
        p.drawEllipse(r)
        if frac:
            g = QConicalGradient(QPointF(), 90)
            if muted:
                for v, c in [(0, "#B4BECE"), (.44, "#AAB5C8"), (.85, "#95A1B7"), (1, "#C4CCDB")]:
                    g.setColorAt(v, QColor(c))
            else:
                for v, c in [(0, "#9061F7"), (.44, "#8F61F4"), (.85, "#5575F7"), (1, "#7DADFF")]:
                    g.setColorAt(v, QColor(hue if danger else c))
            p.setPen(QPen(QBrush(g), 13, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(r, 90*16, -round(5760*frac))
            x, y = math.sin(math.tau*frac)*82, -math.cos(math.tau*frac)*82
            halo(p, x, y, 18 + 6*self._pulse, hue, 145)
            p.setBrush(QColor("#FFFFFF"))
            p.drawEllipse(QPointF(x, y), 4.4, 4.4)
        number_size = 34 if val is None or val < 100 else 29 if val < 1000 else 23
        for txt, y, px, color in [(self._label, -34, 12, "#6C788B" if muted else "#5D6B86"),
                                  ("—" if val is None else f"{val:.1f}%", -1, number_size, "#39465A" if muted else "#161B2E"),
                                  (self._sub, 34, 13, "#6F7C91" if muted else ("#C82B51" if danger else "#4C57CB"))]:
            p.setPen(QColor(color))
            p.setFont(theme.make_font(px, QFont.DemiBold, numeric=px > 20))
            p.drawText(QRectF(-94, y-24, 188, 48), Qt.AlignCenter, txt)
        p.end()


class PhoneArt(QWidget):
    """Glass handset and floating charge badge. Vector paths stay crisp at high DPI."""
    def __init__(self):
        super().__init__()
        self.setMinimumSize(180, 220)
        self.clock = QElapsedTimer()
        self.clock.start()
        self.frames = QTimer(self)
        self.frames.setInterval(33)
        self.frames.timeout.connect(self._advance)

    def _advance(self):
        if not self.window().isMinimized():
            self.update()

    def showEvent(self, event):
        super().showEvent(event)
        self.frames.start()

    def hideEvent(self, event):
        self.frames.stop()
        super().hideEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.translate(self.width()*.48, self.height()*.5)
        k = min(self.width()/295, self.height()/298, 1.6)
        p.scale(k, k)
        t = self.clock.elapsed() / 1000.
        phase = t * math.tau / 4.4
        lift = math.sin(phase)
        halo(p, 0, 0, 144, "#9961FC", int(108 + 18 * lift))
        p.rotate(-19)
        p.setBrush(Qt.NoBrush)
        for i in range(3):
            radius = 104+i*18
            p.setPen(QPen(QColor(126, 108, 232, 122 - i*33), 1))
            p.drawEllipse(QPointF(0, 5), radius, 42+i*15)
            angle = t * (1.25 - i*.23) + i * 2.1
            x, y = radius*math.cos(angle), 5 + (42+i*15)*math.sin(angle)
            halo(p, x, y, 12, "#9C8BFC", 130)
            p.setBrush(QColor("#FBFFFF"))
            p.drawEllipse(QPointF(x, y), 2.9, 2.9)
            p.setBrush(Qt.NoBrush)
        p.rotate(19)
        p.translate(0, lift * 8)
        p.rotate(14 + 3.8*math.cos(phase))
        def slab(rect, radius, stops, edge="#86C8F3EC", weight=1):
            p.setPen(QPen(QColor(edge), weight))
            p.setBrush(gradient(rect.topLeft(), rect.bottomRight(), *stops))
            p.drawRoundedRect(rect, radius, radius)
        body = QRectF(-60, -117, 120, 234)
        slab(body.translated(-5, 4), 23, ("#9AB4BF","#2F647D","#85E0E2","#3D7985"))
        slab(body, 23, ("#E4FFFA","#4EB0C0","#F8FFFF","#65D3DF"), "#B7FFFF", 1.2)
        slab(body.adjusted(3, 3, -3, -3), 21, ("#0C2336","#0C3445"), "#0E3245")
        screen = body.adjusted(6, 6, -6, -6)
        slab(screen, 18, ("#4755B9","#638CDE","#7955BB","#2E3170"), "#5CA5CED3")
        p.save()
        mask = QPainterPath()
        mask.addRoundedRect(screen, 18, 18)
        p.setClipPath(mask)
        halo(p, 48, -65 + lift * 22, 97, "#5AFFDF", 173)
        for i in range(28):
            p.setPen(QPen(QColor(143, 255, 240, 34+i*2), .9))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(80, 117), 112+i*3, 106+i*2)
        sheen = (t % 4.4) / 4.4 * 540 - 240
        light = QLinearGradient(sheen-55, -40, sheen+50, 20)
        for pos, alpha in ((0,0),(.43,12),(.58,68),(.61,32),(1,0)):
            light.setColorAt(pos, QColor(255,255,255,alpha))
        p.fillRect(screen, light)
        p.restore()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#132A39"))
        p.drawEllipse(QPointF(0,-102), 3.2, 3.2)
        p.setBrush(QColor("#BAF3FF"))
        p.drawRoundedRect(QRectF(-16, 101, 32, 2), 1, 1)
        p.translate(0,-10)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(191, 255, 243, 70), 5))
        p.drawEllipse(QPointF(), 37, 37)
        p.setPen(QPen(QColor("#61FFCE"), 5, Qt.SolidLine, Qt.RoundCap))
        arc = 249 + 86 * math.sin(phase)
        p.drawArc(QRectF(-37,-37,74,74), 90*16, -round(arc*16))
        theta = math.radians(arc-90)
        halo(p, 37*math.cos(theta), 37*math.sin(theta), 13, "#B0FFDE", 226)
        halo(p, 0, 0, 29, "#A8FFE5", round(112 + 66*math.cos(phase*2)))
        theme.draw_icon(p,"bolt",QRectF(-16,-17,32,34),QColor("#D4FFED"),pen_w=2)
        p.rotate(-21)
        p.translate(64 + 4*math.sin(phase), 56 + 9*math.cos(phase))
        slab(QRectF(-43, -27, 86, 54), 17, ("#D387F6E9","#AD167F7D","#B92E97AC"), "#C1DCFFFF", 1.35)
        slab(QRectF(-23,-11,42,22), 6, ("#5C05454A","#5F11384E"), "#DAFFF9", 1.7)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#9DFFCD"))
        for i in range(4):
            p.setBrush(QColor(157,255,205,round(144 + 110*math.sin(phase*2-i*.9))))
            p.drawRoundedRect(QRectF(-19+i*9, -7, 7, 14), 2, 2)
        p.drawRoundedRect(QRectF(21,-4,3,8), 1.5, 1.5)
        p.end()

