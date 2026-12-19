"""Binding for the C order-book processor."""

import ctypes as ct
from decimal import Decimal
from pathlib import Path

SCALE = 100_000_000
WINDOW = 60


class Metrics(ct.Structure):
    _fields_ = [(name, ct.c_double) for name in ("mid", "spread", "buy_usd", "sell_usd")]
    _fields_ += [(name, ct.c_bool) for name in ("buy_covered", "sell_covered")]


class Sample(ct.Structure):
    _fields_ = [(name, ct.c_double) for name in ("mid", "spread", "trade_usd", "trade_flow_usd")]
    _fields_ += [("unknown_trade_side", ct.c_bool), ("buy", ct.c_double), ("sell", ct.c_double),
                 ("updates", ct.c_size_t)]


class Rolling(ct.Structure):
    _fields_ = [("samples", Sample * WINDOW), ("next", ct.c_size_t), ("count", ct.c_size_t),
                ("trade_usd", ct.c_double), ("trade_flow_usd", ct.c_double), ("unknown_trade_side", ct.c_bool),
                ("updates", ct.c_size_t), ("depth_count", ct.c_size_t)]

    def checkpoint(self):
        return dict(next=self.next, count=self.count, trade_usd=self.trade_usd,
                    trade_flow_usd=self.trade_flow_usd, unknown_trade_side=self.unknown_trade_side,
                    updates=self.updates, depth_count=self.depth_count,
                    samples=[(row.mid, row.spread, row.trade_usd, row.trade_flow_usd, row.unknown_trade_side,
                              row.buy, row.sell, row.updates)
                             for row in self.samples])

    @classmethod
    def restore(cls, state):
        rows = state["samples"]
        gross = state["trade_usd"]
        flow = state.get("trade_flow_usd", 0)
        unknown = state.get("unknown_trade_side", gross > 0)
        if "trade_flow_usd" not in state:
            # Older checkpoints contain only gross volume, so side is unknown for nonempty seconds.
            rows = [(mid, spread, usd, 0, usd > 0) for mid, spread, usd in rows]
        samples = (Sample * WINDOW)(*(Sample(*row) for row in rows))
        return cls(samples, state["next"], state["count"], gross, flow, unknown,
                   state.get("updates", 0), state.get("depth_count", 0))


class Features(ct.Structure):
    base = ("buy", "sell", "imbalance", "spread_bps", "spread_30s_bps",
            "trade_usd_60s", "volatility_60s_bps")
    _fields_ = [(name, ct.c_double) for name in base]
    _fields_ += [("trade_flow_usd_60s", ct.c_double)]
    _fields_ += [("trade_flow_known", ct.c_bool)]
    changes = tuple(f"{side}_change_{lag}s" for lag in (5, 15, 60) for side in ("buy", "sell"))
    dynamics = ("buy_volatility_60s", "sell_volatility_60s", "book_updates_5s", "book_updates_60s",
                "return_5s_bps", "return_60s_bps")
    _fields_ += [(name, ct.c_double) for name in changes + dynamics]
    _fields_ += [("history_ready", ct.c_bool)]

    def as_dict(self):
        features = {name: getattr(self, name) for name in self.base}
        if self.trade_flow_known:
            features["trade_flow_usd_60s"] = self.trade_flow_usd_60s
        if self.history_ready:
            features.update((name, getattr(self, name)) for name in self.changes + self.dynamics)
        return features


class Level(ct.Structure):
    _fields_ = [("price", ct.c_int64), ("quantity", ct.c_int64), ("digits", ct.c_char * 42)]


