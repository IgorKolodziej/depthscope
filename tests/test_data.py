import json
import tempfile
import unittest
from io import BytesIO
from math import log, log1p
from pathlib import Path
from statistics import pstdev
from threading import Event
from unittest.mock import Mock, patch
from zlib import crc32

from depthscope import services
from depthscope.archive import Archive
from depthscope.book import Book, load_library
from depthscope.feeds import NS
from depthscope.fees import FeeSchedule
from depthscope.loadguard import LoadGuard, Overload
from depthscope.pipeline import Processor, calendar_features


def event(second, kind="tick", venue="", payload=None):
    return dict(receipt_ns=second * NS, kind=kind, venue=venue,
                payload=json.dumps(payload) if payload is not None else "")


def snapshot(second):
    return event(second, "message", "coinbase",
                 dict(type="snapshot", product_id="BTC-USD", bids=[["999.50", "2"]],
                      asks=[["1000.50", "1"], ["1001.00", "2"], ["1001.01", "20"]]))


def heartbeat(second):
    return event(second, "message", "coinbase",
                 dict(type="heartbeat", product_id="BTC-USD", last_trade_id=0))


class MemoryArchive(Archive):
    def __init__(self):
        self.objects = {}

    def put(self, key, data):
        self.objects[key] = data



    def get(self, key):
        return self.objects[key]

    def keys(self, prefix):
        return (key for key in self.objects if key.startswith(prefix))


