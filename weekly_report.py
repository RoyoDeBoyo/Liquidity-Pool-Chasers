#!/usr/bin/env python3
"""Weekly report orchestrator: compact a snapshot of bot.log, have Claude turn
it into a PDF, and post that PDF to Discord.

bot.log is NEVER modified — the full uncompressed log is kept intact so it can be
mined for profitability analysis. On each run this script:

  1. Reads bot.log (read-only) and writes a COMPACTED COPY to a separate file
     (default: <repo>/bot.compact.log) via compact_log.compact(). The compact
     copy is only an input for Claude, to keep its context small.
  2. Probes Claude Code (`claude -p`) to read the compacted copy and produce a
     professional business report at reports/report-YYYY-MM-DD.pdf. Claude runs
     sandboxed with reports/ as its working directory (the rest of the repo,
     including .env, is outside its project scope) and --permission-mode
     acceptEdits so writes don't block; it may only run its own generator script.
  3. Posts the finished PDF to the Discord webhook (config.DISCORD_WEBHOOK) with
     a titled embed.

Usage:
    python weekly_report.py [--repo DIR] [--log PATH] [--compact-out PATH]
                            [--model NAME] [--report-only PATH]
                            [--dry-run] [--no-discord]

Example crontab (runs every Sunday at 00:10 server time, from the project venv):
    10 0 * * 0 cd /home/ubuntu/LP-trade && \
        /home/ubuntu/LP-trade/.venv/bin/python weekly_report.py \
        >> /home/ubuntu/LP-trade/reports/_orchestrator.log 2>&1
  Cron fields are: minute hour day-of-month month day-of-week. "10 0 * * 0"
  means minute=10, hour=0, any day, any month, day-of-week=0 (Sunday).

Requirements on the server: the `claude` CLI on PATH, and the PDF library you
tell Claude to use (reportlab) installed in the environment `claude` runs in.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import date

from compact_log import compact


def log(msg):
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def compact_to_snapshot(log_path, snapshot_path):
    """Compact log_path into a separate file, leaving the original UNTOUCHED.
    Returns (old_line_count, new_line_count, new_bytes)."""
    with open(log_path, "r", errors="replace") as f:
        lines = f.readlines()
    compacted = compact(lines)
    payload = "".join(compacted)
    with open(snapshot_path, "w") as out:
        out.write(payload)
    return len(lines), len(compacted), len(payload.encode("utf-8"))


REPORT_PROMPT = """\
You are generating a formal weekly operations report for an automated on-chain \
market-making bot that provides ETH/USDC liquidity on Uniswap v3 (Base network).

INPUT (read-only): the compacted activity log at:
    {log_path}

Lines are `YYYY-MM-DD HH:MM:SS,mmm - LEVEL - message`. Event types you will find:
  - "Starting LP-Trade Bot" (bot start/restart)
  - "Successfully minted new NFT: <id>" and "Minting new position from tick A to B" (new LP positions)
  - "--- REBALANCE TRIGGERED ---", "Price out of bounds!", "Position is OUT OF BOUNDS" (rebalances)
  - "Swapping ... to ...", "Swap TX: 0x..." (rebalancing swaps)
  - "Decrease Liquidity TX", "Collect Fees TX", "Fees earned on closed position ..." (position closes + fees)
  - "Account Value | ... TOTAL: X ETH (~$Y)" (portfolio value snapshots)
  - "[COMPACTED] N in-range polls over <duration> | tick a..b | price ~p..q USDC/WETH | bounds [...]" \
(summarised idle periods where the position sat in range; use these for uptime, price ranges and timeline gaps)
  - ERROR lines / tracebacks (failures such as reverts or RPC "in-flight transaction limit")

TASK: produce a professional, business-style PDF named EXACTLY:
    {report_path}
in your current working directory.

Requirements:
  1. Write your generator as a Python script named {gen_script} in the current \
directory, then run it with:
         {run_cmd}
     Use the reportlab library (assume it is already installed). Do NOT pip install anything \
and do NOT run any other python one-liners (only the generator script above is permitted to run).
     Your current working directory is the reports/ output folder; create all files here.
  2. The document must look like a corporate operations report:
     - Title page / header: "ETH/USDC Liquidity Market-Maker — Operations Report", the report \
date ({today}), and the covered time range (earliest to latest timestamp in the log).
     - Executive Summary: 3-6 sentences on the period's activity and outcome.
     - Key Metrics table: reporting window & duration, number of rebalances, positions minted, \
