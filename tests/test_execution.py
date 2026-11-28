import unittest

from depthscope.execution import walk


class ExecutionTests(unittest.TestCase):
    def test_walk_prices_with_fees(self):
        self.assertAlmostEqual(walk([(100_000, 0.4), (100_050, 0.6)], 1, 10, "buy")["net_usd"],
                               100_130.03)
