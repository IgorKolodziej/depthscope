"""DepthScope service commands."""

import argparse
import logging
import json
import math
from datetime import datetime

from . import services


def utc_second(value):
    try:
        value = datetime.fromisoformat(value)
        if value.utcoffset() is None or value.microsecond:
            raise ValueError
        return int(value.timestamp())
    except ValueError as exc:
        raise argparse.ArgumentTypeError("use a whole-second timestamp with a timezone, e.g. 2026-11-12T12:00:00Z") from exc


def finite(value):
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise argparse.ArgumentTypeError("expected a finite nonnegative value")
    return number


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(prog="depthscope")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("collector", "process", "forecaster", "archiver", "store-frames", "store-results"):
        commands.add_parser(name)
    fees = commands.add_parser("fees")
    fees.add_argument("--path", required=True)
    fees.add_argument("--at", required=True, type=utc_second)
    replay = commands.add_parser("replay")
    replay.add_argument("--run-id", required=True)
    replay.add_argument("--start", required=True, type=utc_second)
    replay.add_argument("--end", required=True, type=utc_second)
    replay.add_argument("--warmup", type=int, default=900)
    replay.add_argument("--quantity", type=finite)
    replay.add_argument("--coinbase-fee-bps", type=finite)
    replay.add_argument("--kraken-fee-bps", type=finite)
    replay.add_argument("--fees-csv")
    replay.add_argument("--direction", choices=("buy", "sell"), default="buy")
    args = parser.parse_args()
    if args.command == "fees":
        from .fees import FeeSchedule
        print(json.dumps(FeeSchedule(args.path).at(args.at), sort_keys=True))
    elif args.command == "replay":
        if args.start > args.end:
            parser.error("replay requires start <= end")
        if args.quantity is None:
            if args.fees_csv or args.coinbase_fee_bps is not None or args.kraken_fee_bps is not None:
                parser.error("provide --quantity for execution experiments")
            return services.replay(args)
        if args.warmup < 60 or not args.quantity:
            parser.error("replay requires start <= end, warmup >= 60 seconds and a positive quantity")
        explicit = (args.coinbase_fee_bps, args.kraken_fee_bps)
        if (args.fees_csv and any(value is not None for value in explicit)
                or not args.fees_csv and None in explicit):
            parser.error("provide --fees-csv or both venue fee arguments")
        services.replay(args)
    elif args.command == "store-frames":
        services.persist(services.broker.FRAMES, "frames-store.pkl")
    elif args.command == "store-results":
        services.persist(services.broker.RESULTS, "results-store.pkl")
    else:
        getattr(services, args.command)()


if __name__ == "__main__":
    main()
