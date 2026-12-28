# SPDX-License-Identifier: GPL-3.0-only
"""Continuous charge estimation using synthetic readings only."""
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
            s.add(reading(i, current_a=-3, system_soh=100, charge_full_mah=5000))
            self.assertIsNone(s.health)
        s.add(reading(120, current_a=-3))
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
