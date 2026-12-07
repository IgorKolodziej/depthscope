import pickle
import unittest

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