class BookTests(unittest.TestCase):
    def setUp(self):
        self.processor = Processor()
        self.addCleanup(self.processor.close)

    def test_absolute_updates_and_trade_independence(self):
        self.processor.process(snapshot(0))
        self.processor.process(event(0, "message", "coinbase", dict(type="match", product_id="BTC-USD",
                               trade_id=7, price="1000.50", size="0.75")))
        frame = self.processor.process(event(1))[("coinbase", "BTC")]
        self.assertEqual(frame["buy_usd"], 3002.5)
        self.assertEqual(frame["sell_usd"], 1999)
        self.assertEqual(frame["asks"], [(1000.5, 1), (1001.0, 2), (1001.01, 20)])
        self.assertEqual(frame["bids"], [(999.5, 2)])
        self.processor.process(event(1, "message", "coinbase", dict(type="l2update",
                               product_id="BTC-USD", changes=[["sell", "1001.00", "0"],
                                                             ["sell", "1000.50", "0.25"]])))
        frame = self.processor.process(event(2))[("coinbase", "BTC")]
        self.assertEqual(frame["buy_usd"], 250.125)
        self.assertEqual(frame["asks"], [(1000.5, 0.25), (1001.01, 20)])

    def test_gap_suppresses_book_until_new_snapshot(self):
        self.processor.process(snapshot(0))
        self.processor.process(event(1))
        self.processor.process(event(1, "disconnected", "coinbase"))
        self.processor.process(event(2, "message", "coinbase", dict(type="l2update",
                               product_id="BTC-USD", changes=[["sell", "1000.50", "3"]])))
        frame = self.processor.process(event(2))[("coinbase", "BTC")]
        self.assertIsNone(frame["buy_usd"])
        self.assertEqual(frame["asks"], [])
        self.processor.process(snapshot(2))
        self.assertEqual(self.processor.process(event(3))[("coinbase", "BTC")]["status"], "valid")

    def test_kraken_checksum_truncation_and_bad_update(self):
        book = Book(load_library(), 2)
        self.addCleanup(book.close)
        changes = [(False, "1000.5", "2.0"), (False, "1000.6", "1.0"), (False, "1000.7", "1.0"),
                   (True, "999.5", "3.0"), (True, "998.0", "1.0")]
        checksum = crc32(b"10005201000610999530998010")
        book.apply(True, changes, checksum)
        self.assertTrue(book.valid())
        metrics = book.metrics()
        self.assertFalse(metrics.buy_covered)
        self.assertTrue(metrics.sell_covered)
        self.assertEqual(book.levels(False), [(1000.5, 2), (1000.6, 1)])
        self.assertEqual(book.levels(True), [(999.5, 3), (998.0, 1)])
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            book.apply(False, [(False, "1000.5", "9.0")], 0)
        self.assertFalse(book.valid())
        book.apply(False, changes, checksum)
        self.assertFalse(book.valid())

    def test_c_rolling_window_and_market_halt(self):
        self.processor.process(snapshot(0))
        self.processor.process(event(0, "message", "coinbase",
                                     dict(type="match", product_id="BTC-USD", trade_id=1,
                                          price="1000", size="0.25")))
        for second in range(1, 61):
            self.processor.process(heartbeat(second))
            frame = self.processor.process(event(second))[("coinbase", "BTC")]
            if second < 60:
                self.assertEqual(frame["features"], {})
        self.assertAlmostEqual(frame["features"]["trade_usd_60s"], log1p(250))
        self.assertNotIn("trade_flow_usd_60s", frame["features"])
        self.assertAlmostEqual(frame["features"]["spread_30s_bps"], 10)
        self.assertEqual(frame["features"]["volatility_60s_bps"], 0)
        self.processor.process(heartbeat(61))
        frame = self.processor.process(event(61))[("coinbase", "BTC")]
        self.assertEqual(frame["features"]["trade_usd_60s"], 0)
        self.assertEqual(frame["features"]["trade_flow_usd_60s"], 0)
        self.processor.process(event(61, "message", "coinbase", dict(type="status", products=[
            dict(id="BTC-USD", status="online", quote_increment="0.01",
                 base_increment="0.00000001", cancel_only=True)])))
        frame = self.processor.process(event(62))[("coinbase", "BTC")]
        self.assertEqual(frame["status"], "market_cancel_only")
        self.assertIsNone(frame["buy_usd"])
        self.assertEqual(frame["features"], {})
        self.assertEqual(frame["asks"], [])

    def test_depth_lags_volatility_returns_and_level_counts(self):
        self.processor.process(snapshot(0))
        history = {}
        for second in range(1, 69):
            # Two changes in one message, with an additional change every third second.
            changes = [["sell", "1000.50", str(second)], ["buy", "999.50", str(70 - second)]]
            if second % 3 == 0:
                changes.append(["sell", "1001.01", str(second)])
            if second == 68:
                changes.append(["buy", "999.60", "1"])
            self.processor.process(event(second, "message", "coinbase", dict(
                type="l2update", product_id="BTC-USD", changes=changes,
            )))
            frame = self.processor.process(event(second))[("coinbase", "BTC")]
            history[second] = frame
            if second == 60:
                self.assertNotIn("buy_change_60s", frame["features"])
            if second >= 61:
                features = frame["features"]
                self.assertEqual(len(features), 23)
                for side in ("buy", "sell"):
                    depths = [log1p(history[t][side + "_usd"]) for t in range(second - 60, second + 1)]
                    for lag in (5, 15, 60):
                        self.assertAlmostEqual(features[f"{side}_change_{lag}s"], depths[-1] - depths[-1-lag])
                    self.assertAlmostEqual(features[f"{side}_volatility_60s"], pstdev(depths[1:]))
                for lag in (5, 60):
                    prior = history[second - lag]["mid"]
                    self.assertAlmostEqual(features[f"return_{lag}s_bps"], 10000 * log(frame["mid"] / prior))
                    count = sum(2 + (t % 3 == 0) + (t == 68) for t in range(second - lag + 1, second + 1))
                    self.assertAlmostEqual(features[f"book_updates_{lag}s"], log1p(count))

    def test_utc_calendar_at_weekend_boundaries(self):
        self.assertEqual(calendar_features(2 * 86400 - 1)["is_weekend"], 0)
        self.assertEqual(calendar_features(2 * 86400)["is_weekend"], 1)
        self.assertEqual(calendar_features(4 * 86400)["is_weekend"], 0)
        self.assertAlmostEqual(calendar_features(6 * 3600)["time_sin"], 1)
        self.assertAlmostEqual(calendar_features(12 * 3600)["time_cos"], -1)

    def test_signed_flow_normalizes_venue_sides_and_preserves_gross_volume(self):
        self.processor.process(snapshot(0))
        self.processor.process(event(0, "message", "kraken", dict(
            channel="book", type="snapshot", data=[dict(
                symbol="BTC/USD", bids=[dict(price=999.5, qty=2)],
                asks=[dict(price=1000.5, qty=1)], checksum=crc32(b"10005199952"))],
        )))
        for kind, trade_id, side, size in (
            ("last_match", 1, "sell", "1"),
            ("match", 2, "sell", "0.75"),
            ("match", 2, "sell", "0.75"),
            ("match", 3, "buy", "0.25"),
        ):
            self.processor.process(event(0, "message", "coinbase", dict(
                type=kind, product_id="BTC-USD", trade_id=trade_id, side=side, price="1000", size=size,
            )))
        self.processor.process(event(0, "message", "kraken", dict(
            channel="trade", type="update", data=[
                dict(symbol="BTC/USD", trade_id=1, side="buy", price=1000, qty=0.25),
                dict(symbol="BTC/USD", trade_id=2, side="sell", price=1000, qty=0.75),
            ],
        )))
        for second in range(1, 61):
            self.processor.process(heartbeat(second))
            self.processor.process(event(second, "message", "kraken", dict(channel="heartbeat")))
            frames = self.processor.process(event(second))
        for venue, expected_flow in (("coinbase", log1p(500)), ("kraken", -log1p(500))):
            with self.subTest(venue=venue):
                frame = frames[(venue, "BTC")]
                self.assertAlmostEqual(frame["features"]["trade_usd_60s"], log1p(1000))
                self.assertAlmostEqual(frame["features"]["trade_flow_usd_60s"], expected_flow)
                self.assertAlmostEqual(frame["features"]["imbalance"],
                                       (frame["buy_usd"] - frame["sell_usd"]) /
                                       (frame["buy_usd"] + frame["sell_usd"]))

    def test_legacy_checkpoint_preserves_volume_without_inventing_trade_side(self):
        self.processor.process(snapshot(0))
        for second in (0, 1):
            self.processor.process(event(second, "message", "coinbase", dict(
                type="match", product_id="BTC-USD", trade_id=second + 1, price="1000", size="0.25",
            )))
            if second == 0:
                self.processor.process(event(1))
        checkpoint = self.processor.checkpoint()
        checkpoint["version"] = 4
        for market in checkpoint["markets"]:
            rolling = market["state"]["rolling"]
            del rolling["trade_flow_usd"], rolling["unknown_trade_side"], rolling["depth_count"], rolling["updates"]
            rolling["samples"] = [row[:3] for row in rolling["samples"]]
        restored = Processor()
        self.addCleanup(restored.close)
        restored.restore(checkpoint)
        for second in range(2, 63):
            restored.process(heartbeat(second))
            features = restored.process(event(second))[("coinbase", "BTC")]["features"]
            if second in (60, 61):
                self.assertAlmostEqual(features["trade_usd_60s"], log1p(500 if second == 60 else 250))
                self.assertNotIn("trade_flow_usd_60s", features)
        self.assertEqual(features["trade_usd_60s"], 0)
        self.assertEqual(features["trade_flow_usd_60s"], 0)

    def test_parquet_archive_preserves_raw_events(self):
        import pyarrow.parquet as pq

        archive = MemoryArchive()
        delta = event(1, "message", "coinbase", dict(
            type="l2update", product_id="BTC-USD", time="2026-11-21T20:00:00Z",
            changes=[["sell", "1000.50", "0.25"]],
        ))
        batch = [(10, snapshot(0)), (11, delta), (12, event(1))]
        archive.write_events(batch)
        manifest_key = next(reversed(archive.objects))
        self.assertTrue(manifest_key.startswith("index/"))
        manifest = json.loads(archive.objects[manifest_key])
        self.assertEqual((manifest["first"], manifest["last"]), (10, 12))
        self.assertEqual(manifest["start_ns"], 0)
        self.assertEqual(manifest["end_ns"], NS)
        rows = {}
        for path in manifest["paths"]:
            parquet = pq.ParquetFile(BytesIO(archive.objects[path]))
            self.assertEqual(parquet.metadata.row_group(0).column(0).compression, "ZSTD")
            for row in parquet.read().to_pylist():
                rows[row["offset"]] = row
        self.assertEqual(set(rows), {10, 11, 12})
        for offset, original in batch:
            for field, value in original.items():
                self.assertEqual(rows[offset][field], value)
        self.assertEqual(rows[11]["exchange_time"], "2026-11-21T20:00:00Z")
        self.assertEqual(rows[11]["channel"], "l2update")
        self.assertTrue(any("venue=coinbase/asset=BTC/" in path for path in manifest["paths"]))


    def test_checkpoint_and_parquet_reproduce_exact_frames(self):
        archive = MemoryArchive()
        events = [snapshot(0)]
        expected = []
        self.processor.process(events[0])
        for second in range(1, 81):
            if second == 59:
                trade = event(second, "message", "coinbase", dict(
                    type="match", product_id="BTC-USD", trade_id=1, side="buy", price="1000", size="0.25",
                ))
                events.append(trade)
                self.processor.process(trade)
            tick = event(second)
            events.extend((heartbeat(second), tick))
            self.processor.process(events[-2])
            frame = self.processor.process(tick)
            if second == 60:
                archive.save_checkpoint(len(events), self.processor.checkpoint())
            elif second > 60:
                expected.append(frame)
        batch = list(enumerate(events))
        for start in range(0, len(batch), 50):
            archive.write_events(batch[start:start + 50])
        restored = Processor()
        self.addCleanup(restored.close)
        checkpoint = archive.checkpoint(62)
        restored.restore(checkpoint["processor"])
        actual = [frame for row in archive.events(80 * NS, checkpoint["next_offset"])
                  if (frame := restored.process(row)) is not None]
        self.assertEqual(expected, actual)
        self.assertAlmostEqual(actual[0][("coinbase", "BTC")]["features"]["trade_flow_usd_60s"], -log1p(250))
        del archive.objects[sorted(archive.keys("index/"))[2]]
        with self.assertRaisesRegex(RuntimeError, "archive offset gap"):
            list(archive.events(80 * NS, checkpoint["next_offset"]))


