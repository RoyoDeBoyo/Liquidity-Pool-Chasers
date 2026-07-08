#!/usr/bin/env python3
"""Compact bot.log by collapsing the bot's repetitive "in-range" heartbeat.

The bot logs three lines every polling cycle while a position sits in range:

    ... - INFO - Current Pool Tick: <tick> | Price: ~<price> USDC/WETH
    ... - INFO - Position active and in range. Bounds: [<low>, <high>].
    ... - INFO - Sleeping for <n> seconds...

Those three lines make up ~98% of the log yet carry almost no information once
summarised. This tool detects consecutive in-range cycles with regex and
replaces each run with a single [COMPACTED] summary line, while preserving every
other event (rebalances, swaps, mints, warnings, errors and their tracebacks)
verbatim.

Usage:
    python compact_log.py [input] [output]

Defaults: input=bot.log, output=bot.compact.log
Pass "-" as output to write to stdout.
"""
import os
import re
import sys
from datetime import datetime

# Matches a standard log line:  "2026-07-02 13:08:13,003 - INFO - <message>"
LINE_RE = re.compile(r'^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d{3} - (\w+) - (.*)$')

TICK_RE = re.compile(r'^Current Pool Tick: (-?\d+) \| Price: ~([\d.]+) USDC/WETH$')
INRANGE_RE = re.compile(r'^Position active and in range\. Bounds: \[(-?\d+), (-?\d+)\]\.$')
SLEEP_RE = re.compile(r'^Sleeping for \d+ seconds\.\.\.$')

TS_FMT = "%Y-%m-%d %H:%M:%S"


def _parse(line):
    """Return (timestamp_str, level, message) or None if not a standard line."""
    m = LINE_RE.match(line.rstrip('\n'))
    if not m:
        return None
    return m.group(1), m.group(2), m.group(3)


def _fmt_duration(start_ts, end_ts):
    try:
        delta = datetime.strptime(end_ts, TS_FMT) - datetime.strptime(start_ts, TS_FMT)
        total = int(delta.total_seconds())
    except ValueError:
        return "?"
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h{m}m"
    if m:
        return f"{m}m{s}s"
    return f"{s}s"


def _summary_line(hb):
    bounds = sorted(hb['bounds'])
    bounds_str = " ".join(f"[{lo},{hi}]" for lo, hi in bounds)
    return (
        f"{hb['first_ts']},000 - INFO - [COMPACTED] {hb['count']} in-range polls "
        f"over {_fmt_duration(hb['first_ts'], hb['last_ts'])} "
        f"(until {hb['last_ts']}) | tick {hb['tick_min']}..{hb['tick_max']} "
        f"| price ~{hb['price_min']:.2f}..{hb['price_max']:.2f} USDC/WETH "
        f"| bounds {bounds_str}\n"
    )


def compact(lines):
    """Yield compacted output lines from an iterable of raw log lines."""
    out = []
    hb = None  # accumulator for the current run of in-range heartbeat cycles

    def flush():
        nonlocal hb
        if hb is not None:
            out.append(_summary_line(hb))
            hb = None

    i = 0
    n = len(lines)
    while i < n:
        p0 = _parse(lines[i])
        # A heartbeat cycle is exactly: Tick line, then In-range line, then Sleep line.
        if p0 and i + 2 < n:
            m_tick = TICK_RE.match(p0[2])
            p1 = _parse(lines[i + 1])
            p2 = _parse(lines[i + 2])
            if (m_tick and p1 and p2
                    and INRANGE_RE.match(p1[2]) and SLEEP_RE.match(p2[2])):
                tick = int(m_tick.group(1))
                price = float(m_tick.group(2))
                lo, hi = INRANGE_RE.match(p1[2]).groups()
                ts = p2[0]  # use the sleep line's timestamp as cycle end
                if hb is None:
                    hb = {
                        'count': 0, 'first_ts': p0[0], 'last_ts': ts,
                        'tick_min': tick, 'tick_max': tick,
                        'price_min': price, 'price_max': price,
                        'bounds': set(),
                    }
                hb['count'] += 1
                hb['last_ts'] = ts
                hb['tick_min'] = min(hb['tick_min'], tick)
                hb['tick_max'] = max(hb['tick_max'], tick)
                hb['price_min'] = min(hb['price_min'], price)
                hb['price_max'] = max(hb['price_max'], price)
                hb['bounds'].add((int(lo), int(hi)))
                i += 3
                continue
        # Not a heartbeat cycle: flush any pending run and keep the line as-is.
        flush()
        out.append(lines[i] if lines[i].endswith('\n') else lines[i] + '\n')
        i += 1

    flush()
    return out


def main(argv):
    input_path = argv[1] if len(argv) > 1 else "bot.log"
    output_path = argv[2] if len(argv) > 2 else "bot.compact.log"

    if not os.path.exists(input_path):
        print(f"Input file not found: {input_path}", file=sys.stderr)
        return 1

    with open(input_path, 'r') as f:
        lines = f.readlines()

    compacted = compact(lines)

    if output_path == "-":
        sys.stdout.writelines(compacted)
    else:
        with open(output_path, 'w') as f:
            f.writelines(compacted)

    in_bytes = os.path.getsize(input_path)
    out_bytes = len("".join(compacted).encode()) if output_path == "-" else os.path.getsize(output_path)
    pct = (1 - out_bytes / in_bytes) * 100 if in_bytes else 0
    print(
        f"Compacted {len(lines)} -> {len(compacted)} lines | "
        f"{in_bytes:,} -> {out_bytes:,} bytes ({pct:.1f}% smaller)"
        + (f" -> {output_path}" if output_path != "-" else ""),
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
