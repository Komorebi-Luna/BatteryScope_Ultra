# SPDX-License-Identifier: GPL-3.0-only
"""V2 regressions use isolated data and synthetic Android service responses."""
import copy
import io
import os
from pathlib import Path
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from tests.conftest import FakeAdb
from tests.test_ui_and_export import HAS_PYSIDE6, _pump
import charge
import windows_runtime as wr


class Readings(unittest.TestCase):
    def setUp(self):
        charge.clear_device_cache()

    def test_old_healthd(self):
        raw = charge.parse_dumpsys_battery(
            "status: 2 health: 2 present: 1\nlevel: 63 voltage: 4123 temp: 29.5\n"
            "current now: -700000 charge counter: 2456000\n")
        r = charge.derive({"properties_raw":raw})
        self.assertEqual([r[k] for k in ("level_pct","temp_c","voltage_v","current_a","status_code")],
                         [63,29.5,4.123,-0.7,2])
        self.assertEqual(r["sources"]["level_pct"], "电池属性")

    def test_health_info(self):
        raw = charge.parse_dumpsys_battery(
            "HealthInfo{batteryLevel: 100, batteryFullChargeUah: 4510000, batteryCycleCount: 128,"
            " batteryVoltageMillivolts: 4150, batteryTemperatureTenthsCelsius: 231, batteryCurrentMicroamps: 0}")
        r = charge.derive({"hal_raw":raw}, typical_override=5000)
        self.assertEqual((r["charge_full_mah"],r["cycles"],r["health_typical"]), (4510,128,90.2))
        self.assertEqual(r["power_w"],0)
        self.assertEqual(r["sources"]["charge_full_mah"], "健康服务")

    def test_only_typical_fill_never_backfills_rated(self):
        rec = {
            "device": {"brand": "Test", "model": "UNKNOWN_NEW_2026"},
            "battery_raw": {"level": "100", "scale": "100", "status": "5"},
            "sysfs": {"battery": {"charge_full": "4400000", "charge_full_design": "5000000", "cycle_count": "120"}},
        }
        # 只填典型容量：不得用设备自报设计值回填额定容量，也不得算额定口径 SOH
        r = charge.derive(rec, None, 5000)
        self.assertIsNone(r["rated_mah"])
        self.assertEqual(r["rated_source"], "")
        self.assertIsNone(r["health_pct"])
        self.assertEqual((r["typical_mah"], r["typical_source"], r["health_typical"]), (5000.0, "本机设置", 88.0))
        self.assertFalse(r["capacity_basis_missing"])
        self.assertEqual(r["design_mah"], 5000.0)
        # 同时填两项时额定容量正常生效
        b = charge.derive(rec, 4800, 5000)
        self.assertEqual((b["rated_mah"], b["rated_source"], b["health_pct"]), (4800.0, "本机设置", 91.7))
        # 不内置机型库：同一机型不填容量也不再有基准，不计算 SOH
        empty = charge.derive({"device": {"model": "PJD110"}, "battery_raw": {"level": "100", "scale": "100", "status": "5"},
                               "sysfs": {"battery": {"charge_full": "4689000"}}})
        self.assertIsNone(empty["rated_mah"])
        self.assertIsNone(empty["typical_mah"])
        self.assertIsNone(empty["health_pct"])
        self.assertIsNone(empty["health_typical"])
        self.assertTrue(empty["capacity_basis_missing"])
        self.assertFalse(hasattr(charge, "KNOWN_CAPACITY"))
        self.assertFalse(hasattr(charge, "KNOWN_MODELS"))
        self.assertFalse(hasattr(charge, "SERIES_CELLS"))

    def test_vendor_asoc_and_explicit_units(self):
        raw = charge.parse_dumpsys_battery(
            "mSavedBatteryAsoc: 94\ncharge counter: 2.6 mAh\ncycle_count: 83\n"
            "temperature: -1.5 °C\nvoltage: 4.23 V\ncurrent_now: -450 mA\nfull charge: 4.68 Ah")
        r = charge.derive({"battery_raw":raw})
        self.assertEqual((r["system_soh"],r["cycles"],r["charge_full_mah"]), (94,83,4680))
        self.assertEqual((r["temp_c"],r["current_a"],r["voltage_v"]), (-1.5,-.45,4.23))

    def test_invalid_sentinel_and_fallback(self):
        r = charge.derive({"battery_raw":{"level":103,"cycle count":"-1"},
                           "properties_raw":{"current now":-2147483648},
                           "sysfs":{"battery":{"cycle_count":"-1","charge_full":"0","capacity":71},
                                    "bms":{"cycle_count":"12","charge_full":4020000,"current_now":"540000"}}})
        self.assertEqual((r["level_pct"],r["cycles"],r["charge_full_mah"],r["current_a"]), (71,12,4020,.54))
        self.assertIsNone(charge._parse_current_cmd_output("Permission denial for uid 2000"))

    def test_no_charger_voltage(self):
        r = charge.derive({"battery_raw":{"voltage":3900},
                           "sysfs":{"usb":{"voltage_now":"9000000","current_now":3000000},
                                    "wireless":{"charge_full":1000000}}})
        self.assertEqual(r["voltage_v"],3.9)
        self.assertIsNone(r["current_a"])
        self.assertIsNone(r["charge_full_mah"])

    def test_kernel_event_and_denied(self):
        parsed,states = charge._parse_batched_sysfs(
            charge._DIR_PREFIX+"battery\ncharge_full=__DENIED__\nPOWER_SUPPLY_CHARGE_FULL=4550000\n"
            "POWER_SUPPLY_SERIAL_NUMBER=private\n"+charge._DIR_PREFIX+"bms\ntype=BMS\ncycle_count=__DENIED__")
        self.assertEqual(parsed["battery"], {"charge_full":"4550000"})
        self.assertEqual(states, {"battery":"partial","bms":"denied"})

    def test_broadcast_when_cycle_sentinel(self):
        adb = FakeAdb(has_cycle_broadcast=True)
        adb.bat_text += "cycle count: -1\n"
        r = charge.derive(charge.collect(adb))
        self.assertEqual((r["cycles"], r["cycles_source"]), (396,"系统广播"))

    def test_partial_and_legacy(self):
        class Legacy(FakeAdb):
            def shell(self, cmd, timeout=25):
                if charge._BATCH_END in cmd:
                    return 0, "partial", ""
                return super().shell(cmd,timeout)
        r = charge.derive(charge.collect(Legacy()), 5260, 5400)
        self.assertEqual(r["health_typical"],86.8)

    def test_simulation_blocks_grade_and_cli_history(self):
        adb = FakeAdb()
        adb.bat_text = "  (UPDATES STOPPED -- use 'reset' to restart)\n" + adb.bat_text
        rec = charge.collect(adb)
        r = charge.derive(rec)
        self.assertTrue(r["simulated"])
        self.assertFalse(r["health_grade_allowed"])
        with patch.object(charge,"find_adb",return_value="adb"), patch.object(charge,"scan_devices",return_value=([{"state":"device","serial":"A"}],"")), patch.object(charge,"collect",return_value=rec), patch.object(charge,"save_history") as save, redirect_stdout(io.StringIO()):
            self.assertEqual(charge.main(["--json"]),0)
            save.assert_not_called()

    def test_disconnected_and_empty(self):
        for result in [(1,"","device offline"),(0,"","")]:
            with patch.object(charge.Adb,"shell",return_value=result):
                with self.assertRaises(RuntimeError):
                    charge.collect(charge.Adb("adb","A"),light=True)

    def test_100_percent_requires_preparation_confirmation(self):
        for status in (2, 5):
            raw = {"status": status, "level": 100}
            record = {"battery_raw": raw, "sysfs": {"battery": {"charge_full": 4320}}}
            ref = charge.derive(record, 5000)
            self.assertEqual(ref["health_pct"], 86.4)
            self.assertFalse(ref["health_grade_allowed"])
            result = charge.derive(record, 5000, test_conditions_confirmed=True)
            self.assertTrue(result["health_grade_allowed"])
            for extra in ({"level": 99}, {"updates stopped": "true"}):
                with self.subTest(status=status, extra=extra):
                    untrusted = {**record, "battery_raw": {**raw, **extra}}
                    self.assertFalse(charge.derive(
                        untrusted, 5000, test_conditions_confirmed=True)["health_grade_allowed"])

    def test_not_full_and_over_105(self):
        for level, fcc in [(65,4200),(100,5550)]:
            r = charge.derive({"battery_raw":{"status":"5","level":level},"sysfs":{"battery":{"charge_full":fcc}}},5000)
            self.assertFalse(r["health_grade_allowed"])

    def test_multi_device_cli(self):
        with patch.object(charge,"find_adb",return_value="adb"), patch.object(charge,"scan_devices",return_value=([{"state":"device","serial":x} for x in "AB"],"")), patch.object(charge,"collect") as collect, redirect_stderr(io.StringIO()):
            self.assertEqual(charge.main([]),1)
            collect.assert_not_called()


