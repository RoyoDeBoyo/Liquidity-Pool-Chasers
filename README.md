# Liquidity Pool Chasers

An automated market-making bot that provides concentrated liquidity for the
ETH/USDC pool on Uniswap v3 (Base network), and rebalances its position
whenever price moves out of range.

**This repository is a showcase, not the bot.** It contains only the
observability / data-analysis layer: the code that turns the bot's raw
activity log into something a human can actually read, plus the Uniswap v3
math helpers that support it. The core trading logic — the execution loop,
the on-chain client, the rebalancing/sizing strategy, wallet handling, and
all credentials — is kept in a private repository and is **not** included
here.

## What's in here

| File | Purpose |
|---|---|
| [`math_utils.py`](math_utils.py) | Pure Uniswap v3 math: tick ⇄ `sqrtPriceX96` ⇄ human price conversions, liquidity/amount calculations, slippage, tick rounding. No I/O, no secrets — just the concentrated-liquidity formulas every LP tool needs. |
| [`compact_log.py`](compact_log.py) | Collapses the bot's repetitive "still in range" heartbeat (which is ~98% of the raw log by line count) into single summary lines, while preserving every rebalance, swap, mint, warning and error verbatim. |
| [`weekly_report.py`](weekly_report.py) | Orchestrator that compacts the log and drives an LLM (via the `claude` CLI) to turn it into a polished PDF operations report — executive summary, key metrics, fee performance, event timeline, and an incidents section. |
| [`bot.compact.log`](bot.compact.log) | **Synthetic** sample output of `compact_log.py` — a week of fabricated bot activity used to demo the report generation below. |
| [`reports/`](reports/) | Sample PDF report generated from the synthetic log above. |

## The synthetic data

The bot writes a plaintext log line per polling cycle
(`bot.log`), which `compact_log.py` compacts into `bot.compact.log` for
reporting. To demonstrate the pipeline without exposing real trading
history, [`bot.compact.log`](bot.compact.log) in this repo was generated
from a **fabricated week of activity** (fake tick/price walk, fake tx
hashes, fake NFT token IDs) run through the same `compact` function used in
production — so the format, structure and event types are exactly what the
real bot produces, but no line in it corresponds to a real transaction. No
raw `bot.log` is published, synthetic or otherwise, since the compacted
format is the only thing the reporting pipeline (and this showcase) needs.

## Generating the sample report

The included [`reports/`](reports/) PDF was produced by running:

```bash
python weekly_report.py --report-only bot.compact.log --no-discord
```

This reads the compacted log, prompts an LLM with the event vocabulary it
will encounter (mints, rebalances, swaps, fee collections, account-value
snapshots, errors), and has it write + execute a small `reportlab` generator
script — sandboxed to the `reports/` directory — that produces a
corporate-style operations report: title page, key-metrics table, fee
breakdown, chronological event timeline, and an errors/incidents section.

## Running it yourself

```bash
python compact_log.py bot.compact.log -   # inspect the compaction logic on the sample log
python weekly_report.py --report-only bot.compact.log --no-discord
```

These three files have no third-party dependencies of their own (standard
library only). To actually generate a PDF you'll also need the
[`claude` CLI](https://docs.claude.com/en/docs/claude-code) on your `PATH`,
and `reportlab` installed in whatever environment `claude` runs in (it's the
library the LLM is instructed to use for rendering the PDF).

# Licence

All rights reserved