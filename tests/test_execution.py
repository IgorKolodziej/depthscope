import unittest

from depthscope.execution import Experiment, walk
from depthscope.feeds import ASSETS, VENUES


class ExecutionTests(unittest.TestCase):
    def test_walk_prices_and_same_time_control(self):
        self.assertAlmostEqual(walk([(100_000, 0.4), (100_050, 0.6)], 1, 10, "buy")["net_usd"],
                               100_130.03)

        class BookStub:
            def levels(self, bid):
                return [(100_000, 1)]

        books = {(venue, asset): (BookStub(), dict(status="valid"))
                 for venue in VENUES for asset in ASSETS}
        experiment = Experiment(1, dict(coinbase=0, kraken=0))
        forecasts = [dict(venue=venue, asset="BTC", direction="buy", variant="single",
                          values={"linear": value}) for venue, value in zip(VENUES, (70, 30))]
        rows = experiment.step(65, books, forecasts, True)
        split = next(row for row in rows if row["asset"] == "BTC" and row["strategy"] == "equal_now")
        self.assertEqual(split["allocation"], {"coinbase": 0.5, "kraken": 0.5})
        rows = experiment.step(125, books, [], False)
        self.assertEqual([row["strategy"] for row in rows], ["equal_delayed", "forecast_delayed"])
        self.assertEqual({row["executed"] for row in rows}, {125})
        self.assertEqual(rows[1]["allocation"], {"coinbase": 0.7, "kraken": 0.3})