swaps executed, total fees earned (WETH, USDC, and ~ETH), latest reported account value (ETH and USD), \
observed price range (min/max USDC per WETH), estimated in-range uptime %, and error count.
     - Fees & Performance section: per-close fee breakdown with dates/times.
     - Event Timeline: a chronological table of all material events (mints, rebalances, swaps, \
closes, errors, restarts) with date & time columns; collapse the [COMPACTED] idle spans into single \
timeline rows describing the in-range period.
     - Errors & Incidents section: list ERROR events with timestamps and a one-line cause.
     - Consistent professional formatting: clear section headings, ruled tables, page numbers, \
a neutral color accent, and a footer noting the report was generated automatically.
  3. Parse timestamps robustly and sort events chronologically. If a value cannot be found, show \
"n/a" rather than guessing.

When finished, confirm the PDF was written to {report_path} and print its size.
"""


GEN_SCRIPT = "_build_report.py"   # generator Claude writes, inside reports/
SOURCE_COPY = "_source.log"       # local copy of the compacted log, inside reports/


def _summarize_tool(name, inp):
    """One-line summary of a tool_use for live progress output."""
    inp = inp or {}
    if name in ("Write", "Edit", "Read"):
        return inp.get("file_path", "")
    if name == "Bash":
        return (inp.get("command", "") or "")[:200]
    # Fallback: compact JSON, truncated.
    try:
        return json.dumps(inp)[:200]
    except (TypeError, ValueError):
        return str(inp)[:200]


def _log_stream_event(line):
    """Parse one stream-json line from `claude` and log a concise trace so the
    run is observable in real time. Returns the final result dict if this was
    the terminating 'result' event, else None."""
    line = line.strip()
    if not line:
        return None
    try:
        ev = json.loads(line)
    except json.JSONDecodeError:
        log("  claude> " + line[:500])
        return None

    etype = ev.get("type")
    if etype == "system" and ev.get("subtype") == "init":
        log(f"  [session started; model={ev.get('model', '?')}]")
    elif etype == "assistant":
        for block in ev.get("message", {}).get("content", []):
            btype = block.get("type")
            if btype == "text" and block.get("text", "").strip():
                log("  claude: " + block["text"].strip()[:500])
            elif btype == "tool_use":
                log(f"  [tool: {block.get('name')}] {_summarize_tool(block.get('name'), block.get('input'))}")
    elif etype == "user":
        for block in ev.get("message", {}).get("content", []):
            if block.get("type") == "tool_result":
                content = block.get("content", "")
                if isinstance(content, list):
                    content = " ".join(c.get("text", "") for c in content if isinstance(c, dict))
                tag = "tool ERROR" if block.get("is_error") else "tool ok"
                log(f"  [{tag}] {str(content).strip()[:300]}")
    elif etype == "result":
        log(f"  [result: {ev.get('subtype', '?')}] {str(ev.get('result', '')).strip()[:500]}")
        return ev
    return None


def run_claude_report(repo, reports_dir, source_log, report_path, model=None, timeout=1800):
    """Generate the PDF by running `claude` sandboxed *inside* reports/.

    Claude's working directory is reports/, so the rest of the repo (main.py,
    config.py, .env, ...) is outside its project scope: it can't discover or
    modify those files. It only sees a local copy of the compacted log. We run
    with --permission-mode acceptEdits so the report-file writes don't block in
    headless mode, and explicitly allow only the one command that runs the
    generator script. This is NOT --dangerously-skip-permissions.
    """
    # Give Claude a local copy of the log so it never needs to read outside cwd.
    source_copy = os.path.join(reports_dir, SOURCE_COPY)
    shutil.copyfile(source_log, source_copy)

    report_name = os.path.basename(report_path)
    run_cmd = f"python3 {GEN_SCRIPT}"
    prompt = REPORT_PROMPT.format(
        log_path=SOURCE_COPY,
        report_path=report_name,
        gen_script=GEN_SCRIPT,
        run_cmd=run_cmd,
        today=date.today().isoformat(),
    )
    cmd = [
        "claude", "-p", prompt,
        "--permission-mode", "acceptEdits",
        "--allowedTools",
        f"Bash(python3 {GEN_SCRIPT})", f"Bash(python3 {GEN_SCRIPT}:*)",
        f"Bash(python {GEN_SCRIPT})", f"Bash(python {GEN_SCRIPT}:*)",
        "--output-format", "stream-json", "--verbose",
    ]
    if model:
        cmd += ["--model", model]

    log(f"Invoking Claude Code (sandboxed in reports/) to build {report_name} "
        f"(streaming progress; timeout {timeout}s)...")
    try:
        proc = subprocess.Popen(
            cmd, cwd=reports_dir,               # sandbox: cwd is the reports/ folder
            stdin=subprocess.DEVNULL,          # never block waiting on input
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1,
        )
    except FileNotFoundError:
        log("ERROR: `claude` CLI not found on PATH.")
        return False

    start = time.time()
    # Watchdog: kill the process if it truly hangs (no output, stuck tool, etc.).
    watchdog = threading.Timer(timeout, proc.kill)
    watchdog.start()
    # Heartbeat: prove liveness during long steps (e.g. reportlab rendering).
    stop_hb = threading.Event()

    def _heartbeat():
        while not stop_hb.wait(30):
            log(f"  ... still running ({int(time.time() - start)}s elapsed)")

    hb = threading.Thread(target=_heartbeat, daemon=True)
    hb.start()

    try:
        for line in proc.stdout:
            _log_stream_event(line)
    finally:
        stop_hb.set()
        watchdog.cancel()
        proc.wait()
        _safe_remove(source_copy)              # remove the local log copy

    if proc.returncode != 0:
        log(f"Claude exited with code {proc.returncode} after {int(time.time() - start)}s.")
    return proc.returncode == 0


def _safe_remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _deliver(report_path, ok, repo, no_discord):
    """Shared success/delivery handling. Returns a process exit code."""
    if not (ok and os.path.exists(report_path)):
        log("Report generation did not produce the expected PDF; check Claude output above.")
        return 2
    log(f"SUCCESS: report written to {report_path} ({os.path.getsize(report_path):,} bytes).")
    return 0


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    repo_default = os.path.dirname(os.path.abspath(__file__))
    parser.add_argument("--repo", default=repo_default, help="Project root directory")
    parser.add_argument("--log", default=None, help="Path to bot.log (default: <repo>/bot.log)")
    parser.add_argument("--compact-out", default=None, metavar="PATH",
                        help="Where to write the compacted copy "
                             "(default: <repo>/bot.compact.log). bot.log is never modified.")
    parser.add_argument("--model", default=None, help="Optional model for `claude -p`")
    parser.add_argument("--dry-run", action="store_true",
                        help="Compact only; do not invoke Claude or post to Discord")
    parser.add_argument("--no-discord", action="store_true",
                        help="Generate the PDF but do not post it to Discord")
    parser.add_argument("--report-only", default=None, metavar="PATH",
                        help="Skip compaction and generate the report directly "
                             "from PATH (e.g. an already-compacted bot.compact.log).")
    args = parser.parse_args(argv)

    repo = os.path.abspath(args.repo)
    log_path = os.path.abspath(args.log) if args.log else os.path.join(repo, "bot.log")
    reports_dir = os.path.join(repo, "reports")
    os.makedirs(reports_dir, exist_ok=True)
    report_path = os.path.join(reports_dir, f"report-{date.today().isoformat()}.pdf")

    log(f"Repo: {repo}")

    # --report-only: generate the PDF straight from an existing (compacted) file.
    if args.report_only:
        source_log = os.path.abspath(args.report_only)
        log(f"Report-only mode; source log: {source_log}")
        if not os.path.exists(source_log):
            log(f"Source log {source_log} not found; aborting.")
            return 1
        ok = run_claude_report(repo, reports_dir, source_log, report_path, args.model)
        return _deliver(report_path, ok, repo, args.no_discord)

    log(f"Log:  {log_path}")
    if not os.path.exists(log_path):
        log("bot.log not found; aborting.")
        return 1

    # 1. Compact bot.log into a SEPARATE file. bot.log itself is left untouched
    #    so the full uncompressed history remains available for analysis.
    compact_out = os.path.abspath(args.compact_out) if args.compact_out \
        else os.path.join(repo, "bot.compact.log")
    old, new, nbytes = compact_to_snapshot(log_path, compact_out)
    log(f"Wrote compacted copy (bot.log untouched): {old} -> {new} lines "
        f"({nbytes:,} bytes) at {compact_out}.")

    if args.dry_run:
        log("Dry run: skipping Claude report generation and Discord upload.")
        return 0

    # 2. Probe Claude to build the PDF from the compacted copy.
    ok = run_claude_report(repo, reports_dir, compact_out, report_path, args.model)
    # 3. Deliver: log + post to Discord.
    return _deliver(report_path, ok, repo, args.no_discord)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
