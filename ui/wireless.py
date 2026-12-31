# SPDX-License-Identifier: GPL-3.0-only
"""Qt worker and high-contrast, local-only Android pairing code."""
from __future__ import annotations

import threading
from PySide6.QtCore import Qt, QThread, Signal, QVariantAnimation, QEasingCurve, QRectF, QPointF, QTimer, QElapsedTimer
from PySide6.QtGui import QColor, QPainter, QPixmap, QPen
from PySide6.QtWidgets import QLabel, QWidget, QHBoxLayout, QPushButton

import charge
import wireless
from ui import theme
from ui.optics import gradient, halo
import math


class RadioArt(QWidget):
    """Animated glass handset inside a softly pulsing discovery ring."""
    def __init__(self, pairing=False):
        super().__init__()
        self.pairing = pairing
        self.setFixedSize(150, 168)
        self.clock = QElapsedTimer()
        self.clock.start()
        self.loop = QTimer(self)
        self.loop.timeout.connect(self.update)

    def showEvent(self, event):
        super().showEvent(event)
        self.loop.start(40)

    def hideEvent(self, event):
        self.loop.stop()
        super().hideEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.translate(75, 82)
        t = self.clock.elapsed()/1000
        v = math.sin(t*1.75)
        halo(p, -5, 5, 74, "#8378FF", 101)
        halo(p, 17, -12, 56, "#2CE0CD", 94)
        p.setBrush(Qt.NoBrush)
        for i in range(3):
            phase = (t*.32+i/3) % 1
            r = 41+phase*33
            p.setPen(QPen(QColor(95,105,228,round(150*(1-phase))),1.35))
            p.drawEllipse(QPointF(),r,r)
        p.translate(-3, 4*v)
        p.rotate(-10 + v*3)
        body = QRectF(-32,-56,64,112)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(59,68,159,47))
        p.drawRoundedRect(body.translated(-3,5),15,15)
        p.setBrush(gradient(body.topLeft(),body.bottomRight(),"#EAFDFF","#a3b1ff","#F6FFFF","#ADB5F7"))
        p.setPen(QPen(QColor(255,255,255,229),1.5))
        p.drawRoundedRect(body,15,15)
        p.setBrush(gradient(body.topLeft(),body.bottomRight(),"#7774F4","#566AD9","#42BBCC"))
        p.setPen(QPen(QColor("#B7D8FF"),1.1))
        p.drawRoundedRect(body.adjusted(3,3,-3,-3),12,12)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(40,43,110,180))
        p.drawRoundedRect(QRectF(-9,-48,18,4),2,2)
        theme.draw_icon(p,"wifi",QRectF(-17,-20,34,34),"#FFFFFF",pen_w=3)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#D5FBFF"))
        p.drawRoundedRect(QRectF(-10,45,20,2.4),1,1)
        p.rotate(10-v*3)
        chip = QRectF(1,15-v*4,57,32)
        p.setBrush(gradient(chip.topLeft(),chip.bottomRight(),"#EEFFFFFF","#BFE2F8FF","#D6BEEFE9"))
        p.setPen(QPen(QColor("white"),1))
        p.drawRoundedRect(chip,13,13)
        if self.pairing:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#4C59A4"))
            for i in range(6):
                p.drawEllipse(QPointF(13+i*6.8,chip.center().y()),2,2)
        else:
            theme.draw_icon(p,"bolt",chip.adjusted(17,5,-17,-5),"#0B8A7F",pen_w=2.2)
        p.end()


class WirelessTabs(QWidget):
    selected = Signal(int)

    def __init__(self):
        super().__init__()
        self.setFixedHeight(44)
        self.buttons = []
        row = QHBoxLayout(self)
        row.setContentsMargins(3, 2, 3, 2)
        row.setSpacing(0)
        for i, label in enumerate(("扫码配对", "配对码", "连接管理")):
            b = QPushButton(label)
            b.setCursor(Qt.PointingHandCursor)
            b.setAutoDefault(False)
            b.setCheckable(True)
            b.setStyleSheet("QPushButton{background:transparent;border:none;font-size:14px;color:#465475;}"
                            "QPushButton:checked{color:#393A92;font-weight:700;}"
                            "QPushButton:focus{color:#4234BF;}")
            b.setFixedHeight(38)
            b.clicked.connect(lambda checked=False, n=i: self.selected.emit(n))
            row.addWidget(b, 1)
            self.buttons.append(b)
        self.position = 0.
        self.anim = QVariantAnimation(self)
        self.anim.setDuration(390)
        self.anim.setEasingCurve(QEasingCurve.InOutCubic)
        self.anim.valueChanged.connect(self.slide)

    def slide(self, value):
        self.position = value
        self.update()

    def choose(self, index):
        for i, b in enumerate(self.buttons):
            b.setChecked(i == index)
        self.anim.stop()
        self.anim.setStartValue(self.position)
        self.anim.setEndValue(float(index))
        self.anim.start()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(93, 99, 179, 25))
        p.drawRoundedRect(QRectF(self.rect()), 22, 22)
        step = (self.width()-6)/3
        stretch = min(1., abs(self.position-round(self.position))*2) * 13
        r = QRectF(4+step*self.position-stretch, 3, step-2+stretch*2, 37)
        theme.draw_liquid_glass(p, r, radius=18, tint=theme.ACCENT, tint_alpha=21, shadow_alpha=.52)
        p.end()


class PairingImage(QLabel):
    def __init__(self):
        super().__init__()
        self.setAlignment(Qt.AlignCenter)
        self.setFixedSize(184, 184)
        self.setStyleSheet("background:white;border:1px solid #DCE5FF;border-radius:20px;color:#526082;")
        self.setText("等待生成二维码")

    def render_code(self, name, secret):
        matrix = wireless.qr_matrix(name, secret)
        unit = 8
        pix = QPixmap(len(matrix)*unit, len(matrix)*unit)
        pix.fill(Qt.white)
        p = QPainter(pix)
        dark = QColor("#141E38")
        for y, row in enumerate(matrix):
            for x, bit in enumerate(row):
                if bit:
                    p.fillRect(x*unit, y*unit, unit, unit, dark)
        p.end()
        pix.setDevicePixelRatio(2.0)
        self.setPixmap(pix)


class WirelessWorker(QThread):
    progress = Signal(str)

    def __init__(self, action, *args):
        super().__init__()
        self.action = action
        self.args = args
        self.cancel = threading.Event()
        self.result = None
        self.error = ""
        self.paired = False

    def stop(self):
        self.cancel.set()

    def run(self):
        try:
            client = wireless.Client(charge.find_adb(), self.cancel)
            fn = getattr(client, self.action)
            if self.action in ("pair_qr", "pair_code"):
                self.result = fn(*self.args, self.progress.emit)
            else:
                self.result = fn(*self.args)
        except wireless.PairedOnly as exc:
            self.error = str(exc)
            self.paired = True
        except wireless.WirelessError as exc:
            self.error = str(exc)
        except Exception:
            self.error = "ADB 操作未完成。请检查平台工具和无线调试状态，再次尝试。"
        finally:
            self.args = ()

