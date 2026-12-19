"""Read the Kafka topics directly and save the result as evidence (test D14).

Run while the Compose stack is collecting, after at least one minute of data:
    python3 scripts/verify_kafka.py
"""

from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / 'milestones/data/evidence'

# Runs inside the processor container, where the Kafka broker is reachable.
CHECK = """
import json
from confluent_kafka import TopicPartition
from depthscope import broker

NS = 1_000_000_000


def last_events(topic, count):
    reader = broker.Reader(topic, tail=True)
    low, high = reader.consumer.get_watermark_offsets(TopicPartition(topic, 0), timeout=20)
    reader.close()
    start = max(low, high - count)
    reader, rows = broker.Reader(topic, offset=start), []
    while len(rows) < high - start:
        item = reader.poll(5)
        if item is None:
            break
        rows.append(item)
    reader.close()
    return low, high, rows


low, high, raw = last_events(broker.RAW, 20000)
messages = [event for _, event in raw if event['kind'] == 'message']
ticks = [event['receipt_ns'] // NS for _, event in raw if event['kind'] == 'tick']
stamps = [event['receipt_ns'] for _, event in raw]
offsets = [offset for offset, _ in raw]
assert raw and offsets == list(range(offsets[0], offsets[0] + len(offsets))), 'raw offsets are not consecutive'
assert stamps == sorted(stamps), 'raw receipt timestamps go backwards'
venues = sorted({event['venue'] for event in messages})
assert venues == ['coinbase', 'kraken'], venues
assert all(event['payload'] and json.loads(event['payload']) is not None for event in messages), 'bad payload'
assert len(ticks) > 1 and all(b - a == 1 for a, b in zip(ticks, ticks[1:])), 'clock ticks are not one per second'

f_low, f_high, frames = last_events(broker.FRAMES, 60)
seconds = [row['second'] for _, row in frames]
assert frames and all(b - a == 1 for a, b in zip(seconds, seconds[1:])), 'frame seconds are not consecutive'
assert all(len(row['frames']) == 4 for _, row in frames), 'expected four books per second'

print(json.dumps(dict(
    status='PASS',
    raw=dict(topic=broker.RAW, retained_offsets=[low, high], events_read=len(raw), messages=len(messages),
             venues=venues, ticks=len(ticks), first_second=ticks[0], last_second=ticks[-1]),
    frames=dict(topic=broker.FRAMES, retained_offsets=[f_low, f_high], records_read=len(frames),
                first_second=seconds[0], last_second=seconds[-1], books_per_record=4))))
"""


def capture():
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).isoformat()
    result = subprocess.run(['docker', 'compose', 'exec', '-T', 'processor', 'python', '-c', CHECK],
                            cwd=ROOT, capture_output=True, text=True, timeout=180)
    if result.returncode:
        raise RuntimeError(result.stdout + result.stderr)
    summary = json.loads(result.stdout)
    summary['verified_at'] = stamp
    (EVIDENCE / 'kafka-topics.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    capture()
