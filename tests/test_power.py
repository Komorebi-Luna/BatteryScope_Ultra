# SPDX-License-Identifier: GPL-3.0-only
from tempfile import NamedTemporaryFile
from unittest import TestCase
from unittest.mock import patch

import charge
from tests.conftest import FakeAdb


class Power(TestCase):
    def test_stop_adb_server_targets_requested_port_only(self):
        with NamedTemporaryFile() as exe:
            with patch.object(charge, "Adb") as adb_cls:
                adb_cls.return_value.run.return_value = (0, "", "")
                self.assertTrue(charge.stop_adb_server(exe.name, 15037))
                adb_cls.assert_called_once_with(exe.name, server_port=15037)
                adb_cls.return_value.run.assert_called_once_with(["kill-server"], timeout=5.0)
            with patch.object(charge, "Adb") as adb_cls:
                adb_cls.return_value.run.return_value = (0, "", "")
                self.assertTrue(charge.stop_adb_server(exe.name))
                adb_cls.assert_called_once_with(exe.name, server_port=None)
                adb_cls.return_value.run.assert_called_once_with(["kill-server"], timeout=5.0)
        with patch.object(charge, "Adb") as adb_cls:
            self.assertFalse(charge.stop_adb_server(r"C:\definitely\missing\adb.exe", 15037))
            adb_cls.assert_not_called()

        class Sock:
            closed = False

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.closed = True
                return False

        with patch.object(charge.socket, "create_connection", return_value=Sock()) as conn:
            self.assertTrue(charge.server_running(5037))
            conn.assert_called_once_with(("127.0.0.1", 5037), timeout=0.12)
        with patch.object(charge.socket, "create_connection", side_effect=OSError):
            self.assertFalse(charge.server_running(5037))

    def test_unitless_vendor_command_without_model_allowlist(self):
        raw = charge.parse_dumpsys_battery(
            "Battery current: 0\nvoltage: 4435\nMax charging current: 2000000")
        for sample, current in [("-291", -.291), ("current_now: -289", -.289),
                                ("-291000", -.291), ("-291 mA", -.291),
                                ("-291 µA", -.000291), ("-.291 ampere", -.291),
                                ("−291 mA", -.291), ("0", 0.)]:
            with self.subTest(sample=sample):
                result = charge.derive({"battery_raw": raw, "battery_cmd": charge._current_command(sample)})
                self.assertAlmostEqual(result["current_a"], current)
                self.assertAlmostEqual(result["power_w"], abs(current)*4.435)
        self.assertIsNone(charge.derive({"battery_raw": raw})["power_w"])

    def test_labels_include_units_in_compact_and_multiline_dumps(self):
        for dump in (
                "current now (mA): -450\nvoltage_now[uV]: 4230000",
                "HealthInfo{batteryCurrentMilliamps: -450, batteryVoltageMillivolts: 4230}",
                "HealthInfo{current_now: -450 milliamps, voltage: 4.23 volts}",
                "currentNowUa: -450000\nvoltage: 4.23 V",
                "current_now: -4.5e5 µA\nvoltage: 4230 mV"):
            with self.subTest(dump=dump):
                result = charge.derive({"battery_raw": charge.parse_dumpsys_battery(dump)})
                self.assertAlmostEqual(result["power_w"], 1.9035)

    def test_sources_and_average(self):
        raw = {"current now": 0, "voltage": 4180}
        result = charge.derive({"battery_raw": raw, "sysfs": {"battery": {"current_now": 1500000}}})
        self.assertAlmostEqual(result["power_w"], 6.27)
        self.assertIn("battery/current_now", result["sources"]["current_a"])
        result = charge.derive({"battery_raw": raw, "properties_raw": {"current average": 200000}})
        self.assertEqual(result["power_w"], 0)
        result = charge.derive({"battery_raw": {"voltage": 4180, "max charging current": 2000000},
                                "battery_cmd": {"average": "220 mA"}})
        self.assertAlmostEqual(result["current_a"], .22)
        self.assertIn("平均电流", result["sources"]["current_a"])

    def test_explicit_values_and_plausible_microamps_outrank_inference(self):
        for sysfs in ({"current_now_ma": "-400", "voltage_now_mv": "4450"},
                      {"current_now": "-400000", "voltage_now": "4450000"}):
            result = charge.derive({"battery_raw": {"current now": 345},
                                    "battery_cmd": charge._current_command("800"),
                                    "sysfs": {"battery": sysfs, "usb": {"voltage_now": 9000000}}})
            self.assertAlmostEqual(result["power_w"], 1.78)
        result = charge.derive({"battery_raw": {"current now": "150 uA", "voltage": "4 V"},
                                "battery_cmd": charge._current_command("150")})
        self.assertAlmostEqual(result["power_w"], .0006)
        self.assertEqual(charge.format_power_w(result["power_w"]), "600 µW")
        self.assertEqual(charge.format_current_a(result["current_a"]), "+150 µA")
        self.assertEqual(charge.format_power_w(.002), "2 mW")

    def test_invalid_reads_are_missing(self):
        for sample in ("-2147483648", "2147483647", "Permission denied", "", "Unknown command: current_now", "1 kA", "2 mV"):
            self.assertEqual(charge._current_command(sample), {})
        result = charge.derive({"battery_raw": {"voltage": 4400, "max charging current": 2000000}})
        self.assertIsNone(result["power_w"])
        self.assertIsNone(charge.derive({"battery_raw": {"voltage": "758 V", "current now": "800 mA"}})["power_w"])

    def test_collect_using_both_transport_serials_and_light_mode(self):
        class MeterAdb(FakeAdb):
            def shell(self, command, *args, **kwargs):
                rc, stdout, stderr = super().shell(command, *args, **kwargs)
                if "__BS_SEC_9F4A2C__CURCMD" in stdout:
                    stdout = stdout.replace("__BS_SEC_9F4A2C__CURCMD\n-120000", "__BS_SEC_9F4A2C__CURCMD\n-460")
                return rc, stdout, stderr
        for serial in ("A1BC33012", "192.168.12.5:33419"):
            adb = MeterAdb(serial=serial)
            adb.bat_text = "level: 73\nstatus: 2\nvoltage: 4200\nBattery current: 0\n"
            adb.props_text = ""
            adb.battery_nodes.pop("current_now", None)
            adb.battery_nodes["voltage_now"] = "4200000"
            for light in (False, True):
                record = charge.collect(adb, light=light)
                # 不再有 PJD110 机型白名单：默认按单电芯，只有用户选择串联双电芯才 ×2
                single = charge.derive(record)
                self.assertAlmostEqual(single["current_a"], -.46)
                self.assertAlmostEqual(single["power_w"], 1.932)
                self.assertEqual(single["series_cells"], 1)
                result = charge.derive(record, cells=2)  # 用户手动勾选：串联双电芯
                self.assertAlmostEqual(result["current_a"], -.46)
                self.assertAlmostEqual(result["power_w"], 1.932 * 2)
                self.assertEqual(result["series_cells"], 2)
                self.assertAlmostEqual(result["power_voltage_v"], 8.4)
                self.assertIn("毫安推定", result["sources"]["current_a"])
                self.assertIn("双电芯", result["sources"]["power_w"])
                # 电芯选择只影响功率，不改变 FCC / SOH / 评级
                for key in ("charge_full_mah", "capacity_source", "health_pct", "health_typical",
                            "health_grade_allowed"):
                    self.assertEqual(single[key], result[key])

    def test_oneplus12_serial_dual_cell_power_only(self):
        rec = {
            "device": {"brand": "OnePlus", "model": "PJD110", "android": "17", "sdk": "37"},
            "battery_raw": {"level": "60", "status": "2", "voltage": "4330",
                            "charge counter": "2980000"},
            "battery_cmd": charge._current_command("-4200"),
            "sysfs": {},
        }
        # 默认单电芯：即使机型是 PJD110 也不算双电芯
        default = charge.derive(rec, 5260, 5400)
        self.assertEqual(default["series_cells"], 1)
        self.assertAlmostEqual(default["power_w"], 4.2 * 4.33)
        rep = charge.derive(rec, 5260, 5400, cells=2)
        self.assertAlmostEqual(rep["current_a"], -4.2)
        self.assertAlmostEqual(rep["voltage_v"], 4.33)
        self.assertEqual(rep["series_cells"], 2)
        self.assertAlmostEqual(rep["power_voltage_v"], 8.66)
        self.assertAlmostEqual(rep["power_w"], 4.2 * 4.33 * 2)
        self.assertIn("双电芯电压（单节 × 2）", rep["sources"]["power_w"])
        self.assertTrue(any("串联双电芯" in n for n in rep["notes"]))
        # 功率修正不改变容量/SOH/评级相关结果（单电芯 vs 双电芯）
        for key in ("charge_full_mah", "capacity_source", "health_pct", "health_typical",
                    "health_grade_allowed"):
            self.assertEqual(rep[key], default[key])
        # 机型代号不再决定是否乘 2
        other = {**rec, "device": {"brand": "OnePlus", "model": "OTHER"}}
        self.assertAlmostEqual(charge.derive(other, 5260, 5400, cells=2)["power_w"], 4.2 * 4.33 * 2)
        # 若 ROM 已上报整包电压（>5.6 V），不重复乘 2
        pack = {**rec, "battery_raw": {**rec["battery_raw"], "voltage": "8660"}}
        rep3 = charge.derive(pack, 5260, 5400, cells=2)
        self.assertEqual(rep3["series_cells"], 1)
        self.assertAlmostEqual(rep3["voltage_v"], 8.66)
        self.assertAlmostEqual(rep3["power_w"], 4.2 * 8.66)

    def test_counter_current_estimator_windowed_and_gated(self):
        est = charge.CounterCurrentEstimator(window=30.0, min_span=12.0)
        counter = 4000.0
        readings = []
        for i in range(21):
            if i and i % 4 == 0:
                counter += 2.4  # 每 8 秒 +2.4 mAh ≈ 1.08 A
            readings.append(est.sample(i * 2.0, counter, charging=True))
        self.assertTrue(all(v is None for v in readings[:6]))
        valid = [v for v in readings[10:] if v is not None]
        self.assertEqual(len(valid), len(readings[10:]))
        self.assertAlmostEqual(readings[-1], 1.08, delta=0.12)
        self.assertGreaterEqual(min(valid), 0.85)
        self.assertLessEqual(max(valid), 1.35)
        # 拔掉电源 / 充电结束即清空，不用旧数据跨段推算
        self.assertIsNone(est.sample(42.0, counter, charging=False))
        self.assertIsNone(est.sample(44.0, counter, charging=True))
        self.assertIsNone(est.sample(46.0, counter + 2.4, charging=True))
        # 电量计保持不动并覆盖完整窗口 → 估算为 0 A，而不是离群值
        flat = charge.CounterCurrentEstimator()
        for i in range(16):
            out = flat.sample(i * 2.0, 4200.0, charging=True)
        self.assertEqual(out, 0.0)
        self.assertIsNone(flat.sample(80.0, 4200.0, charging=True))

    def test_apply_estimated_current_only_for_missing_direct_reading(self):
        rec = {
            "device": {"brand": "vivo", "model": "V2157A"},
            "battery_raw": {"level": "95", "status": "2", "voltage": "4466",
                            "charge counter": "4261624"},
            "sysfs_status": {"battery": "denied", "usb": "denied"},
        }
        rep = charge.derive(rec)
        self.assertIsNone(rep["current_a"])
        self.assertFalse(rep["current_estimated"])
        self.assertTrue(any("系统未向 ADB 开放瞬时电流" in n for n in rep["notes"]))
        charge.apply_estimated_current(rep, 1.02)
        self.assertTrue(rep["current_estimated"])
        self.assertAlmostEqual(rep["current_a"], 1.02)
        self.assertAlmostEqual(rep["power_w"], 1.02 * 4.466)
        self.assertIn("电荷计均流估算", rep["sources"]["current_a"])
        self.assertFalse(any(n.startswith("系统未向 ADB 开放瞬时电流") for n in rep["notes"]))
        self.assertTrue(any("约 30 秒" in n for n in rep["notes"]))
        # 已有直接读数时绝不覆盖
        charge.apply_estimated_current(rep, 2.0)
        self.assertAlmostEqual(rep["current_a"], 1.02)

    def test_estimated_current_and_oplus_vbat_uv_semantics(self):
        # 估算电流分支必须与直接电流共用 power_voltage_v（双电芯不重复乘 2）
        base = {"device": {"brand": "vivo", "model": "V2157A"},
                "battery_raw": {"level": "95", "status": "2", "voltage": "4200",
                                "charge counter": "4261624"},
                "sysfs_status": {"battery": "denied"}}
        single = charge.derive(base, cells=1)
        charge.apply_estimated_current(single, 2.0)
        self.assertAlmostEqual(single["power_w"], 8.4)
        dual = charge.derive(base, cells=2)
        self.assertAlmostEqual(dual["power_voltage_v"], 8.4)
        charge.apply_estimated_current(dual, 2.0)
        self.assertAlmostEqual(dual["power_w"], 16.8)
        self.assertIn("双电芯", dual["sources"]["power_w"])
        pack_rec = {**base, "battery_raw": {**base["battery_raw"], "voltage": "8400"}}
        pack = charge.derive(pack_rec, cells=2)
        charge.apply_estimated_current(pack, 2.0)
        self.assertEqual(pack["series_cells"], 1)
        self.assertAlmostEqual(pack["power_w"], 16.8)
        # 无电压来源时不伪造功率
        no_v = {"device": {"brand": "vivo", "model": "V2157A"},
                "battery_raw": {"level": "95", "status": "2"},
                "sysfs_status": {"battery": "denied"}}
        nv = charge.derive(no_v, cells=2)
        charge.apply_estimated_current(nv, 2.0)
        self.assertIsNone(nv["power_w"])
        self.assertEqual(nv["sources"].get("power_w"), None)
        # 欧加 vbat_uv 是阈值语义，不能作为实时端电压；标准 voltage_now 仍可用
        threshold = charge.derive({"battery_raw": {"level": "80", "status": "2"},
                                   "sysfs": {"oplus_chg": {"vbat_uv": "4125000"}}})
        self.assertIsNone(threshold["voltage_v"])
        self.assertIsNone(threshold["power_w"])
        standard = charge.derive({"battery_raw": {"level": "80", "status": "2"},
                                  "sysfs": {"oplus_chg": {"vbat_uv": "4125000"},
                                            "battery": {"voltage_now": "4200000"}}})
        self.assertAlmostEqual(standard["voltage_v"], 4.2)
        # framework 电压回退
        fw = charge.derive({"battery_raw": {"level": "80", "status": "2", "voltage": "4150"},
                            "sysfs": {"oplus_chg": {"vbat_uv": "4125000"}}})
        self.assertAlmostEqual(fw["voltage_v"], 4.15)
        # 所有有效电压来源缺失
        self.assertIsNone(threshold["voltage_v"])
        self.assertIsNone(charge.derive({"battery_raw": {"level": "80", "status": "2"},
                                         "sysfs": {}})["voltage_v"])

    def test_report_plk110_and_kernel_mA_fallback(self):
        # 一加 15 (PLK110)：Battery current 与 sysfs current_now 均为 mA，且不再依赖机型白名单
        for level, volt, vendor_ma, sysfs_ma, expected in (
                ("100", "4534", "-1009", "-845", -1.009),
                ("55", "4120", "-9175", "-8450", -9.175)):
            rec = {
                "device": {"model": "PLK110", "brand": "OnePlus"},
                "battery_raw": {"level": level, "status": "2", "voltage": volt,
                                "vendor battery current": vendor_ma},
                "sysfs": {"battery": {"current_now": sysfs_ma}},
                "sysfs_status": {"oplus_chg": "readable"},
            }
            rep = charge.derive(rec)
            self.assertAlmostEqual(rep["current_a"], expected)
            self.assertAlmostEqual(rep["power_w"], abs(expected) * (float(volt) / 1000.0), places=3)
            self.assertIn("毫安推定", rep["sources"]["current_a"])
            self.assertIn("厂商电池服务", rep["sources"]["current_a"])

        # 欧加系内核节点兜底：厂商字段缺失时，带 oplus_chg 标记的 current_now 仍按 mA 解释
        oplus = charge.derive({
            "battery_raw": {"level": "60", "status": "2", "voltage": "4400"},
            "sysfs": {"battery": {"current_now": "-845"}},
            "sysfs_status": {"oplus_chg": "readable"},
        })
        self.assertAlmostEqual(oplus["current_a"], -.845)
        self.assertIn("内核节点", oplus["sources"]["current_a"])
        self.assertIn("毫安推定", oplus["sources"]["current_a"])
        # 非欧加系内核节点仍按约定 µA 读取，不误放大
        plain = charge.derive({
            "battery_raw": {"level": "60", "status": "2", "voltage": "4400"},
            "sysfs": {"battery": {"current_now": "-845"}},
            "sysfs_status": {"battery": "readable"},
        })
        self.assertAlmostEqual(plain["current_a"], -.000845)
        self.assertNotIn("毫安推定", plain["sources"]["current_a"])

    def test_report_samsung_explicit_ua_nodes_and_framework_fallback(self):
        raw = charge.parse_dumpsys_battery(
            "level: 81\nstatus: 2\nvoltage: 4232\ncurrent now: 1352\ncurrent avg: 1321\n")
        sysfs = {"battery": {"current_now": "1304", "current_avg": "1321",
                             "batt_current_ua_now": "1271250",
                             "batt_current_ua_avg": "1314062"}}
        # 三星 S7 Edge (SM-G9350)：明确 µA 后缀节点优先于无单位框架/裸节点
        rep = charge.derive({"battery_raw": raw, "sysfs": sysfs,
                             "sysfs_status": {"battery": "readable"}})
        self.assertAlmostEqual(rep["current_a"], 1.27125)
        self.assertIn("batt_current_ua_now", rep["sources"]["current_a"])
        # 即使框架电流字段缺失，明确 µA 的 batt_current_ua_now 仍可读
        raw_no_current = {k: v for k, v in raw.items() if not k.startswith("current")}
        rep2 = charge.derive({"battery_raw": raw_no_current, "sysfs": sysfs,
                              "sysfs_status": {"battery": "readable"}})
        self.assertAlmostEqual(rep2["current_a"], 1.27125)
        # 仅有框架无单位 mA：沿用通用毫安推定
        rep3 = charge.derive({"battery_raw": raw})
        self.assertAlmostEqual(rep3["current_a"], 1.352)
        self.assertIn("毫安推定", rep3["sources"]["current_a"])
        # 对照：标准 AOSP µA 的框架电流仍按 µA（其他单位制不受影响）
        rep4 = charge.derive({"battery_raw": {"level": "81", "status": "2", "voltage": "4232",
                                              "current now": "1352000"}})
        self.assertAlmostEqual(rep4["current_a"], 1.352)
        self.assertNotIn("毫安推定", rep4["sources"]["current_a"])

    def test_coloros_partial_locked_listing_still_reads_nodes(self):
        # ColorOS（如 OPPO R15）: ls 目录对个别节点报 Permission denied 使 ls 返回非零，
        # 但 charge_full / batt_soh 等节点本身可读，不能整目录丢弃。
        parsed, states = charge._parse_batched_sysfs(
            charge._DIR_PREFIX + "battery\n"
            "charge_full=2302\nbatt_soh=824\ncharge_counter=3450000\n"
            + charge._DIR_LOCKED + "\n"
            + charge._DIR_PREFIX + "usb\ncharge_full=__MISSING__\n")
        self.assertEqual(parsed["battery"], {"charge_full": "2302", "batt_soh": "824",
                                             "charge_counter": "3450000"})
        self.assertEqual(states["battery"], "readable")
        self.assertNotIn("usb", parsed)

        class PartialListing(FakeAdb):
            def shell(self, cmd, timeout=25):
                if "/sys/class/power_supply/" in cmd and "ls " in cmd and "for f in" in cmd:
                    return 0, "charge_full=2302\nbatt_soh=824\n" + charge._DIR_LOCKED + "\n", ""
                return super().shell(cmd, timeout)

        values, status = charge.read_sysfs(PartialListing(), "battery")
        self.assertEqual(values, {"charge_full": "2302", "batt_soh": "824"})
        self.assertEqual(status, "readable")

        # 真的全锁目录（vivo 情形）仍报 denied
        class FullyLocked(FakeAdb):
            def shell(self, cmd, timeout=25):
                if "__BS_DIR_LOCKED__" in cmd:
                    return 0, charge._DIR_LOCKED + "\n", ""
                return super().shell(cmd, timeout)

        self.assertEqual(charge.read_sysfs(FullyLocked(), "battery"), ({}, "denied"))

    def test_oppo_r15_fcc_and_vendor_soh_restored(self):
        rec = {
            "device": {"brand": "OPPO", "model": "PACM00", "android": "10", "sdk": "29"},
            "battery_raw": {"level": "100", "status": "2", "voltage": "4362",
                            "charge counter": "3450000", "vendor battery current": "120"},
            "sysfs": {"battery": {"charge_full": "2302", "batt_soh": "824",
                                  "batt_fcc": "2302", "capacity": "100",
                                  "charge_counter": "3450000", "current_now": "-181",
                                  "type": "Battery"}},
            "sysfs_status": {"battery": "readable"},
        }
        rep = charge.derive(rec, 3365, 3450)
        self.assertEqual(rep["capacity_source"], "sysfs")
        self.assertEqual(rep["charge_full_mah"], 2302.0)
        self.assertEqual(rep["health_pct"], 68.4)      # 2302 / 3365
        self.assertEqual(rep["health_typical"], 66.7)  # 2302 / 3450
        self.assertEqual(rep["system_soh"], 82.4)      # batt_soh=824 千分比
        self.assertIn("batt_soh", rep["sources"]["system_soh"])
        self.assertAlmostEqual(rep["current_a"], 0.12)  # 厂商无单位 mA 推定优先于裸内核节点

    def test_locked_sysfs_directory_reported_as_denied(self):
        parsed, states = charge._parse_batched_sysfs(
            charge._DIR_PREFIX + "battery\n" + charge._DIR_LOCKED + "\n"
            + charge._DIR_PREFIX + "usb\ncurrent_now=__DENIED__\nvoltage_now=__MISSING__")
        self.assertEqual(parsed, {})
        self.assertEqual(states["battery"], "denied")
        self.assertEqual(states["usb"], "denied")

        class Locked(FakeAdb):
            def shell(self, cmd, timeout=25):
                if "__BS_DIR_LOCKED__" in cmd:
                    return 0, charge._DIR_LOCKED + "\n", ""
                return super().shell(cmd, timeout)

        self.assertEqual(charge.read_sysfs(Locked(), "battery"), ({}, "denied"))

