# SPDX-License-Identifier: GPL-3.0-only
"""PySide6 UI, thread lifecycle, CapacityDialog & export tests for BatteryScope Ultra."""
from __future__ import annotations

import copy
import math
import os
import shutil
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from tests.conftest import ROOT  # noqa: F401

try:
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtGui import QFont, QIcon, QImage, QFontDatabase
    from PySide6.QtWidgets import QApplication, QLabel
    HAS_PYSIDE6 = True
except Exception:
    HAS_PYSIDE6 = False


def _pump(qapp, ms: int = 80) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()
    qapp.processEvents()


@unittest.skipUnless(HAS_PYSIDE6, "PySide6 is not installed in current Python environment")
class TestUiAndExportUltra(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app as app_mod
        import charge
        from ui import report, theme

        cls.app_mod = app_mod
        cls.charge = charge
        cls.report = report
        cls.theme = theme
        cls.qapp = QApplication.instance() or QApplication(["test_ui_ultra"])
        if not QFontDatabase.families() and os.name == "nt":
            for filename in ("msyh.ttc","msyhbd.ttc","segoeui.ttf","segoeuib.ttf","seguisb.ttf","consola.ttf"):
                QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"]) / "Fonts" / filename))
        cls.qapp.setStyle("Fusion")
        cls.qapp.setApplicationName("BatteryScope Ultra")
        cls.qapp.setFont(QFont(theme.ui_font_family(), 10))
        cls.qapp.setStyleSheet(theme.STYLESHEET)
        ico = str(app_mod.resource_path("assets/app.png"))
        if os.path.exists(ico):
            cls.qapp.setWindowIcon(QIcon(ico))
        cls.ico_path = ico

    def test_pure_english_titles_and_overview_fit(self):
        win = self.app_mod.MainWindow(demo=True)
        try:
            win.resize(1220, 768)
            win.show()
            _pump(self.qapp, 120)
            wt = win.windowTitle()
            brand_lbl = win.findChild(QLabel, "Brand")
            bt = brand_lbl.text() if brand_lbl else ""
            has_cjk = lambda s: any("\u4e00" <= ch <= "\u9fff" for ch in s)
            self.assertEqual(wt, "BatteryScope Ultra")
            self.assertFalse(has_cjk(wt))
            self.assertEqual(bt, "BatteryScope")
            self.assertFalse(has_cjk(bt))
            self.assertEqual(win.dash_scroll.verticalScrollBar().maximum(), 0)

            win.nav.setCurrentRow(1, animate=False)
            win._on_nav(1)
            _pump(self.qapp, 80)
            self.assertTrue(win.page_mon.btn_export.isVisible())
            self.assertLess(win.page_mon.btn_export.geometry().right(), win.page_mon.btn_toggle.geometry().left())
            win.resize(960, 680)
            _pump(self.qapp, 60)
            self.assertLess(win.page_mon.btn_export.geometry().right(), win.page_mon.btn_toggle.geometry().left())
        finally:
            win.close()

    def test_capacity_dialog_swapped_order_and_validation(self):
        dlg = self.app_mod.CapacityDialog("V2408A")
        try:
            dlg.show()
            dlg._to_input()
            _pump(self.qapp, 120)
            y_typ = dlg.in_typical.mapTo(dlg, dlg.in_typical.rect().topLeft()).y()
            y_rat = dlg.in_rated.mapTo(dlg, dlg.in_rated.rect().topLeft()).y()
            self.assertLess(y_typ, y_rat)

            dlg.in_typical.setText("5500")
            dlg.in_rated.setText("5360")
            self.assertEqual(dlg.values(), (5360.0, 5500.0))

            texts = [w.text() for w in dlg.findChildren(self.app_mod.QLabel)]
            self.assertTrue(any("额定容量" in t and "选填" in t for t in texts))
            self.assertTrue(any("单电芯" in t for t in texts))
            self.assertTrue(any("串联双电芯" in t for t in texts))
            dlg.in_rated.setText("")
            self.assertEqual(dlg.values(), (None, 5500.0))

            # 不勾选单/双电芯不允许进入下一步（保存）
            self.assertEqual(dlg.cell_selector.value(), 0)
            dlg._on_save()
            self.assertNotEqual(dlg.result(), self.app_mod.QDialog.Accepted)
            self.assertIn("电芯类型", dlg.validation.text())

            # 勾选单电芯后可以保存；点击双电芯会切换为 2（单选）
            dlg.cell_selector.single.clicked.emit(1)
            self.assertEqual(dlg.cells(), 1)
            dlg.cell_selector.dual.clicked.emit(2)
            self.assertEqual(dlg.cells(), 2)
            dlg._on_save()
            self.assertEqual(dlg.result(), self.app_mod.QDialog.Accepted)

            # 回填已有容量与电芯选择
            dlg2 = self.app_mod.CapacityDialog("TEST2S", rated=4800, typical=5000, cells=2)
            try:
                self.assertEqual(dlg2.values(), (4800.0, 5000.0))
                self.assertEqual(dlg2.cells(), 2)
                self.assertIn("单电芯", dlg2.ai_prompt)
                self.assertEqual(dlg2.ai_prompt, "帮我查询 TEST2S 的原厂电池规格，典型容量和额定容量分别是多少？电池是单电芯还是双电芯？")
            finally:
                dlg2.close()

            dlg.in_typical.setText("inf")
            dlg.in_rated.setText("-5000")
            self.assertEqual(dlg.values(), (None, None))
        finally:
            dlg.close()

    def test_bug14_bug15_runtime_and_export_safety(self):
        # MonitorWorker instant Event stop
        wk = self.app_mod.MonitorWorker("adb.exe", "FAKE", 5.0, None, None, "")
        wk._stop_event.set()
        t0 = time.perf_counter()
        wk.run()
        self.assertLess((time.perf_counter() - t0) * 1000.0, 25.0)

        # Export filename sanitization + reserved Windows name guard
        stem = self.app_mod._safe_export_stem('OnePlus: 12/Pro*?<>"|')
        self.assertFalse(any(c in stem for c in '\\/:*?"<>|'))
        self.assertEqual(self.app_mod._safe_export_stem("CON"), "_CON")

        # SOH > 105% pauses grading with WARN badge color
        rep_over = copy.deepcopy(self.app_mod.demo_report())
        rep_over.update({"health_typical": 112.0, "is_full": True, "health_grade_allowed": False})
        ctx = self.report._extract_report_ctx(rep_over, "一加 12")
        self.assertEqual(ctx["hcolor"], self.theme.WARN)
        self.assertFalse(ctx["danger"])

        # SameFileError guard + PNG / PDF / Monitor PNG exports
        td = Path(tempfile.mkdtemp(prefix="bs_ult_exp_"))
        orig_h = self.charge.HISTORY_CSV
        try:
            hpath = td / "history.csv"
            hpath.write_text("collected_at,model\n2026-12-08,PJD110\n", encoding="utf-8-sig")
            self.charge.HISTORY_CSV = hpath
            self.report.export_csv(hpath)
            self.assertTrue(hpath.read_text(encoding="utf-8-sig").startswith("collected_at"))

            rep = self.app_mod.demo_report()
            png_out = td / "report.png"
            self.report.export_png(png_out, rep, model_label="一加 12", icon_path=self.ico_path, scale=1.5)
            self.assertGreater(png_out.stat().st_size, 50000)

            pdf_out = td / "report.pdf"
            self.report.export_pdf(pdf_out, rep, [], None, "一加 12")
            from pypdf import PdfReader
            # PySide6 Essentials writes PDFs but does not include the QtPdf reader.
            self.assertEqual(len(PdfReader(pdf_out).pages), 1)

            base_t = datetime(2026, 12, 8, 12, 0, 0)
            dual = [
                ((base_t + timedelta(seconds=i * 2)).strftime("%H:%M:%S"), 15.0 + math.sin(i), 30.0 + i * 0.1, 3.0, 60.0)
                for i in range(20)
            ]
            dual_png = td / "mon_dual.png"
            self.report.export_monitor_png(
                dual_png, dual, model_label="一加 12", model_code="PJD110",
                icon_path=self.ico_path, scale=1.5, edition="Ultra", exe_name="BatteryScope_Ultra.exe",
            )
            im_dual = QImage(str(dual_png))
            self.assertFalse(im_dual.isNull())

            temp_only = [
                ((base_t + timedelta(seconds=i * 2)).strftime("%H:%M:%S"), float("nan"), 31.0 + i * 0.1, None, 60.0)
                for i in range(20)
            ]
            self.assertFalse(self.report.monitor_has_power(temp_only))
            tmp_png = td / "mon_temp.png"
            self.report.export_monitor_png(
                tmp_png, temp_only, model_label="Redmi K80", model_code="24117RK2CC",
                icon_path=self.ico_path, scale=1.5, edition="Ultra", exe_name="BatteryScope_Ultra.exe",
            )
            im_tmp = QImage(str(tmp_png))
            self.assertFalse(im_tmp.isNull())
            self.assertLess(im_tmp.height(), im_dual.height() - 200)
        finally:
            self.charge.HISTORY_CSV = orig_h
            shutil.rmtree(td, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
