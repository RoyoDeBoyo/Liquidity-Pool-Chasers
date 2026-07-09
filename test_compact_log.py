"""pytest suite for compact_log.compact().

Exercises the heartbeat-collapsing logic in isolation: pure list-of-strings in,
list-of-strings out, no files touched.
"""
import pytest

from compact_log import compact


def heartbeat(ts, tick, price, lo, hi):
    """Build the 3 raw lines the bot logs for one in-range polling cycle.
    ts is a bare "YYYY-MM-DD HH:MM:SS" string; the ",mmm" milliseconds suffix
    LINE_RE requires is appended here so callers don't have to."""
    return [
        f"{ts},000 - INFO - Current Pool Tick: {tick} | Price: ~{price} USDC/WETH\n",
        f"{ts},000 - INFO - Position active and in range. Bounds: [{lo}, {hi}].\n",
        f"{ts},000 - INFO - Sleeping for 60 seconds...\n",
    ]


def test_empty_input_returns_empty_output():
    assert compact([]) == []


def test_non_heartbeat_lines_pass_through_unchanged():
    lines = [
        "2026-07-01 09:00:00,000 - INFO - Starting LP-Trade Bot on Base Network\n",
        "2026-07-01 09:00:01,000 - INFO - --- REBALANCE TRIGGERED ---\n",
    ]
    assert compact(lines) == lines


def test_single_heartbeat_cycle_collapses_to_one_summary_line():
    lines = heartbeat("2026-07-01 09:00:00", -201900, "1650.00", -202120, -201680)
    out = compact(lines)
    assert len(out) == 1
    assert out[0].startswith("2026-07-01 09:00:00,000 - INFO - [COMPACTED] 1 in-range polls")
    assert "tick -201900..-201900" in out[0]
    assert "price ~1650.00..1650.00 USDC/WETH" in out[0]
    assert "bounds [-202120,-201680]" in out[0]


def test_multiple_cycles_aggregate_counts_and_ranges():
    lines = []
    lines += heartbeat("2026-07-01 09:00:00", -201900, "1650.00", -202120, -201680)
    lines += heartbeat("2026-07-01 09:01:00", -201950, "1640.00", -202120, -201680)
    lines += heartbeat("2026-07-01 09:02:00", -201850, "1660.00", -202120, -201680)
    out = compact(lines)
    assert len(out) == 1
    summary = out[0]
    assert "3 in-range polls" in summary
    assert "tick -201950..-201850" in summary
    assert "price ~1640.00..1660.00 USDC/WETH" in summary
    assert "bounds [-202120,-201680]" in summary
    assert "until 2026-07-01 09:02:00" in summary


def test_duration_formatting_hours_minutes_and_seconds():
    lines = []
    lines += heartbeat("2026-07-01 09:00:00", -201900, "1650.00", -202120, -201680)
    lines += heartbeat("2026-07-01 21:16:00", -201900, "1650.00", -202120, -201680)
    out = compact(lines)
    assert "over 12h16m" in out[0]


def test_duration_formatting_seconds_only():
    lines = heartbeat("2026-07-01 09:00:00", -201900, "1650.00", -202120, -201680)
    out = compact(lines)
    assert "over 0s" in out[0]


def test_non_heartbeat_line_flushes_pending_run_and_is_preserved():
    lines = []
    lines += heartbeat("2026-07-01 09:00:00", -201900, "1650.00", -202120, -201680)
    lines.append("2026-07-01 09:01:00,000 - WARNING - Price out of bounds! Current: -201900. Bounds: [-202120, -201680]\n")
    lines += heartbeat("2026-07-01 09:02:00", -201850, "1660.00", -202120, -201680)

    out = compact(lines)
    assert len(out) == 3
    assert "[COMPACTED] 1 in-range polls" in out[0]
    assert out[1] == lines[3]
    assert "[COMPACTED] 1 in-range polls" in out[2]


def test_multiple_distinct_bounds_are_all_listed_sorted():
    lines = []
    lines += heartbeat("2026-07-01 09:00:00", -201900, "1650.00", -202120, -201680)
    lines += heartbeat("2026-07-01 09:01:00", -201950, "1640.00", -202387, -201947)
    out = compact(lines)
    assert "bounds [-202387,-201947] [-202120,-201680]" in out[0]


def test_trailing_incomplete_cycle_is_not_collapsed():
    # Fewer than 3 lines remain, so the `i + 2 < n` guard can't confirm a full
    # cycle; the tail must be preserved verbatim rather than silently dropped.
    lines = heartbeat("2026-07-01 09:00:00", -201900, "1650.00", -202120, -201680)[:2]
    out = compact(lines)
    assert out == lines


def test_line_without_trailing_newline_gets_one_appended():
    lines = ["2026-07-01 09:00:00,000 - INFO - Starting LP-Trade Bot on Base Network"]
    out = compact(lines)
    assert out == [lines[0] + "\n"]


def test_traceback_lines_pass_through_untouched():
    lines = [
        "2026-07-01 09:00:00,000 - ERROR - Error in execution loop: boom\n",
        "Traceback (most recent call last):\n",
        '  File "main.py", line 1, in main\n',
        "ValueError: boom\n",
    ]
    assert compact(lines) == lines


def test_almost_heartbeat_with_wrong_sleep_message_is_not_collapsed():
    lines = [
        "2026-07-01 09:00:00,000 - INFO - Current Pool Tick: -201900 | Price: ~1650.00 USDC/WETH\n",
        "2026-07-01 09:00:00,000 - INFO - Position active and in range. Bounds: [-202120, -201680].\n",
        "2026-07-01 09:00:00,000 - INFO - Waking up early...\n",
    ]
    assert compact(lines) == lines


@pytest.mark.parametrize("count", [1, 5, 50])
def test_compacted_count_matches_number_of_cycles(count):
    lines = []
    for i in range(count):
        lines += heartbeat(f"2026-07-01 09:{i:02d}:00", -201900, "1650.00", -202120, -201680)
    out = compact(lines)
    assert len(out) == 1
    assert f"{count} in-range polls" in out[0]