class Portability(unittest.TestCase):
    def test_windows_read_only_directory(self):
        with tempfile.TemporaryDirectory() as base:
            src = Path(base) / "旧版"
            dst = Path(base) / "本机用户"
            src.mkdir()
            (dst/"data").mkdir(parents=True)
            (src/"history.csv").write_bytes(b"history")
            (src/"history_devices.json").write_bytes(b'{"version":1,"rows":{}}')
            (src/"config.json").write_bytes(b"old")
            (dst/"data"/"config.json").write_bytes(b"custom")
            with patch.object(wr,"user_root",return_value=dst),patch.object(wr,"_writable",side_effect=[False,True]):
                root, message = wr.data_directory(src)
            self.assertTrue(message)
            self.assertEqual((root/"history.csv").read_bytes(),b"history")
            self.assertEqual((root/"history_devices.json").read_bytes(),b'{"version":1,"rows":{}}')
            self.assertEqual((root/"config.json").read_bytes(),b"custom")

    def test_cache_repair_unicode(self):
        with tempfile.TemporaryDirectory() as base:
            bundle = Path(base) / "带 空格"
            bundle.mkdir()
            for name in wr.ADB_FILES:
                (bundle/name).write_bytes(name.encode())
            adb = wr.stage_adb(bundle,Path(base)/"中文")
            adb.write_bytes(b"truncated")
            self.assertEqual(wr.stage_adb(bundle,Path(base)/"中文").read_bytes(), b"adb.exe")

    def test_authorization_and_old_adb(self):
        with patch.object(charge.Adb,"run",side_effect=[(1,"","unknown option"), (0,"A\tunauthorized\n","")]):
            devices, error = charge.scan_devices("adb")
        self.assertEqual(devices[0]["state"],"unauthorized")
        self.assertIn("允许",error)

    def test_adb_path_encoding(self):
        self.assertEqual(charge._decode_adb("手机".encode()), "手机")
        if os.name == "nt":
            text = "本机 目录"
            encoded = text.encode("mbcs",errors="replace")
            self.assertEqual(charge._decode_adb(encoded), encoded.decode("mbcs"))

    def test_cancel_adb_before_start(self):
        cancel = threading.Event()
        cancel.set()
        with patch("subprocess.Popen") as proc:
            rc,_,msg = charge.Adb("adb","A",cancel).run(["shell"])
            self.assertNotEqual(rc,0)
            self.assertIn("取消",msg)
            proc.assert_not_called()


class HistoryDevices(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="bs_hist_dev_")
        self.td = Path(self._td.name)
        self._orig = charge.HISTORY_CSV
        charge.HISTORY_CSV = self.td / "history.csv"

    def tearDown(self):
        charge.HISTORY_CSV = self._orig
        self._td.cleanup()

    @staticmethod
    def _report(serial, ts, cycles, temp, health, model="PJD110"):
        return {
            "device": {"brand": "OnePlus", "model": model, "serial": serial, "android": "16", "sdk": "36"},
            "collected_at": ts, "level_pct": 100.0, "status_text": "已充满", "temp_c": temp,
            "voltage_v": 4.35, "current_a": 0.0, "power_w": 0.0, "charge_full_mah": 4689.0,
            "design_mah": 5260.0, "capacity_source": "sysfs", "health_pct": 89.1,
            "cycles": cycles, "cycles_source": "系统广播", "rated_mah": 5260.0,
            "typical_mah": 5400.0, "health_typical": health,
        }

    def test_same_model_physical_devices_are_separate_and_schema_stays_20(self):
        charge.save_history(self._report("SERIALAAAAAA", "2026-12-17T10:00:00", 10, 25.0, 95.0))
        charge.save_history(self._report("SERIALBBBBBB", "2026-12-17T10:01:00", 300, 38.0, 78.0))
        self.assertEqual(len(charge.CSV_FIELDS), 20)
        header = (self.td / "history.csv").read_text(encoding="utf-8-sig").splitlines()[0].split(",")
        self.assertEqual(header, charge.CSV_FIELDS)
        rows = charge.load_history()
        self.assertEqual(len(rows), 2)
        self.assertEqual([r["_serial_tail"] for r in rows], ["AAAAAA", "BBBBBB"])
        self.assertNotEqual(rows[0]["_device_id"], rows[1]["_device_id"])
        self.assertEqual(rows[0]["model"], rows[1]["model"])
        sidecar = (self.td / "history_devices.json").read_text(encoding="utf-8")
        self.assertNotIn("SERIALAAAAAA", sidecar)
        self.assertNotIn("SERIALBBBBBB", sidecar)
        self.assertEqual(len(charge.load_history("PJD110")), 2)

    def test_legacy_rows_without_sidecar_are_unmarked(self):
        import csv
        legacy = ["2026-12-01T09:00:00", "OnePlus", "PJD110", "15", "35", 100, "已充满", 27.0,
                  4.3, 0.0, 0.0, 4689, 5260, "sysfs", 89.1, 120, "系统广播", 5260, 5400, 86.8]
        with (self.td / "history.csv").open("w", encoding="utf-8-sig", newline="") as fh:
            w = csv.writer(fh); w.writerow(charge.CSV_FIELDS); w.writerow(legacy)
        charge.save_history(self._report("SERIALCCCCCC", "2026-12-17T10:00:00", 5, 26.0, 96.0))
        rows = charge.load_history()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["_device_id"], "")
        self.assertEqual(rows[0]["_serial_tail"], "")
        self.assertEqual(rows[1]["_serial_tail"], "CCCCCC")
        self.assertTrue(rows[1]["_device_id"])


