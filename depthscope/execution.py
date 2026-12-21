"""Simulate fixed base-asset quantities using recorded L2 books."""

from collections import defaultdict
from decimal import Decimal

from .feeds import ASSETS, VENUES
from .model import CADENCE, HORIZON


def walk(levels, quantity, fee_bps, direction):
    remaining, gross = quantity, 0.0
    for price, available in levels:
        filled = min(remaining, available)
        gross += filled * price
        remaining -= filled
        if remaining <= 1e-12:
            remaining = 0.0
            break
    fee = gross * fee_bps / 10_000
    return {"filled": quantity - remaining, "remaining": remaining, "gross_usd": gross,
            "fee_usd": fee, "net_usd": gross + fee if direction == "buy" else gross - fee}


class Experiment:
    def __init__(self, quantity, fees, direction="buy"):
        self.quantity = quantity
        self.fees = fees
        self.direction = direction
        self.pending = defaultdict(list)

    def quote(self, books, asset, allocation, fees):
        result = {}
        for venue, quantity in allocation.items():
            book, frame = books[(venue, asset)]
            levels = book.levels(bid=self.direction == "sell") if frame["status"] == "valid" else ()
            increment = frame.get("quantity_increment")
            routable = quantity
            if increment:
                step = Decimal(str(increment))
                routable = float((Decimal(str(quantity)) // step) * step)
            result[venue] = walk(levels, routable, fees[venue], self.direction)
            result[venue]["remaining"] = quantity - result[venue]["filled"]
            result[venue]["book_status"] = frame["status"]
        return result

    def step(self, second, books, predictions, issue):
        results = []
        due = self.pending.pop(second, ())
        if not due and (not issue or second % CADENCE):
            return results
        fees = self.fees.at(second) if hasattr(self.fees, "at") else self.fees
        for row in due:
            results.append(dict(row, fee_bps=fees, legs=self.quote(books, row["asset"], row["allocation"], fees)))
        if not issue or second % CADENCE:
            return results
        for asset in ASSETS:
            if any(books[(venue, asset)][1]["status"] != "valid" for venue in VENUES):
                continue
            split = dict.fromkeys(VENUES, self.quantity / 2)
            quotes = self.quote(books, asset, dict.fromkeys(VENUES, self.quantity), fees)
            sign = 1 if self.direction == "buy" else -1
            best = min(VENUES, key=lambda venue: (quotes[venue]["remaining"], sign * quotes[venue]["net_usd"]))
            metadata = dict(asset=asset, issued=second, direction=self.direction,
                            requested=self.quantity)
            for strategy, allocation in (("immediate_single", {best: self.quantity}), ("equal_now", split)):
                results.append(dict(metadata, strategy=strategy, executed=second, allocation=allocation,
                                    fee_bps=fees, legs=self.quote(books, asset, allocation, fees)))
            forecast = {p["venue"]: p["values"]["linear"] for p in predictions
                        if p["asset"] == asset and p["direction"] == self.direction and p["variant"] == "single"}
            if set(forecast) == set(VENUES):
                total = sum(forecast.values())
                guided = ({venue: self.quantity * forecast[venue] / total for venue in VENUES}
                          if total else split)
                due = second + HORIZON
                for strategy, allocation in (("equal_delayed", split), ("forecast_delayed", guided)):
                    self.pending[due].append(dict(metadata, strategy=strategy, executed=due, allocation=allocation))
        return results
