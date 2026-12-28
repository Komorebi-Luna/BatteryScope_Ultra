# SPDX-License-Identifier: GPL-3.0-only
"""Continuous charge estimation using synthetic readings only."""
import csv
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import charge
from tests.conftest import FakeAdb


def reading(i, **changes):
    # 900 mAh in 30 min at 1.8 A, 20 percentage points on a 4500 mAh battery.
    return {"level_pct": 20 + i // 6, "ts": i * 15, "status_code": 2,
            "charge_counter_mah": 900 + i * 7.5, **changes}


class Measurement(TestCase):
    def test_old_android_without_health_or_full_charge(self):
        adb = FakeAdb("TESTUSB13", has_charge_full=False)
        adb.getprop_text = "[ro.product.model]: [Test]\n[ro.build.version.release]: [10]"
        adb.bat_text = "level: 60\nscale: 200\nstatus: 2\nCharge counter: 1350123"
        with patch.object(charge, "derive", side_effect=AssertionError), patch.object(charge, "save_history") as save:
            sample = charge.collect(adb, measurement=True)
            save.assert_not_called()
        self.assertAlmostEqual(sample["charge_counter_mah"], 1350.123)
        self.assertEqual(sample["level_pct"], 30)
        self.assertNotIn("system_soh", sample)
        self.assertEqual(len(adb.calls), 1)
        self.assertNotIn("batterystats", adb.calls[0])

    def test_counter_and_thresholds(self):
        s = charge.ChargeSession(5000)
        for i in range(120):
            s.add(reading(i, current_a=-1.8, system_soh=100, charge_full_mah=5000))
            self.assertIsNone(s.health)
        s.add(reading(120, current_a=-1.8))
        self.assertEqual((s.net, s.capacity, s.health), (900, 4500, 90))
        self.assertEqual(s.curve()[-1], (1800, 900))
        fast = charge.ChargeSession(5000)
        for i in range(121):
            fast.add(reading(i, ts=i * .5))
        self.assertIsNone(fast.health)

    def test_signed_current_and_counter_fallback(self):
        for amps in (-1.8, 1.8):
            for mode in ("missing", "stuck", "reset", "mirrored"):
                with self.subTest(amps=amps, mode=mode):
                    s = charge.ChargeSession(5000)
                    for i in range(121):
                        counter = {"missing": None, "stuck": 900, "reset": 900+i*7.5 if i < 80 else 30,
                                   "mirrored": (20+i//6)*50}[mode]
                        s.add(reading(i, current_a=amps, charge_counter_mah=counter))
                    self.assertEqual(s.method, "电流积分")
                    self.assertAlmostEqual(s.health, 90)
                    self.assertAlmostEqual(s.curve()[-1][1], s.net)

    def test_irregular_intervals_and_reverse_current(self):
        s = charge.ChargeSession(5000)
        for t, amps in ((0, 2), (9, 1), (12, -1), (15, -1)):
            s.add(reading(0, ts=t, current_a=amps, charge_counter_mah=None))
        self.assertAlmostEqual(s.net, (9*1.5 - 3)/3.6)

    def test_no_false_estimate(self):
        for basis in (0, None, float("nan"), 100001):
            with self.assertRaises(ValueError):
                charge.ChargeSession(basis)
        for kwargs in ({"charge_counter_mah": None}, {"level_pct": 85}, {"status_code": 3},
                       {"simulated": True}, {"charge_counter_mah": None, "current_a": 1, "current_estimated": True}):
            s = charge.ChargeSession(5000)
            s.add(reading(0, **kwargs))
            self.assertTrue(s.stop_reason)
            self.assertIsNone(s.health)
        for multiplier in (0, 1, 2):
            s = charge.ChargeSession(5000)
            for i in range(121):
                s.add(reading(i, charge_counter_mah=900 + multiplier*(i//6)*50))
            self.assertIsNone(s.health)
            self.assertTrue(s.warning)

    def test_discontinuities_end_session_without_bridging(self):
        for invalid in ({"ts": 0}, {"ts": 90}, {"level_pct": 19}, {"level_pct": 40},
                        {"charge_counter_mah": 200}, {"charge_counter_mah": 5000},
                        {"sources": {"charge_counter_mah": "other"}}, {"device": {"serial": "TESTUSB2"}},
                        {"status_code": 4}, {"simulated": True}):
            s = charge.ChargeSession(5000)
            s.add(reading(0))
            s.add(reading(1, **invalid))
            s.add(reading(2))
            self.assertTrue(s.stop_reason)
            self.assertEqual(s.net, 0)
            self.assertIsNone(s.health)

    def test_dual_cell_explicit_factor_and_full_stop(self):
        s = charge.ChargeSession(5000, factor=2)
        for i in range(121):
            s.add(reading(i, level_pct=80+i//6, charge_counter_mah=1800+i*3.75,
                          status_code=5 if i == 120 else 2))
        self.assertTrue(s.complete)
        self.assertAlmostEqual(s.health, 90)
        self.assertEqual(s.curve()[-1][1], 900)


    def test_disagreement_blocks_estimate_even_with_good_counter(self):
        s = charge.ChargeSession(5000)
        for i in range(121):
            s.add(reading(i, current_a=-3, system_soh=100, charge_full_mah=5000))
        self.assertEqual(s.counter_net, 900)
        self.assertEqual(s.current_net, 1500)
        self.assertEqual(s.disagreement, 40)
        self.assertEqual(s.quality, "需复测")
        self.assertIsNone(s.health)
        self.assertIsNone(s.capacity)

    def test_endpoints_inside_soc_buckets_do_not_shift_estimate(self):
        # Start just before 21%, finish right after 41%. Endpoint ratio alone is biased.
        s = charge.ChargeSession(5000)
        for i in range(5, 247):
            s.add(reading(i))
        self.assertEqual(s.gain, 41)
        self.assertGreater(abs(s.net*100/s.gain - 4500), 75)
        self.assertAlmostEqual(s.capacity, 4500)
        self.assertEqual(s.spread, 0)
        self.assertTrue(s.eligible)
        self.assertGreater(s.fit_count, 10)

    def test_inconsistent_subintervals_hidden_despite_plausible_endpoints(self):
        s = charge.ChargeSession(5000)
        for i in range(241):
            delta = min(i, 120)*3 + max(i-120, 0)*12
            s.add(reading(i, charge_counter_mah=900+delta))
        self.assertEqual(s.net*100/s.gain, 4500)
        self.assertGreater(s.spread, 20)
        self.assertIsNone(s.health)

    def test_first_wrong_sign_and_reverse_load(self):
        s = charge.ChargeSession(5000)
        for i in range(121):
            s.add(reading(i, current_a=1.8 if i == 0 else -1.8, charge_counter_mah=None))
        self.assertAlmostEqual(s.net, 892.5)
        self.assertAlmostEqual(s.health, 90)
        self.assertEqual(s.net, s.curve()[-1][1])
        for i in range(121, 361):
            s.add(reading(i, current_a=1.8 if i%2 else -1.8, charge_counter_mah=None))
        self.assertIsNone(s.health)

    def test_safety_targets_and_short_recordings(self):
        for goal in (80, 90, 100):
            s = charge.ChargeSession(5000, target=goal)
            for i in range(241):
                s.add(reading(i, level_pct=goal-40+i//6))
            self.assertTrue(s.complete)
            self.assertEqual(s.last["level_pct"], goal)
            self.assertEqual(s.count, 241)
            self.assertTrue(s.eligible)
            s.add(reading(241))
            self.assertEqual(s.count, 241)
        s = charge.ChargeSession(5000, target=80)
        s.add(reading(0, level_pct=65))
        self.assertTrue(s.stop_reason)
        self.assertEqual(s.count, 0)
        sparse = charge.ChargeSession(5000)
        for i in range(21):
            sparse.add(reading(i, level_pct=20+i, charge_counter_mah=None, current_a=10.8))
        self.assertIsNone(sparse.health)

    def test_thermal_warning_and_stop(self):
        s = charge.ChargeSession(5000)
        for i in range(241):
            s.add(reading(i, temp_c=40 if i==90 else 35))
        self.assertEqual(s.quality, "仅供参考")
        self.assertEqual(s.peak_temp, 40)
        self.assertFalse(s.eligible)
        s.add(reading(241, temp_c=45.5))
        self.assertIsNone(s.health)
        self.assertEqual(s.peak_temp, 45.5)
        self.assertTrue(s.stop_reason)
        self.assertFalse(s.complete)
        sample = charge.charge_sample({"battery_raw": {"temperature": "395"}}, 0)
        self.assertEqual(sample["temp_c"], 39.5)

    def test_counter_freezes_partway_through_run(self):
        s = charge.ChargeSession(5000)
        for i in range(241):
            s.add(reading(i, charge_counter_mah=900+7.5*min(i, 180), current_a=1.8))
        self.assertEqual(s.method, "电流积分")
        self.assertEqual(s.net, 1800)
        self.assertEqual(s.health, 90)
        self.assertFalse(s.eligible)  # 15-second gaps under current integration

    def test_csv_contains_original_samples_and_no_identifiers(self):
        s = charge.ChargeSession(5000)
        for i in range(1601):
            s.add(reading(i, ts=3*i, level_pct=20+i//40, charge_counter_mah=900+i*1.125,
                          device={"serial":"TESTUSBSECRET", "model":"TESTMODEL"}))
        self.assertLess(len(s.curve()), s.count)
        with TemporaryDirectory() as tmp:
            dest = Path(tmp)/"result.csv"
            s.export_csv(dest, demo=True)
            text = dest.read_text(encoding="utf-8-sig")
            self.assertNotIn("TESTUSBSECRET", text)
            self.assertNotIn("TESTMODEL", text)
            rows = list(csv.DictReader(text.splitlines()))
            self.assertEqual(len(rows), s.count)
            self.assertEqual(rows[-1]["数据类型"], "演示")
            self.assertEqual(float(rows[-1]["本轮估算健康度_pct"]), 90)
            with patch.object(charge, "HISTORY_CSV", dest), self.assertRaises(ValueError):
                s.export_csv(dest)

    def test_repeat_summary_opt_in_isolated_deduplicated_and_bounded(self):
        def run(serial="TESTUSBSECRET", **options):
            s = charge.ChargeSession(5000, **options)
            for i in range(241):
                s.add(reading(i, device={"serial":serial, "model":"TESTMODEL"}))
            return s
        with TemporaryDirectory() as tmp, patch.object(charge, "DATA_DIR", Path(tmp)):
            first = run()
            self.assertFalse(charge.measurement_results(first))
            self.assertFalse(list(Path(tmp).iterdir()))
            for _ in range(2):
                self.assertEqual(len(charge.measurement_results(first, save=True)), 1)
            self.assertFalse(charge.measurement_results(run("TESTUSBOTHER")))
            self.assertFalse(charge.measurement_results(run(basis_kind="额定")))
            self.assertFalse(charge.measurement_results(run(factor=2)))
            for _ in range(5):
                rows = charge.measurement_results(run(), save=True)
            self.assertEqual(len(rows), 5)
            self.assertNotIn(first.run_id, [r["id"] for r in rows])
            path, = Path(tmp).rglob("*.json")
            self.assertNotIn("TESTUSBSECRET", path.read_text())
            path.write_text("broken")
            with self.assertRaises(ValueError):
                charge.measurement_results(first, save=True)
            self.assertEqual(path.read_text(), "broken")
