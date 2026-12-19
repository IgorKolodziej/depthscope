import pickle
import unittest
from math import log

from depthscope.book import Features
from depthscope.pipeline import calendar_features
from depthscope.feeds import ASSETS, VENUES
from depthscope.model import Forecasts


def sample_frames():
    return {(venue, asset): dict(features={"spread": 1.0}, buy_usd=100.0, sell_usd=500.0)
            for venue in VENUES for asset in ASSETS}


class ForecastTests(unittest.TestCase):
    def test_exact_cadence_and_saved_prediction_scored_before_learn(self):
        model = Forecasts(forest=True)
        for second in range(65, 125):
            predictions, outcomes = model.step(second, sample_frames())
            self.assertEqual(len(predictions), 16 if second % 5 == 0 else 0)
            self.assertFalse(outcomes)
        restored = pickle.loads(pickle.dumps(model))
        predictions, outcomes = restored.step(125, sample_frames())
        self.assertEqual(len(outcomes), 16)
        self.assertEqual({row["issued"] for row in outcomes}, {65})
        buy = next(row for row in outcomes if row["direction"] == "buy")
        self.assertEqual(buy["errors"], {"persistence": 0.0, "ewma": 0.0, "linear": 100.0, "forest": 100.0})
        self.assertGreater(next(row for row in predictions if row["direction"] == "buy")["values"]["linear"], 0)

    def test_combined_features_share_calendar_and_reverse_basis(self):
        frames = sample_frames()
        for (venue, _), frame in frames.items():
            frame["mid"] = 101 if venue == "coinbase" else 100
            frame["features"] = dict.fromkeys(Features.base + Features.changes + Features.dynamics, 1)
            frame["features"].update(calendar_features(65), trade_flow_usd_60s=0)
        model = Forecasts()
        model.step(65, frames)
        for venue, sign in (("coinbase", 1), ("kraken", -1)):
            single = model.pending[venue, "BTC", "buy", "single"][125].features
            both = model.pending[venue, "BTC", "buy", "both"][125].features
            self.assertEqual(len(single) - 1, 23)  # Exclude the intercept.
            self.assertEqual(len(both) - 1, 44)
            self.assertNotIn("basis_bps", single)
            self.assertNotIn("peer_time_sin", both)
            self.assertAlmostEqual(both["basis_bps"], sign * 10000 * log(101 / 100))

    def test_missing_target_is_not_zero_or_training_data(self):
        model = Forecasts()
        model.step(65, sample_frames())
        frames = sample_frames()
        frames[("coinbase", "BTC")]["buy_usd"] = None
        _, outcomes = model.step(125, frames, issue=False)
        buy = next(row for row in outcomes if row["direction"] == "buy" and row["venue"] == "coinbase"
                   and row["asset"] == "BTC")
        self.assertIsNone(buy["actual"])
        self.assertEqual(buy["errors"], {})
