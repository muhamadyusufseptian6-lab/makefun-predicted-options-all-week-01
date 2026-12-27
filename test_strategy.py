"""Offline tests: signal, OCC naming, spread plan caps, day lock, MPPM."""
import math
import unittest

from strategy import (Signal, day_lock, mppm10, occ_symbol, plan_spreads,
                      trend_signal)


class TestStrategy(unittest.TestCase):
    def test_occ_symbol(self):
        self.assertEqual(occ_symbol("SPY", "2027-01-08", "put", 720),
                         "SPY270108P00720000")
        self.assertEqual(occ_symbol("IWM", "2027-01-15", "call", 247.5),
                         "IWM270115C00247500")

    def test_trend_signal_uptrend(self):
        closes = [100.0 * (1.004 ** i) for i in range(80)]
        sig = trend_signal("SPY", closes)
        self.assertIsNotNone(sig)
        self.assertGreater(sig.score, 0.5)

    def test_trend_signal_short_history(self):
        self.assertIsNone(trend_signal("SPY", [100.0] * 10))

    def test_plan_spreads_put_credit_and_caps(self):
        signals = {"SPY": Signal("SPY", 0.3, 740.0, 0.013),
                   "QQQ": Signal("QQQ", 0.3, 680.0, 0.018),
                   "IWM": Signal("IWM", 0.1, 268.0, 0.012)}
        plans = plan_spreads(signals, 100_000.0)
        self.assertEqual(len(plans), 3)
        self.assertTrue(all(p.kind == "put" for p in plans))
        self.assertTrue(all(p.short_strike > p.long_strike for p in plans))
        self.assertLessEqual(sum(p.est_max_loss for p in plans), 5_500.0)
        iwm = [p for p in plans if p.underlying == "IWM"][0]
        self.assertEqual(iwm.contracts, 2)

    def test_plan_spreads_flips_in_downtrend(self):
        signals = {"SPY": Signal("SPY", -0.6, 700.0, 0.02),
                   "QQQ": Signal("QQQ", -0.6, 640.0, 0.025),
                   "IWM": Signal("IWM", -0.5, 250.0, 0.02)}
        plans = plan_spreads(signals, 100_000.0)
        self.assertTrue(plans and all(p.kind == "call" for p in plans))
        self.assertTrue(all(p.short_strike < p.long_strike for p in plans))

    def test_day_lock(self):
        self.assertEqual(day_lock(0.006, 0.006), "bank")
        self.assertEqual(day_lock(-0.007, 0.0), "stop")
        self.assertEqual(day_lock(0.002, 0.009), "giveback")
        self.assertIsNone(day_lock(0.001, 0.002))

    def test_mppm10_flat_is_zero(self):
        self.assertAlmostEqual(mppm10([0.0] * 5), 0.0)

    def test_mppm10_punishes_variance(self):
        steady = mppm10([0.002] * 5)
        wild = mppm10([0.02, -0.016, 0.02, -0.016, 0.002])
        self.assertGreater(steady, 0)
        self.assertLess(wild, steady)
        self.assertTrue(math.isfinite(wild))


if __name__ == "__main__":
    unittest.main()