@unittest.skipUnless(HAS_PYSIDE6,"requires Qt")
class Desktop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app
        from PySide6.QtGui import QFontDatabase
        cls.app = app
        cls.qa = app.QApplication.instance() or app.QApplication([])
        if not QFontDatabase.families() and os.name=="nt":
            for name in ("msyh.ttc","msyhbd.ttc","segoeui.ttf","segoeuib.ttf"):
                QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"])/"Fonts"/name))
        cls.qa.setStyle("Fusion")
        cls.qa.setStyleSheet(app.theme.STYLESHEET)

    def setUp(self):
        self.win = self.app.MainWindow(demo=True)
        self.win.resize(960,680)
        self.win.show()
        _pump(self.qa,50)

    def tearDown(self):
        self.win.close()
        self.win.deleteLater()
        _pump(self.qa,50)

    def test_small_screen_nav(self):
        w = self.win
        self.assertEqual(w.findChild(self.app.QLabel,"VersionBadge").text(),"V4.3.5")
        self.assertEqual(w.dash_scroll.horizontalScrollBar().maximum(),0)
        guide_titles = [label.text() for label in w.page_dash.findChildren(self.app.QLabel)]
        self.assertIn("USB 调试", guide_titles)
        self.assertIn("无线调试", guide_titles)
        self.assertNotIn("测试步骤", guide_titles)
        guide = next(label for label in w.page_dash.findChildren(self.app.QLabel) if label.text() == "USB 调试")
        w.dash_scroll.ensureWidgetVisible(guide)
        _pump(self.qa, 40)
        self.assertTrue(w.dash_scroll.viewport().rect().contains(
            guide.mapTo(w.dash_scroll.viewport(), guide.rect().center())
        ))
        for i in (1,4,5,2,0,4,1,3):
            w.nav.setCurrentRow(i)
            _pump(self.qa,30)
        _pump(self.qa,630)
        self.assertEqual(w.stack.currentIndex(),3)
        self.assertEqual(w.page_hist.table.rowCount(),12)
        self.assertIsNone(w.stack._overlay)
        self.assertEqual(w.nav._pill_y,w.nav._y_for(3))

    def test_cell_choice_mandatory_and_wired_to_monitor_power(self):
        w = self.win
        w.demo = False
        w.serial, w.adb_exe = "FAKE1234", "adb.exe"
        w.devices = [{"state": "device", "serial": "FAKE1234", "model": "PJD110"}]
        w._config = {}
        m = w.page_mon
        self.assertEqual(w.cells_setting(), 0)
        # 未勾选电芯类型时禁止启动实时监控
        with patch.object(w, "edit_capacity") as edit, patch.object(self.app, "MonitorWorker") as mw:
            m.start()
            self.assertTrue(edit.called)
            mw.assert_not_called()
            self.assertIsNone(m.worker)
        # 保存过电芯类型后，MonitorWorker 必须拿到 cells=2 并参与功率换算
        w._config = {"devices": {"PJD110": {"rated": 5260, "typical": 5400, "cells": 2}}}
        with patch.object(self.app, "MonitorWorker") as mw:
            m.start()
            self.assertTrue(mw.called)
            self.assertEqual(mw.call_args.kwargs["cells"], 2)
            m.worker = None
            m.combo_interval.setEnabled(True)
        # 设置页保存也强制要求勾选，并把 cells 写入按机型配置
        saved = {}
        def fake_save(cfg):
            saved.update(copy.deepcopy(cfg))
        w._config = {"devices": {"PJD110": {"rated": 5260, "typical": 5400, "cells": 1}}}
        w.page_set.refresh()
        w.page_set.cell_selector.set_value(0)
        with patch.object(charge, "save_config", side_effect=fake_save), patch.object(w, "refresh"):
            w.save_overrides()
            self.assertEqual(saved, {})
            w.page_set.cell_selector.set_value(2)
            w.save_overrides()
            self.assertEqual(saved["devices"]["PJD110"]["cells"], 2)
        # 只改电芯类型、不改容量时也能正确保存
        w._config = {"devices": {"PJD110": {"rated": 5260, "typical": 5400, "cells": 2}}}
        m.reset_samples()

    def test_measurement_small_screen_and_demo(self):
        w = self.win
        w.resize(880, 540)
        w.nav.setCurrentRow(2, animate=False)
        _pump(self.qa, 60)
        self.assertEqual(w.stack.currentWidget().widget(), w.page_measure)
        self.assertEqual(w.stack.currentWidget().horizontalScrollBar().maximum(), 0)
        self.assertAlmostEqual(w.page_measure.session.health, 86.80825763490928)
        self.assertEqual(w.page_measure.session.quality, "双路吻合")
        self.assertAlmostEqual(w.page_measure.session.disagreement, 3.1)
        self.assertEqual(len(w.page_measure.curve.comparison), 721)
        self.assertFalse(w.page_measure.save.isEnabled())
        with patch.object(charge, "collect") as collect:
            w.page_measure.run_or_stop()
            collect.assert_not_called()
        w.demo = False
        w.exit_demo.hide()
        w.btn_wifi.show()
        w.device_select.show()
        w._clear_results()
        _pump(self.qa, 40)
        self.assertIsNone(w.page_measure.session)
        self.assertLess(w.nav.geometry().bottom(), w.btn_wifi.geometry().top())

    def test_measurement_worker_wireless_and_usb(self):
        from tests.test_measurement import reading
        w, page = self.win, self.win.page_measure
        w.demo = False
        w.adb_exe = "adb.exe"
        w._config = {"devices": {"Test": {"typical": 5000, "cells": 1}}}
        for serial, port in (("TESTUSB123", None), ("192.0.2.4:37812", 15037)):
            w.serial, w.server_port = serial, port
            w.devices = [{"state": "device", "serial": serial, "model": "Test"}]
            page.reset()
            with patch.object(charge, "collect", return_value=reading(0, device=w.devices[0])) as collect, \
                    patch.object(charge, "save_history") as save:
                page.run_or_stop()
                for _ in range(30):
                    _pump(self.qa, 15)
                    if page.session.first:
                        break
                self.assertTrue(page.session.first)
                self.assertFalse(w.device_select.isEnabled())
                self.assertTrue(collect.call_args.kwargs["measurement"])
                self.assertEqual(collect.call_args.args[0].server_port, port)
                self.assertEqual(collect.call_args.args[0].serial, serial)
                w.page_mon.start()
                self.assertIsNone(w.page_mon.worker)
                for i in range(1, 121):
                    page.on_sample(reading(i, device=w.devices[0]))
                self.assertTrue(page.save.isEnabled())
                self.assertIn("90.0%", page.stats[4].text())
                self.assertEqual(page.save.text(), "结束并保存")
                with tempfile.TemporaryDirectory() as tmp, patch.object(charge, "DATA_DIR", Path(tmp)):
                    if port:
                        page.save.click()
                    else:
                        page.run_or_stop()
                    for _ in range(30):
                        _pump(self.qa, 15)
                        if page.worker is None:
                            break
                    self.assertIsNone(page.worker)
                    self.assertEqual(len(charge.measurement_results(page.session)), int(bool(port)))
                    if port:
                        self.assertEqual(page.save.text(), "已保存")
                        self.assertFalse(page.save.isEnabled())
                        self.assertIn("1 次", page.stats[4].text())
                self.assertTrue(w.device_select.isEnabled())
                self.assertEqual(page.session.health, 90)
                save.assert_not_called()

    def test_demo_not_collecting_or_saving(self):
        with patch.object(charge,"save_config") as save,patch.object(charge,"collect") as collect:
            self.win.page_mon.start()
            self.win.save_overrides()
            self.win.refresh()
            collect.assert_not_called()
            save.assert_not_called()

    def test_device_switch_and_disconnect(self):
        w=self.win
        w.demo=False
        with patch.object(w,"refresh"):
            w._on_scanned([{"serial":x,"model":x,"state":"device"} for x in "AB"],"adb")
            self.assertIsNone(w.latest)
            w.select_device(1)
            self.assertEqual(w.serial,"B")
            w._on_scanned([], "adb")
            self.assertFalse(w.serial)
            self.assertEqual(w.home.currentIndex(),0)
            self.assertEqual(len(w.page_mon.samples),0)

    def test_gaps_and_simulated_data(self):
        w=self.win
        self.assertEqual(len(w.page_mon.chart_power._segments([("a",1),("b",None),("c",2)])),2)
        w.demo=False
        rec = charge.collect(FakeAdb())
        rec["battery_raw"]["updates stopped"]="true"
        w.serial=rec["device"]["serial"]
        with patch.object(charge,"save_history") as save,patch.object(charge,"load_history",return_value=[]):
            w._on_collected({"record":rec,"report":charge.derive(rec)})
            save.assert_not_called()
        self.assertIn("模拟",w.page_dash.pill_conn.text())

    def test_stop_monitor_during_adb(self):
        entered = threading.Event()
        def stalled(adb, light):
            entered.set()
            adb.cancel_event.wait(3)
            raise RuntimeError("cancelled")
        w = self.win
        w.demo = False
        w.serial, w.adb_exe = "A", "fake"
        w.devices = [{"state": "device", "serial": "A", "model": "PJD110"}]
        w._config = {"devices": {"PJD110": {"rated": 5260, "typical": 5400, "cells": 1}}}
        m = w.page_mon
        with patch.object(charge, "collect", side_effect=stalled):
            m.start()
            self.assertTrue(entered.wait(1))
            self.assertFalse(m.combo_interval.isEnabled())
            m.stop()
            for _ in range(20):
                _pump(self.qa, 40)
                if m.worker is None:
                    break
            self.assertIsNone(m.worker)
            self.assertTrue(m.combo_interval.isEnabled())
            self.assertEqual(len(m.samples),0)

    def test_overview_refresh_runs_during_live_monitor(self):
        w = self.win
        w.demo = False
        w.adb_exe, w.serial = "adb.exe", "FAKE1234"
        w.devices = [{"state": "device", "serial": "FAKE1234", "model": "PJD110"}]
        w._config = {"devices": {"PJD110": {"rated": 5260, "typical": 5400, "cells": 1}}}
        record = charge.collect(FakeAdb())
        m = w.page_mon
        with patch.object(charge, "collect", return_value=record), \
                patch.object(charge, "save_history"), \
                patch.object(charge, "find_adb", return_value="adb.exe"), \
                patch.object(charge, "scan_devices",
                             return_value=([{"state": "device", "serial": "FAKE1234", "model": "PJD110"}], "")), \
                patch.object(self.app.wireless, "active", return_value=False):
            m.start()
            self.assertTrue(m.worker is not None and m.worker.isRunning())
            for _ in range(40):
                _pump(self.qa, 30)
                if m.samples:
                    break
            self.assertGreaterEqual(len(m.samples), 1)
            worker, before = m.worker, len(m.samples)
            # 实时监控运行期间点击概览「刷新设备」：不提示先停止监控，也不打断监控
            w.scan_devices()
            self.assertTrue(w._scanning)
            for _ in range(120):
                _pump(self.qa, 30)
                if not w._scanning and not w._collecting and w.latest is not None:
                    break
            self.assertFalse(w._scanning)
            self.assertFalse(w._collecting)
            self.assertIsNotNone(w.latest)
            self.assertIs(m.worker, worker)
            self.assertTrue(worker.isRunning())
            self.assertGreaterEqual(len(m.samples), before)
            self.assertNotIn("请先停止实时监控", getattr(w._toast_banner, "_msg", ""))
            # 直接点击「重新采集」同样与实时监控并行
            w.latest = None
            w.refresh()
            for _ in range(80):
                _pump(self.qa, 30)
                if not w._collecting and w.latest is not None:
                    break
            self.assertIsNotNone(w.latest)
            self.assertIs(m.worker, worker)
            self.assertTrue(worker.isRunning())
            m.stop()
            for _ in range(40):
                _pump(self.qa, 30)
                if m.worker is None:
                    break
        self.assertIsNone(m.worker)

    def test_monitor_switch_blocked_and_disconnect_stops_thread(self):
        w = self.win
        w.demo = False
        w.adb_exe, w.serial = "adb.exe", "A"
        w.devices = [{"state": "device", "serial": "A", "model": "PJD110"},
                     {"state": "device", "serial": "B", "model": "PJD110"}]
        w._config = {"devices": {"PJD110": {"rated": 5260, "typical": 5400, "cells": 1}}}
        record = charge.collect(FakeAdb())

        def fake_collect(adb, *args, **kwargs):
            rep = copy.deepcopy(record)
            rep["device"]["serial"] = adb.serial
            return rep

        m = w.page_mon
        with patch.object(charge, "collect", side_effect=fake_collect), patch.object(charge, "save_history"):
            m.start()
            self.assertTrue(m.worker is not None and m.worker.isRunning())
            for _ in range(40):
                _pump(self.qa, 30)
                if m.samples:
                    break
            worker = m.worker
            w.device_select.clear()
            w.device_select.addItem("A", "A")
            w.device_select.addItem("B", "B")
            w.device_select.setCurrentIndex(0)
            # 监控中切换另一台手机仍然禁止
            w.select_device(1)
            self.assertEqual(w.serial, "A")
            self.assertEqual(w.device_select.currentIndex(), 0)
            self.assertIn("实时监控", w._toast_banner._msg)
            # 刷新发现当前手机下线：自动停止监控线程，并切到在线设备
            w._on_scanned([{"state": "device", "serial": "B", "model": "PJD110"}], "adb.exe")
            self.assertEqual(w.serial, "B")
            self.assertIs(m.worker, worker)
            self.assertTrue(worker._stop_event.is_set())
            for _ in range(60):
                _pump(self.qa, 30)
                if m.worker is None:
                    break
            self.assertIsNone(m.worker)
            self.assertEqual(len(m.samples), 0)
            for _ in range(40):
                _pump(self.qa, 30)
                if not w._collecting:
                    break

    def test_reference_guide_and_single_capture_auto_confirm(self):
        w = self.win
        w.demo = False
        w.serial, w.adb_exe = "FAKE1234", "fake"
        w.devices = [{"state": "device", "serial": "FAKE1234", "model": "PJD110"}]
        w._config = {"devices": {"PJD110": {"rated": 5260, "typical": 5400, "cells": 1}}}
        record = charge.collect(FakeAdb())
        with patch.object(charge, "save_history"):
            w._on_collected({"record": record, "report": charge.derive(record, 5260, 5400)})
        page = w.page_dash
        self.assertIn("20–40 分钟", page.warn_text.text())
        self.assertTrue(page.rating._has_value)
        self.assertFalse(page.rating._rated)
        self.assertFalse(hasattr(page, "confirm_charge"))
        with patch.object(self.app, "CollectWorker") as worker:
            w.refresh()
            self.assertTrue(worker.call_args.kwargs["test_conditions_confirmed"])
        w.worker_collect = None
        w._finish_read()
        result = charge.derive(record, 5260, 5400, test_conditions_confirmed=True)
        self.assertTrue(self.app.report_mod._extract_report_ctx(result)["grade_allowed"])
        page.update_report(result)
        self.assertTrue(page.rating._rated)
        self.assertFalse(page.warn.isVisible())
        fields = [w.page_hist.field.itemData(i)[1] for i in range(w.page_hist.field.count())]
        self.assertEqual(fields, ["temp_c", "level_pct", "cycles", "health_soh"])

    def test_notes_always_complete_and_brand_colors(self):
        w = self.win
        page = w.page_dash
        rep = copy.deepcopy(w.latest)
        rep["notes"] = [f"第{i}条完整说明：需要同时核对满充容量来源、循环次数与端电压。" for i in range(1, 7)]
        rep["errors"] = ["读取超时示例：其余可用字段仍保留。"]
        page.update_report(rep)
        _pump(self.qa, 120)
        notes = page.notes
        required = notes.heightForWidth(notes.width())
        self.assertGreaterEqual(notes.height() + 1, required)
        self.assertEqual(notes.text().count("完整说明"), 6)
        self.assertIn("读取超时示例", notes.text())
        self.assertFalse(any(b.text() == "查看读取诊断" for b in page.findChildren(self.app.QPushButton)))
        brand = next(l for l in w.findChildren(self.app.QLabel) if l.text() == "ULTRA")
        self.assertIn("#087456", brand.styleSheet().lower())
        ver = w.findChild(self.app.QLabel, "VersionBadge")
        self.assertIn("#5a46d6", ver.styleSheet().lower())

    def test_gauge_color_thresholds(self):
        w = self.win
        page = w.page_dash
        base_rep = copy.deepcopy(w.latest)
        low = copy.deepcopy(base_rep)
        low.update({"health_typical": None, "health_pct": None, "health_typical_pred": 56.4,
                    "is_full": False, "health_grade_allowed": False, "test_conditions_confirmed": False})
        page.update_report(low)
        _pump(self.qa, 40)
        self.assertTrue(page.gauge._muted)
        self.assertFalse(page.gauge._danger)
        # 未满充时即使数值低于 80 或高于 80，也一律灰色，不进入红/紫。
        for value in (56.4, 90.0):
            pred = copy.deepcopy(low)
            pred["health_typical_pred"] = value
            page.update_report(pred)
            _pump(self.qa, 40)
            self.assertTrue(page.gauge._muted, f"prediction {value}")
            self.assertFalse(page.gauge._danger, f"prediction {value}")
        for value, exp_danger in ((100.0, False), (86.8, False), (80.0, False), (79.9, True), (56.4, True)):
            rep = copy.deepcopy(base_rep)
            rep.update({"health_typical": value, "health_pct": value, "is_full": True,
                        "health_grade_allowed": True, "test_conditions_confirmed": True})
            page.update_report(rep)
            _pump(self.qa, 40)
            self.assertFalse(page.gauge._muted, f"full {value}")
            self.assertEqual(page.gauge._danger, exp_danger, f"SOH {value}")

    def test_unknown_device_auto_prompt_once_and_ai_search(self):
        w = self.win
        w.demo = False
        w.serial = "UNKNOWN01"
        w.adb_exe = "adb.exe"
        w.devices = [{"state": "device", "serial": "UNKNOWN01", "model": "23113RKC6C"}]
        rep = copy.deepcopy(w.latest)
        rep["device"].update({"serial": "UNKNOWN01", "model": "23113RKC6C"})
        rep["capacity_basis_missing"] = True
        rep["simulated"] = False
        w.latest = rep
        w._capacity_auto_prompted.clear()
        with patch.object(self.app.CapacityDialog, "exec", return_value=self.app.QDialog.Rejected) as ex:
            w._schedule_capacity_prompt(rep)
            _pump(self.qa, 520)
            self.assertEqual(ex.call_count, 1)
            w._schedule_capacity_prompt(rep)
            _pump(self.qa, 520)
            self.assertEqual(ex.call_count, 1)  # 同一次连接不重复骚扰
        dlg = self.app.CapacityDialog("23113RKC6C")
        self.assertIn("23113RKC6C", dlg.ai_prompt)
        self.assertNotIn("SERIAL", dlg.ai_prompt.upper())
        self.assertNotIn("PID110", dlg.ai_prompt)
        self.assertIn("双电芯", dlg.ai_prompt)
        self.assertEqual(dlg.ai_prompt, "帮我查询 23113RKC6C 的原厂电池规格，典型容量和额定容量分别是多少？电池是单电芯还是双电芯？")
        self.assertEqual(dlg._ai_btn.text(), "使用千问网页版搜索")
        labels = [lab.text() for lab in dlg.findChildren(self.app.QLabel)]
        self.assertIn("AI 一键查电池规格", labels)
        self.assertTrue(any("千问网页版" in text for text in labels))
        self.assertFalse(any("会自动整理" in text for text in labels))
        self.assertTrue(dlg.copy_hint.isHidden())
        with patch.object(self.app.QDesktopServices, "openUrl", return_value=True) as opened:
            dlg._ai_search()
            opened.assert_called_once()
            target = opened.call_args.args[0]
            self.assertIn("qianwen.com", target.toString())
        self.assertFalse(dlg.copy_hint.isHidden())
        self.assertIn("已复制搜索词", dlg.copy_hint.text())
        self.assertIn("千问网页版", dlg.copy_hint.text())
        self.assertEqual(self.app.QApplication.clipboard().text(), dlg.ai_prompt)
        self.assertIn("已复制", dlg._ai_btn.text())
        # 浏览器打开失败时仍保留已复制提示并给出千问手动地址
        with patch.object(self.app.QDesktopServices, "openUrl", return_value=False), \
             patch.object(self.app.webbrowser, "open", return_value=False):
            dlg._ai_search()
        self.assertFalse(dlg.copy_hint.isHidden())
        self.assertIn("已复制搜索词", dlg.copy_hint.text())
        self.assertIn("www.qianwen.com", dlg.copy_hint.text())
        dlg.close()

    def test_header_has_api_model_full_datetime_and_retest_copy(self):
        w = self.win
        page = w.page_dash
        rep = copy.deepcopy(w.latest)
        rep["collected_at"] = "2026-12-17T11:16:45"
        rep["device"].update({"model": "PJD110", "android": "16", "sdk": "36"})
        page.update_report(rep)
        _pump(self.qa, 40)
        sub = page.subtitle.text()
        self.assertIn("PJD110", sub)
        self.assertIn("Android 16 (API 36)", sub)
        self.assertIn("2026-12-17 11:16:45", sub)
        self.assertIn("充到 100%", self.app.charge.RETEST_GUIDANCE)
        self.assertIn("刚充到 100%", self.app.charge.RETEST_GUIDANCE)
        self.assertIn("误差", self.app.charge.RETEST_GUIDANCE)

    def test_glass_combo_popup_single_select(self):
        w = self.win
        field = w.page_hist.field
        field.showPopup()
        _pump(self.qa, 60)
        popup = field._popup
        self.assertIsNotNone(popup)
        self.assertTrue(popup.testAttribute(self.app.Qt.WA_TranslucentBackground))
        self.assertEqual(popup._count, 4)
        popup._pick(2)
        _pump(self.qa, 50)
        self.assertEqual(field.currentIndex(), 2)
        self.assertIsNone(field._popup)

    def test_monitor_redesign_summary_axes_and_no_temp_chart(self):
        from datetime import datetime as _dt, timedelta as _td
        rm = self.app.report_mod
        charts = self.app.charts
        # 功率纵轴固定 10 W 一格、随峰值扩展不设固定上限
        self.assertEqual(charts.power_ticks([0]), [0.0, 10.0])
        self.assertEqual(charts.power_ticks([29.8]), [0.0, 10.0, 20.0, 30.0])
        self.assertEqual(charts.power_ticks([38.0]), [0.0, 10.0, 20.0, 30.0, 40.0])
        self.assertEqual(charts.power_ticks([125.0]), [float(v) for v in range(0, 131, 10)])
        self.assertEqual(list(charts.SOC_TICKS), [0.0, 20.0, 40.0, 60.0, 80.0, 100.0])

        # 摘要：时段 / 时长 / 电量变化 / 能量变化
        start = _dt(2026, 12, 22, 19, 13, 0)
        end = _dt(2026, 12, 22, 19, 45, 17)
        total = (end - start).total_seconds()
        rows = []
        for i in range(16):
            t = start + _td(seconds=total * i / 15)
            rows.append((t.strftime("%H:%M:%S"), 21.19, 30.0, 4.0, 37.0 + 63.0 * i / 15, t))
        info = rm.monitor_session_summary(rows, 2)
        self.assertEqual(info["range_text"], "2026-12-22 19:13 ~ 19:45")
        self.assertEqual(info["duration_text"], "32m17s")
        self.assertEqual(info["delta_level_text"], "电量 37% → 100%（+63%）")
        self.assertEqual((info["start_level"], info["end_level"]), (37.0, 100.0))
        self.assertEqual(info["energy_text"], "+11.4Wh")
        # 放电方向取负号
        down = [(t, p, tp, cur, lvl, dt) for t, p, tp, cur, lvl, dt in rows]
        down = [(t, p, tp, cur, 100.0 - (lvl - 37.0), dt) for t, p, tp, cur, lvl, dt in rows]
        info_down = rm.monitor_session_summary(down, 2)
        self.assertEqual(info_down["delta_level_text"], "电量 100% → 37%（-63%）")
        self.assertTrue(info_down["energy_text"].startswith("-"))

        # 实时监控页：温度曲线移除，改为电量时间曲线 + 摘要条
        page = self.win.page_mon
        self.assertFalse(hasattr(page, "chart_temp"))
        self.assertTrue(hasattr(page, "chart_soc"))
        fresh = self.app.MonitorPage(self.win)
        self.assertEqual(fresh.combo_interval.currentData(), 1)
        self.assertEqual(fresh._interval, 1)
        fresh.deleteLater()
        page.populate_demo()
        self.assertEqual(page.chart_power._y_ticks, [0.0, 10.0])
        self.assertEqual(page.chart_soc._y_ticks, [0.0, 20.0, 40.0, 60.0, 80.0, 100.0])
        self.assertNotEqual(page.sum_range.text(), "—")
        self.assertIn("m", page.sum_dur.text())
        self.assertIn("电量", page.sum_delta.text())
        self.assertIn("→", page.sum_delta.text())

        # 导出 PNG 同版式（功率高/低仅圆点标记、电量无高低文字）
        import tempfile
        from pathlib import Path
        from PySide6.QtGui import QImage
        with tempfile.TemporaryDirectory(prefix="bs_mon_") as td:
            out = Path(td) / "mon.png"
            rm.export_monitor_png(out, rows, model_label="一加 12", model_code="PJD110",
                                  serial="SERIAL", interval_sec=2, icon_path=None, scale=1.0)
            img = QImage(str(out))
            self.assertFalse(img.isNull())
            self.assertGreater(img.width(), 1000)

    def test_diagnostics_copy_covers_usb_and_wireless(self):
        w = self.win
        w.demo = False
        w.serial = ""
        w.latest = None
        w.scan_error = ""
        page = w.page_diag
        page.refresh()
        self.assertEqual(page.summary.text(), "等待连接")
        self.assertIn("USB", page.reason.text())
        self.assertIn("无线调试", page.reason.text())
        notes = page.notes.text()
        for word in ("USB 调试", "无线调试", "同一 Wi-Fi", "Android 11", "IP:端口"):
            self.assertIn(word, notes)
        w.serial = "SERIALAAAAAA"
        page.refresh()
        self.assertEqual(page.summary.text(), "等待采集")
        self.assertIn("完成一次采集", page.reason.text())
        w.latest = {"simulated": False}
        page.refresh()
        self.assertEqual(page.summary.text(), "已完成采集")
        self.assertIn("USB 调试或无线调试", page.reason.text())

    def test_history_groups_devices_and_health_trend(self):
        w = self.win
        w.demo = False
        w.serial = "SERIALAAAAAA"
        w.latest = {"device": {"serial": "SERIALAAAAAA", "model": "PJD110"}}
        w.adb_exe = "adb.exe"
        orig = self.app.charge.HISTORY_CSV
        with tempfile.TemporaryDirectory(prefix="bs_hist_ui_") as td:
            self.app.charge.HISTORY_CSV = Path(td) / "history.csv"
            try:
                base = HistoryDevices._report("SERIALAAAAAA", "2026-12-17T10:00:00", 10, 25.0, 95.0)
                self.app.charge.save_history(base)
                other = HistoryDevices._report("SERIALBBBBBB", "2026-12-17T10:01:00", 300, 38.0, 78.0)
                self.app.charge.save_history(other)
                page = w.page_hist
                page.refresh()
                _pump(self.qa, 60)
                # 再插入一条没有设备标识的旧格式行：不应出现在设备下拉里
                import csv
                legacy = ["2026-12-01T09:00:00", "OnePlus", "PJD110", "15", "35", 100, "已充满", 27.0,
                          4.3, 0.0, 0.0, 4689, 5260, "sysfs", 89.1, 120, "系统广播", 5260, 5400, 86.8]
                with (Path(td) / "history.csv").open("a", encoding="utf-8-sig", newline="") as fh:
                    csv.writer(fh).writerow(legacy)
                page.refresh()
                _pump(self.qa, 60)
                # 只显示当前连接手机（A）的记录：同型号另一台 B 不出现在下拉里
                self.assertEqual(page.models.count(), 1)
                labels = [page.models.itemText(i) for i in range(page.models.count())]
                self.assertEqual(len(labels), 1)
                self.assertIn("AAAAAA", labels[0])
                self.assertNotIn("BBBBBB", labels[0])
                self.assertFalse(any("未标记" in t for t in labels), labels)
                self.assertTrue(all(r["_serial_tail"] == "AAAAAA" for r in page.rows))
                self.assertEqual([str(r["cycles"]) for r in page.rows], ["10"])
                # 换连接到 B：只显示 B 的历史，且图表/表格只用 B 的数据
                w.serial = "SERIALBBBBBB"
                w.latest = {"device": {"serial": "SERIALBBBBBB", "model": "PJD110"}}
                page.refresh()
                _pump(self.qa, 60)
                self.assertEqual(page.models.count(), 1)
                self.assertIn("BBBBBB", page.models.itemText(0))
                self.assertTrue(all(r["_serial_tail"] == "BBBBBB" for r in page.rows))
                self.assertEqual(page.table.columnCount(), 7)
                self.assertEqual(page.table.item(0, 4).text(), "300")
                self.assertEqual(page.table.item(0, 5).text(), "78%")
                self.assertEqual(page.table.item(0, 6).text(), "置信度高")
                fields = [page.field.itemData(i)[1] for i in range(page.field.count())]
                self.assertEqual(fields, ["temp_c", "level_pct", "cycles", "health_soh"])
                page.field.setCurrentIndex(3)
                _pump(self.qa, 60)
                points = self.app.history_points(page.rows, "health_soh")
                self.assertEqual([p[1] for p in points], [78.0])
                self.assertEqual([p[1] for p in self.app.history_points(
                    [base], "health_soh")], [95.0])
                # 未连接手机：不显示任何历史记录和下拉设备
                w.serial = ""
                w.latest = None
                page.refresh()
                _pump(self.qa, 60)
                self.assertEqual(page.models.count(), 0)
                self.assertTrue(page.models.isHidden())
                self.assertEqual(page.rows, [])
                self.assertEqual(page.table.rowCount(), 0)
                self.assertIn("未连接设备", page.info.text())
            finally:
                self.app.charge.HISTORY_CSV = orig
        # 只有旧格式历史时：不崩、不出现“未标记历史”，页面给出空态提示
        with tempfile.TemporaryDirectory(prefix="bs_hist_legacy_") as td:
            self.app.charge.HISTORY_CSV = Path(td) / "history.csv"
            try:
                import csv
                with (Path(td) / "history.csv").open("w", encoding="utf-8-sig", newline="") as fh:
                    cw = csv.writer(fh); cw.writerow(self.app.charge.CSV_FIELDS); cw.writerow(legacy)
                w.serial = "SERIALAAAAAA"
                w.latest = {"device": {"serial": "SERIALAAAAAA", "model": "PJD110"}}
                page = w.page_hist
                page.refresh()
                _pump(self.qa, 60)
                self.assertEqual(page.models.count(), 0)
                self.assertEqual(page.rows, [])
                self.assertEqual(page.table.rowCount(), 0)
                self.assertIn("暂无设备历史记录", page.info.text())
            finally:
                self.app.charge.HISTORY_CSV = orig

    def test_full_charge_display_threshold(self):
        for value, expected in [(None, False), ("", False), ("99.94", False),
                                ("99.95", True), (100, True)]:
            with self.subTest(value=value):
                self.assertEqual(self.app.history_row_is_full({"level_pct": value}), expected)

    def test_license_dialog_reads_local_documents(self):
        page = self.win.page_set
        dialog = page.license_dialog()
        try:
            menu = dialog.findChild(self.app.QComboBox)
            text = dialog.findChild(self.app.QTextBrowser, "LicenseText")
            self.assertTrue(text.isReadOnly())
            self.assertIn("GPL-3.0-only", text.toPlainText())
            self.assertNotIn("**GPL-3.0-only**", text.toPlainText())
            for name, marker in [("SOURCE_CODE.md", "6.12.1"),
                                 ("LICENSES/LGPL-3.0.txt", "GNU LESSER GENERAL PUBLIC LICENSE")]:
                index = menu.findText(name)
                self.assertGreaterEqual(index, 0)
                menu.setCurrentIndex(index)
                self.assertIn(marker, text.toPlainText())
        finally:
            dialog.close()
            dialog.deleteLater()

    def test_history_marks_not_full_and_excludes_from_curve(self):
        w = self.win
        w.demo = False
        w.serial = "SERIALNOTFULL"
        w.latest = {"device": {"serial": "SERIALNOTFULL", "model": "PJD110"}}
        w.adb_exe = "adb.exe"
        orig = self.app.charge.HISTORY_CSV
        with tempfile.TemporaryDirectory(prefix="bs_hist_nf_") as td:
            self.app.charge.HISTORY_CSV = Path(td) / "history.csv"
            try:
                full = HistoryDevices._report("SERIALNOTFULL", "2026-12-23T10:00:00", 100, 27.0, 88.0)
                self.app.charge.save_history(full)
                partial = HistoryDevices._report("SERIALNOTFULL", "2026-12-23T16:00:00", 101, 30.0, 83.3)
                partial["level_pct"] = 86.0
                partial["status_text"] = "充电中"
                self.app.charge.save_history(partial)
                page = w.page_hist
                page.refresh()
                _pump(self.qa, 60)
                self.assertEqual(page.table.rowCount(), 2)
                # 最新一条为 86% 未满充：状态列标记“未满充”，健康度标“参考”
                self.assertEqual(page.table.item(0, 1).text(), "86%")
                self.assertEqual(page.table.item(0, 5).text(), "83.3%（参考）")
                self.assertEqual(page.table.item(0, 6).text(), "置信度低")
                self.assertEqual(page.table.item(1, 6).text(), "置信度高")
                self.assertTrue(self.app.history_row_is_full(page.rows[0]))
                self.assertFalse(self.app.history_row_is_full(page.rows[1]))
                # 未满充记录不进入任何趋势曲线，只有满充的 88% 一个点
                pts = self.app.history_points(page.rows, "health_soh")
                self.assertEqual([p[1] for p in pts], [88.0])
                self.assertEqual(self.app.history_points(page.rows, "level_pct"), [("12-23", 100.0)])
                # 说明文案与字段提示都写明未满充不参与曲线
                self.assertIn("置信度低", page.info.text())
                self.assertIn("不参与曲线", page.info.text())
                self.assertIn("曲线只纳入满充", page.field.toolTip())
                self.assertIn("置信度低", page.field.toolTip())
            finally:
                self.app.charge.HISTORY_CSV = orig

    def test_exports_latest_layout_and_no_confirmation_wording(self):
        report = self.app.report_mod
        rep = copy.deepcopy(self.app.demo_report())
        rep.pop("demo", None)
        rep["device"] = {"serial": "EXPORT01", "brand": "OnePlus", "model": "PJD110", "android": "16", "sdk": "36"}
        rep["test_conditions_confirmed"] = True
        rep["health_grade_allowed"] = True
        ctx = report._extract_report_ctx(rep, "一加 12")
        self.assertEqual(ctx["status"], "满充 · 良好")
        self.assertEqual(ctx["verdict"], "良好")
        for txt in (ctx["status"], ctx["verdict"], ctx["gauge_sub"], ctx["warn_title"], ctx["warn_body"], ctx["advice"]):
            self.assertNotIn("确认", str(txt))
        # 未满充/未确认的状态文案同样不应再出现“待确认/已确认加充”
        cold = copy.deepcopy(rep)
        cold.update({"test_conditions_confirmed": False, "health_grade_allowed": False})
        c2 = report._extract_report_ctx(cold, "一加 12")
        for txt in (c2["status"], c2["verdict"], c2["gauge_sub"], c2["warn_title"], c2["warn_body"]):
            self.assertNotIn("确认", str(txt))
        with tempfile.TemporaryDirectory(prefix="bs_export_latest_") as td:
            png = Path(td) / "r.png"
            pdf = Path(td) / "r.pdf"
            report.export_png(png, rep, model_label="一加 12", icon_path=self.app.resource_path("assets/app.png"), scale=1.2)
            report.export_pdf(pdf, rep, [], None, "一加 12")
            im = self.app.QImage(str(png))
            self.assertFalse(im.isNull())
            self.assertGreater(png.stat().st_size, 50000)
            from pypdf import PdfReader
            self.assertEqual(len(PdfReader(pdf).pages), 1)
            # 最新版 PDF 与 PNG 使用同一版式比例（不再使用旧六磁贴 A4 模板）
            pg = PdfReader(pdf).pages[0].mediabox
            self.assertAlmostEqual(float(pg.height) / float(pg.width), im.height() / im.width(), delta=0.02)

    def test_export_edge_cases(self):
        report = self.app.report_mod
        self.assertIsNone(report._extract_report_ctx({"health_pct":121,"is_full":True,"health_grade_allowed":True})["rating_pct"])
        with tempfile.TemporaryDirectory() as folder, patch.object(charge,"HISTORY_CSV", Path(folder)/"none.csv"):
            dest=Path(folder)/"导出.csv"
            report.export_csv(dest)
            self.assertEqual(dest.read_text(encoding="utf-8-sig").strip().split(","),charge.CSV_FIELDS)
            path=Path(folder)/"曲线.png"
            report.export_monitor_png(path,[("1",1),("2",None),("3",3),("4",None)],scale=1)
            self.assertFalse(self.app.QImage(str(path)).isNull())
            size = path.stat().st_size
            with self.assertRaises(ValueError):
                report.export_monitor_png(path,[("1", None, float("nan"))])
            self.assertEqual(path.stat().st_size,size)