class DataInputTests(unittest.TestCase):
    def test_acquisition_start_requests_fresh_source_books(self):
        stop = Event()
        reader, writer, processor = Mock(), Mock(), Mock()

        def end_capture():
            stop.set()
            return None

        reader.poll.side_effect = end_capture
        with (
            patch.object(services.broker, "ensure_topics"),
            patch.object(services.broker, "Writer", return_value=writer),
            patch.object(services.broker, "Reader", return_value=reader) as create_reader,
            patch.object(services, "Processor", return_value=processor),
        ):
            services.process_frames(stop)
        create_reader.assert_called_once_with(services.broker.RAW, tail=True)
        requested = [(call.args[0], call.args[1]["venue"]) for call in writer.send.call_args_list]
        self.assertEqual(requested, [(services.broker.RESYNC, "coinbase"), (services.broker.RESYNC, "kraken")])
        writer.flush.assert_called_once()
        processor.close.assert_called_once()
        reader.close.assert_called_once()

    def test_fee_schedule_switches_at_the_effective_second(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fees.csv"
            path.write_text("venue,effective_utc,maker_bps,taker_bps\n"
                            "coinbase,1970-01-01T00:00:00Z,2,6\n"
                            "coinbase,1970-01-01T00:01:00Z,2,5\n"
                            "kraken,1970-01-01T00:00:00Z,-1,4\n")
            fees = FeeSchedule(path)
        self.assertEqual(fees.at(59), {"coinbase": 6, "kraken": 4})
        self.assertEqual(fees.at(60), {"coinbase": 5, "kraken": 4})


    def test_stop_on_sustained_lag(self):
        guard = LoadGuard(limit=10, grace=20, consecutive=3)
        guard.sample(0)
        for second in (20, 30, 40):
            for stage in ("processor", "model", "frames", "raw_clickhouse"):
                guard.progress(stage, second)
            if second == 40:
                with self.assertRaisesRegex(Overload, "archive lag"):
                    guard.sample(second)
            else:
                guard.sample(second)
