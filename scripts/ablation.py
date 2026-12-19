"""Small chronological pilot. Run with python -m scripts.ablation capture.jsonl.gz --capture 270."""

import argparse
import asyncio
import gzip
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from math import sqrt
from statistics import fmean

from depthscope.book import Features
from depthscope.collector import capture
from depthscope.model import HORIZON, Forecasts
from depthscope.pipeline import CALENDAR, Processor

FULL_INPUTS = set(Features.base + Features.changes + Features.dynamics + CALENDAR + ("trade_flow_usd_60s",))


async def record(path, seconds):
    with gzip.open(path, "xt", compresslevel=1) as stream:
        def publish(event):
            stream.write(json.dumps(event) + "\n")

        try:
            await asyncio.wait_for(capture(publish, lambda: ()), seconds)
        except TimeoutError:
            pass


def frames_from(path):
    processor = Processor()
    try:
        with gzip.open(path, "rt") as stream:
            for line in stream:
                frames = processor.process(json.loads(line))
                if frames is not None:
                    yield processor.second, frames
    finally:
        processor.close()


def evaluate(ticks, warmup):
    # Each stage adds one group. The final model also supplies the two-venue variant.
    excluded = {
        "base": set(Features.changes + Features.dynamics + CALENDAR),
        "changes": set(Features.dynamics + CALENDAR),
        "dynamics": set(CALENDAR),
        "calendar": set(),
    }
    models = {group: Forecasts(forest=True) for group in excluded}
    errors = defaultdict(dict)
    start = None
    for second, frames in ticks:
        if start is None:
            start = second
        # Gate training as well as scoring on complete, synchronized inputs.
        incomplete = {asset for (_, asset), frame in frames.items()
                      if not FULL_INPUTS.issubset(frame["features"])}
        for group, model in models.items():
            inputs = {}
            for key, frame in frames.items():
                values = frame["features"]
                features = {k: v for k, v in values.items() if k not in excluded[group]}
                inputs[key] = dict(mid=frame["mid"], buy_usd=frame["buy_usd"], sell_usd=frame["sell_usd"],
                                   features={} if key[1] in incomplete else features)
            _, outcomes = model.step(second, inputs)
            for row in outcomes:
                if row["issued"] < start + warmup or row["actual"] is None:
                    continue
                stage = group
                if row["variant"] == "both":
                    if group != "calendar":
                        continue
                    stage = "both"
                key = (row["issued"], row["venue"], row["asset"], row["direction"])
                for name, error in row["errors"].items():
                    if name in ("persistence", "ewma"):
                        if stage == "base":
                            errors[name][key] = error
                    else:
                        errors[f"{stage}/{name}"][key] = error

    if len(errors) != 2 + 2 * (len(models) + 1):
        raise ValueError("Insufficient resolved forecasts. Check both feeds and the capture duration.")
    common = set.intersection(*(set(rows) for rows in errors.values()))
    if not common:
        raise ValueError("No matching forecasts across all configurations")
    print("Capture UTC", datetime.fromtimestamp(start, timezone.utc), "through",
          datetime.fromtimestamp(second, timezone.utc))
    print("Matched targets", len(common), "at", len({k[0] for k in common}), "issue times")
    print("Targets by market", Counter(k[1:3] for k in common))
    baseline = fmean(errors["persistence"][k] for k in common)
    print(f"{'Stage/model':20} {'MAE USD':>12} {'RMSE USD':>12} {'MAE skill':>10}")
    for name, rows in errors.items():
        sample = [rows[k] for k in common]
        mae = fmean(sample)
        rmse = sqrt(fmean(x * x for x in sample))
        skill = f"{1 - mae / baseline:.2%}" if baseline else "n/a"
        print(f"{name:20} {mae:12.2f} {rmse:12.2f} {skill:>10}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", help="Gzipped JSON lines from the DepthScope collector")
    parser.add_argument("--capture", type=int, metavar="SECONDS", help="Record a new file before replay")
    parser.add_argument("--warmup", type=int, default=150, help="Seconds before the first scored issue time")
    args = parser.parse_args()
    if args.capture is not None:
        if args.capture <= args.warmup + HORIZON:
            parser.error("Capture must exceed warmup plus the 60-second forecast horizon")
        asyncio.run(record(args.path, args.capture))
    evaluate(frames_from(args.path), args.warmup)