def load_library():
    path = Path(__file__).resolve().parents[1] / "build/libdepthscope.so"
    try:
        library = ct.CDLL(str(path))
    except OSError as exc:
        raise RuntimeError("Build the C processor with make first") from exc
    signatures = {
        "rolling_trade": (None, ct.POINTER(Rolling), ct.c_double, ct.c_int),
        "rolling_update": (ct.c_bool, ct.POINTER(Rolling), ct.POINTER(Metrics), ct.POINTER(Features)),
        "book_create": (ct.c_void_p, ct.c_size_t),
        "book_destroy": (None, ct.c_void_p),
        "book_reset": (None, ct.c_void_p, ct.c_bool),
        "book_set": (ct.c_bool, ct.c_void_p, ct.c_bool, ct.c_int64, ct.c_int64, ct.c_char_p),
        "book_finish": (ct.c_uint32, ct.c_void_p),
        "book_truncated": (ct.c_bool, ct.c_void_p, ct.c_bool),
        "book_mark_truncated": (None, ct.c_void_p, ct.c_bool, ct.c_bool),
        "book_metrics": (ct.c_bool, ct.c_void_p, ct.POINTER(Metrics)),
        "book_levels": (ct.c_size_t, ct.c_void_p, ct.c_bool, ct.POINTER(ct.POINTER(Level))),
    }
    for name, (result, *arguments) in signatures.items():
        function = getattr(library, name)
        function.restype = result
        function.argtypes = arguments
    return library


def fixed(value):
    value = Decimal(value)
    if not value.is_finite() or value < 0 or value >= Decimal(2**63) / SCALE:
        raise ValueError("price or quantity outside fixed-point range")
    units = value * SCALE
    if units != units.to_integral_value():
        raise ValueError("price or quantity exceeds eight decimal places")
    return int(units)


def checksum_digits(value):
    return format(Decimal(value), "f").replace(".", "").lstrip("0")


class Book:
    def __init__(self, library, depth=0):
        self.library = library
        self.handle = library.book_create(depth)
        if not self.handle:
            raise MemoryError("allocating order book")
        self.depth = depth
        self.ready = False
        self.status = "initializing"

    def close(self):
        self.library.book_destroy(self.handle)
        self.handle = None

    def invalidate(self, status="invalid"):
        self.library.book_reset(self.handle, False)
        self.ready = False
        self.status = status

    def apply(self, snapshot, changes, checksum=None):
        if snapshot:
            self.library.book_reset(self.handle, True)
        elif not self.ready:
            return
        try:
            for bid, price, quantity in changes:
                digits = (checksum_digits(price) + checksum_digits(quantity)).encode() if self.depth else b""
                if not self.library.book_set(self.handle, bid, fixed(price), fixed(quantity), digits):
                    raise ValueError("could not apply book level")
            actual = self.library.book_finish(self.handle)
            if self.depth and actual != checksum:
                raise ValueError("Kraken book checksum mismatch")
        except (ValueError, ArithmeticError):
            self.invalidate()
            raise
        self.ready = True
        self.status = "valid" if self.metrics() else "invalid"

    def valid(self):
        return self.metrics() is not None

    def metrics(self):
        result = Metrics()
        if self.library.book_metrics(self.handle, ct.byref(result)):
            return result
        return None

    def levels(self, bid):
        levels = ct.POINTER(Level)()
        count = self.library.book_levels(self.handle, bid, ct.byref(levels))
        return [(levels[i].price / SCALE, levels[i].quantity / SCALE) for i in range(count)]

    def checkpoint(self):
        sides = []
        for bid in (False, True):
            levels = ct.POINTER(Level)()
            count = self.library.book_levels(self.handle, bid, ct.byref(levels))
            sides.append({
                "truncated": self.library.book_truncated(self.handle, bid),
                "levels": [(levels[i].price, levels[i].quantity, levels[i].digits.decode())
                           for i in range(count)],
            })
        return dict(ready=self.ready, status=self.status, sides=sides)

    def restore(self, state):
        self.ready, self.status = state["ready"], state["status"]
        self.library.book_reset(self.handle, self.ready)
        for bid, side in enumerate(state["sides"]):
            for price, quantity, digits in side["levels"]:
                if not self.library.book_set(self.handle, bid, price, quantity, digits.encode()):
                    raise ValueError("invalid book checkpoint")
            self.library.book_mark_truncated(self.handle, bid, side.get("truncated", bool(self.depth)))
