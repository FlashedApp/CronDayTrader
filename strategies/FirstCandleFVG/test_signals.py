import unittest
import pandas as pd
from signals import find_first_candle_setup


class FirstCandleSignalTests(unittest.TestCase):
    def frame(self, rows):
        frame = pd.DataFrame(rows, columns=["open", "high", "low", "close"])
        return frame

    def test_bullish_break_retest_engulfing_returns_three_risk_target(self):
        bars = self.frame([
            (100, 101, 99.5, 100.5), (100.5, 101.5, 100, 101),
            (101.2, 102, 101.2, 101.8), (102, 103, 102, 102.8),
            (102.5, 103.5, 102.4, 103.2), (103.1, 103.2, 101.8, 102.7),
            (102.4, 103.8, 102.3, 103.7),
        ])
        setup = find_first_candle_setup(bars, 102.0, 99.0, tick_size=0.01)
        self.assertIsNotNone(setup)
        side, entry, stop, target, _ = setup
        self.assertEqual(side, "buy")
        self.assertAlmostEqual(target - entry, 3 * (entry - stop))

    def test_no_break_means_no_setup(self):
        bars = self.frame([(100, 101, 99, 100.5)] * 8)
        self.assertIsNone(find_first_candle_setup(bars, 102, 98))

    def test_no_retest_or_engulfing_means_no_setup(self):
        bars = self.frame([
            (100, 101, 99.5, 100.5), (100.5, 101.5, 100, 101),
            (101.2, 102, 101.2, 101.8), (102, 103, 102, 102.8),
            (102.5, 103.5, 102.4, 103.2), (103.4, 104, 103.3, 103.8),
            (103.5, 104.2, 103.4, 104.0),
        ])
        self.assertIsNone(find_first_candle_setup(bars, 102, 99))


if __name__ == "__main__":
    unittest.main()
