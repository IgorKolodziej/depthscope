"""Chronological prediction and delayed scoring."""

from collections import defaultdict
from dataclasses import dataclass
from math import expm1, log, log1p

from .pipeline import CALENDAR

HORIZON = 60
CADENCE = 5
DIRECTIONS = ("buy", "sell")


class Linear:
    """Learn a correction to the EWMA available when the forecast was issued."""

    def __init__(self):
        from river import linear_model, optim, preprocessing

        self.scaler = preprocessing.StandardScaler()
        self.regressor = linear_model.LinearRegression(loss=optim.losses.Huber(epsilon=0.2), l2=0.001)

    def __setstate__(self, state):
        if "weights" in state:
            # Legacy weights predicted absolute log depth and cannot initialize residuals.
            self.__init__()
        else:
            self.__dict__.update(state)

    def scale(self, features):
        # River fits its own intercept. Keep the original features intact for the forest.
        inputs = {k: v for k, v in features.items() if k != "bias"}
        self.scaler.learn_one(inputs)
        return self.scaler.transform_one(inputs)

    def predict_one(self, scaled, baseline):
        correction = self.regressor.predict_one(scaled)
        if correction == 0:
            return baseline
        return expm1(min(40, max(0, log1p(baseline) + correction)))

    def learn_one(self, scaled, baseline, target):
        self.regressor.learn_one(scaled, log1p(target) - log1p(baseline))


@dataclass
class Example:
    issued: int
    features: dict
    predictions: dict
    linear_features: dict | None = None  # Absent in pre-River checkpoints.


def river_model():
    from river import forest

    return forest.ARFRegressor(seed=42)


class Forecasts:
    def __init__(self, forest=False):
        self.pending = defaultdict(dict)
        self.models = defaultdict(Linear)
        self.ewma = {}
        self.forest_models = None
        if forest:
            self.forest_models = defaultdict(river_model)

    def step(self, second, frames, issue=True):
        predictions, outcomes = [], []
        for key, frame in frames.items():
            for direction in DIRECTIONS:
                target = frame.get(f"{direction}_usd")
                identity = (*key, direction)
                record = dict(venue=key[0], asset=key[1], direction=direction)
                if target is not None:
                    self.ewma[identity] = 0.2 * target + 0.8 * self.ewma.get(identity, target)
                for variant in ("single", "both"):
                    model_key = (*identity, variant)
                    queue = self.pending[model_key]
                    for due in tuple(queue):
                        if due < second:
                            del queue[due]
                    saved = queue.pop(second, None)
                    if saved:
                        errors = ({name: abs(value - target) for name, value in saved.predictions.items()}
                                  if target is not None else {})
                        outcomes.append(dict(record, variant=variant, issued=saved.issued,
                                             due=second, actual=target, errors=errors))
                        if target is not None:
                            if saved.linear_features is not None:
                                self.models[model_key].learn_one(
                                    saved.linear_features, saved.predictions["ewma"], target
                                )
                            if self.forest_models is not None:
                                self.forest_models[model_key].learn_one(saved.features, target)
                    if not issue or second % CADENCE or target is None or not frame["features"]:
                        continue
                    features = dict(frame["features"], bias=1.0)
                    if variant == "both":
                        other = "kraken" if key[0] == "coinbase" else "coinbase"
                        peer_frame = frames.get((other, key[1]))
                        if peer_frame is None:
                            continue
                        peer = peer_frame["features"]
                        if not peer:
                            continue
                        features.update({f"peer_{name}": value for name, value in peer.items() if name not in CALENDAR})
                        if frame.get("mid") and peer_frame.get("mid"):
                            features["basis_bps"] = 10000 * log(frame["mid"] / peer_frame["mid"])
                    linear = self.models[model_key]
                    scaled = linear.scale(features)
                    values = {
                        "persistence": target,
                        "ewma": self.ewma[identity],
                        "linear": linear.predict_one(scaled, self.ewma[identity]),
                    }
                    if self.forest_models is not None:
                        values["forest"] = max(0, self.forest_models[model_key].predict_one(features))
                    queue[second + HORIZON] = Example(second, features, values, scaled)
                    predictions.append(dict(record, variant=variant, issued=second,
                                            due=second + HORIZON, values=values))
        return predictions, outcomes
