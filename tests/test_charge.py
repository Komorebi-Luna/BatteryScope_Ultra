# SPDX-License-Identifier: GPL-3.0-only
"""Comprehensive unit, regression & concurrency tests for BatteryScope Ultra backend."""
from __future__ import annotations

import json
import shutil
import tempfile
import threading
import unittest
from pathlib import Path

from tests.conftest import FakeAdb

import charge


class TestChargeCoreAndFixesUltra(unittest.TestCase):
    def test_public_api_and_invariance(self):
        self.assertEqual(len(charge.CSV_FIELDS), 20)
        # 本版本无内置机型库，全部由用户手动填写容量基准（额定, 典型）
        profiles = [
            ("OnePlus 12 满充良好", {"device": {"brand": "OnePlus", "model": "PJD110"}, "battery_raw": {"level": "100", "scale": "100", "status": "5", "health": "2", "temperature": "274", "voltage": "4352", "charge counter": "4688000"}, "sysfs": {"battery": {"charge_full": "4688900", "charge_full_design": "5260000"}}, "cycle_broadcast": 396}, 5260.0, 5400.0, 86.8, "sysfs"),
            ("小米 14 Pro 优秀", {"device": {"brand": "Xiaomi", "model": "23116PN5BC"}, "battery_raw": {"level": "100", "scale": "100", "status": "5", "temperature": "262", "voltage": "4410"}, "sysfs": {"battery": {"charge_full": "4651000", "charge_full_design": "4760000"}}, "cycle_broadcast": 42}, 4760.0, 4880.0, 95.3, "sysfs"),
            ("荣耀 Magic7 反推", {"device": {"brand": "HONOR", "model": "PTP-AN00"}, "battery_raw": {"level": "100", "scale": "100", "status": "5", "temperature": "280", "voltage": "4390", "charge counter": "5120"}, "sysfs": {}, "cycle_broadcast": 115}, 5550.0, 5650.0, 90.6, "estimated"),
            ("iQOO Neo5 SE 双电芯", {"device": {"brand": "iQOO", "model": "V2157A"}, "battery_raw": {"level": "100", "scale": "100", "status": "5", "temperature": "290", "voltage": "4380"}, "sysfs": {"battery": {"charge_full": "2040000"}}, "cycle_broadcast": 310}, 4380.0, 4500.0, 90.7, "sysfs"),
            ("真我 GT6 Oplus", {"device": {"brand": "realme", "model": "RMX3800"}, "battery_raw": {"level": "100", "scale": "100", "status": "5", "temperature": "275", "voltage": "4400"}, "sysfs": {"oplus_chg": {"battery_fcc": "5420", "battery_soh": "96"}}, "cycle_broadcast": 88}, 5640.0, 5800.0, 93.4, "oplus"),
            ("手动覆盖基准", {"device": {"brand": "vivo", "model": "V2399A"}, "battery_raw": {"level": "100", "scale": "100", "status": "5", "temperature": "268", "voltage": "4360"}, "sysfs": {"battery": {"charge_full": "4810000"}}, "cycle_broadcast": 150}, 5360.0, 5500.0, 87.5, "sysfs"),
        ]
        for name, rec, ro, to, exp_soh, exp_src in profiles:
            with self.subTest(name=name):
                rep = charge.derive(rec, ro, to)
                soh = rep.get("health_typical") if rep.get("health_typical") is not None else rep.get("health_pct")
                self.assertEqual(soh, exp_soh)
                self.assertEqual(rep["capacity_source"], exp_src)

    def test_bug01_getprop_failure_no_unbound_local_error(self):
        charge.clear_device_cache()
        rec = charge.collect(FakeAdb(fail_getprop=True, has_sysfs_soh=False))
        self.assertGreaterEqual(len(rec["errors"]), 1)

    def test_bug02_bug03_sysfs_safety_and_tristate(self):
        adb_bad = FakeAdb()
        vals, st = charge.read_sysfs(adb_bad, "bat; touch /tmp/x")
        self.assertEqual(vals, {})
        self.assertEqual(st, "unreadable")
        self.assertEqual(len(adb_bad.calls), 0)

        _, st_bat = charge.read_sysfs(FakeAdb(), "battery")
        _, st_usb = charge.read_sysfs(FakeAdb(), "psu_usb")
        self.assertEqual(st_bat, "readable")
        self.assertEqual(st_usb, "empty")

    def test_bug04_daemon_banner_filtered(self):
        out = (
            "* daemon not running; starting now at tcp:5037\n"
            "* daemon started successfully\n"
            "List of devices attached\n"
            "ABC12345\tdevice product:op model:PJD110 transport_id:1\n"
        )
        devs = charge._parse_adb_devices_output(out)
        self.assertEqual(len(devs), 1)
        self.assertEqual(devs[0]["serial"], "ABC12345")
        self.assertEqual(devs[0]["model"], "PJD110")

    def test_bug05_bug06_config_and_number_sanitization(self):
        td = Path(tempfile.mkdtemp(prefix="bs_u_cfg_"))
        orig_cfg, orig_data = charge.CONFIG_JSON, charge.DATA_DIR
        try:
            charge.DATA_DIR = td
            charge.CONFIG_JSON = td / "config.json"
            charge.CONFIG_JSON.write_text("[]", encoding="utf-8")
            self.assertEqual(charge.load_config(), {})
            cfg_null = {"devices": None}
            charge.update_device_config(cfg_null, "PJD110", rated=5200)
            self.assertEqual(charge.device_config(cfg_null, "PJD110")["rated"], 5200)
        finally:
            charge.CONFIG_JSON, charge.DATA_DIR = orig_cfg, orig_data
            shutil.rmtree(td, ignore_errors=True)

        self.assertIsNone(charge.to_number("nan"))
        self.assertIsNone(charge.to_number("inf"))
        self.assertIsNone(charge.to_number(True, int))
        rep = charge.derive(
            {
                "device": {"brand": "OnePlus", "model": "PJD110"},
                "battery_raw": {"level": "100", "scale": "-100", "status": "5"},
                "sysfs": {"battery": {"charge_full": "4689000"}},
            },
            design_override=-5000,
            typical_override=5400,
        )
        self.assertIsNone(rep["health_pct"])
        self.assertEqual(rep["health_typical"], 86.8)
        self.assertEqual(rep["level_pct"], 100.0)

    def test_bug07_to_bug12_derive_and_probes(self):
        # BUG-07
        r_new = charge.derive({
            "device": {"brand": "OnePlus", "model": "PJD110"},
            "battery_raw": {"level": "100", "scale": "100", "status": "5"},
            "sysfs": {"battery": {"charge_full": "5260000", "charge_full_design": "5260000", "cycle_count": "0"}},
        })
        self.assertEqual(r_new["capacity_source"], "sysfs")

        r_vivo = charge.derive(
            {
                "device": {"brand": "vivo", "model": "V2409A"},
                "battery_raw": {"level": "100", "scale": "100", "status": "5"},
                "sysfs": {"battery": {"charge_full": "2400000", "cycle_count": "120"}},
            },
            design_override=5300,
            typical_override=5500,
        )
        self.assertEqual(r_vivo["charge_full_mah"], 4800.0)

        # BUG-08
        r_neg_c = charge.derive({
            "device": {"brand": "OnePlus", "model": "PJD110"},
            "battery_raw": {"level": "100", "scale": "100", "status": "5", "cycle count": "-1"},
            "sysfs": {"battery": {"cycle_count": "210"}},
        })
        self.assertEqual(r_neg_c["cycles"], 210)
        self.assertEqual(r_neg_c["cycles_source"], "内核节点")

        # BUG-09
        r_edge = charge.derive({
            "device": {"brand": "OnePlus", "model": "PJD110"},
            "battery_raw": {"level": "80", "scale": "100", "status": "3", "voltage": "4125"},
            "sysfs": {"battery": {"batt_soh": "102", "temp": "-5000"}},
        })
        self.assertEqual(r_edge["system_soh"], 102.0)
        self.assertEqual(r_edge["temp_c"], -5.0)
        self.assertEqual(r_edge["voltage_v"], 4.125)

        # BUG-10
        soh_res = charge.probe_system_soh(FakeAdb(vendor_soh_after_enum=True), {}, {})
        self.assertEqual(soh_res.get("value"), 94.0)

        # BUG-12: trusted basis for prediction + isolated container copies
        raw = {
            "device": {"brand": "Test", "model": "UNKNOWN_X"},
            "battery_raw": {"level": "60", "scale": "100", "status": "3", "charge counter": "3000000"},
            "sysfs": {"battery": {"charge_full": "2800000", "charge_full_design": "5000000"}},
            "errors": ["e1"],
        }
        r_ul = charge.derive(raw)
        self.assertIsNone(r_ul["health_pct_pred"])
        r_ul["errors"].append("mut")
        self.assertEqual(len(raw["errors"]), 1)

    def test_bug13_and_concurrent_history_and_batch_perf(self):
        self.assertEqual(charge._slug_filename("CON"), "_CON")

        td = Path(tempfile.mkdtemp(prefix="bs_u_conc_"))
        orig_hist, orig_snap, orig_data = charge.HISTORY_CSV, charge.SNAP_DIR, charge.DATA_DIR
        try:
            charge.DATA_DIR = td
            charge.SNAP_DIR = td / "snaps"
            charge.HISTORY_CSV = td / "concurrent.csv"
            snap = {"device": {"model": "PJD110"}, "collected_at": "2026-12-08T12:00:00", "bad_nan": float("nan")}
            p1 = charge.save_snapshot(snap)
            p2 = charge.save_snapshot(snap)
            self.assertNotEqual(p1.name, p2.name)
            self.assertIsNone(json.loads(p1.read_text(encoding="utf-8"))["bad_nan"])

            errs: list[str] = []

            def worker(wid: int):
                try:
                    for j in range(5):
                        charge.save_history({
                            "device": {"brand": "OnePlus", "model": "PJD110", "android": "16", "sdk": "36"},
                            "collected_at": f"2026-12-08T12:{wid:02d}:{j:02d}",
                            "level_pct": 100.0,
                            "status_text": "已充满",
                            "charge_full_mah": 4689.0,
                            "health_pct": 89.1,
                            "health_typical": 86.8,
                            "cycles": 396,
                        })
                except Exception as exc:
                    errs.append(repr(exc))

            ths = [threading.Thread(target=worker, args=(w,)) for w in range(6)]
            for t in ths:
                t.start()
            for t in ths:
                t.join()
            self.assertEqual(errs, [])
            self.assertEqual(len(charge.load_history()), 30)
        finally:
            charge.HISTORY_CSV, charge.SNAP_DIR, charge.DATA_DIR = orig_hist, orig_snap, orig_data
            shutil.rmtree(td, ignore_errors=True)

        # Batch ADB reduction + broadcast 0-match single call
        charge.clear_device_cache()
        adb_full = FakeAdb(has_cycle_broadcast=False, has_sysfs_soh=False, has_charge_full=False, extra_dirs=6)
        charge.collect(adb_full, light=False)
        self.assertLessEqual(len(adb_full.calls), 5)

        adb_light = FakeAdb(extra_dirs=6)
        charge.collect(adb_light, light=True)
        self.assertEqual(len(adb_light.calls), 1)


if __name__ == "__main__":
    unittest.main()
