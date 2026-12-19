"""Chronological prediction and delayed scoring."""

from collections import defaultdict
from dataclasses import dataclass
from math import expm1, log, log1p

from .pipeline import CALENDAR

HORIZON = 60
CADENCE = 5
DIRECTIONS = ("buy", "sell")


class Linear:
    def __init__(self):
        self.weights = {}

    def predict_one(self, features):
        log_value = sum(self.weights.get(name, 0) * value for name, value in features.items())
        return expm1(min(40, max(0, log_value)))

    def learn_one(self, features, target):
        error = log1p(target) - log1p(self.predict_one(features))
        step = 0.2 * error / sum(value * value for value in features.values())
        for name, value in features.items():
            self.weights[name] = self.weights.get(name, 0) + step * value


@dataclass
class Example:
    issued: int
    features: dict
    predictions: dict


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
                            self.models[model_key].learn_one(saved.features, target)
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
                    values = {
                        "persistence": target,
                        "ewma": self.ewma[identity],
                        "linear": self.models[model_key].predict_one(features),
                    }
                    if self.forest_models is not None:
                        values["forest"] = max(0, self.forest_models[model_key].predict_one(features))
                    self.pending[model_key][second + HORIZON] = Example(second, features, values)
                    predictions.append(dict(record, variant=variant, issued=second,
                                            due=second + HORIZON, values=values))
        return predictions, outcomes
