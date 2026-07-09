#!/usr/bin/env python3
"""Generate a synthetic, full uncompressed bot.log for demoing the reporting
pipeline (compact_log.py / weekly_report.py) without any real trading history.

The bot polls the pool once a minute and logs one of two things each cycle:
  - while the position is in range: a 3-line heartbeat (Current Pool Tick /
    Position active and in range / Sleeping for 60 seconds...) -- this is the
    ~98% of the log that compact_log.py collapses.
  - once price walks out of the position's bounds: a rebalance sequence that
    closes the old position, collects fees, optionally swaps to rebalance
    token ratios, and mints a new one -- occasionally failing with an
    "in-flight transaction limit" RPC error and retrying, exactly like the
    real bot.

Every price, tick, tx hash, token ID and balance is fabricated by a seeded
random walk; no line corresponds to any real transaction.

Usage:
    python generate_bot_log.py --days N [--out bot.log] [--start "YYYY-MM-DD HH:MM:SS"] [--seed 42]
"""
import argparse
import random
from datetime import datetime, timedelta

from math_utils import tick_to_human_price

TICK_SPACING_HALF_WIDTH = 220   # position bounds are always current_tick +/- this
TICK_STEP_STD = 6               # per-minute random-walk std dev, in ticks
POLL_SECONDS = 60
ERROR_PROB = 0.05                # chance a rebalance attempt hits the RPC error
FORCE_WARNING_PROB = 0.65        # chance "Position is OUT OF BOUNDS..." is logged
SWAP_SKIP_PROB = 0.35            # chance balances are close enough to skip the swap

TRACEBACK = '''Traceback (most recent call last):
  File "main.py", line 244, in main
    tx_mint, new_token_id, gas_mint = client.mint_position(
  File "uniswap_client.py", line 176, in mint_position
    tx_hash, gas_mint = self._sign_and_send(tx)
  File "uniswap_client.py", line 219, in _sign_and_send
    tx_hash = self.w3.eth.send_raw_transaction(signed_tx.rawTransaction)
ValueError: {'code': -32000, 'message': 'in-flight transaction limit reached for delegated accounts'}
'''


class Clock:
    def __init__(self, start):
        self.now = start

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)
        return self.now

    def stamp(self):
        return self.now.strftime("%Y-%m-%d %H:%M:%S,") + f"{self.now.microsecond // 1000:03d}"


def tx_hash(rng):
    return "0x" + "".join(rng.choice("0123456789abcdef") for _ in range(64))


def line(clock, level, msg):
    return f"{clock.stamp()} - {level} - {msg}\n"


def gen_rebalance(clock, rng, tick, price, token_id, bounds, wallet, is_initial):
    """Yield the log lines for one full rebalance (or the initial mint)."""
    lo, hi = bounds

    if not is_initial:
        yield line(clock, "WARNING", f"Price out of bounds! Current: {tick}. Bounds: [{lo}, {hi}]")
        clock.advance(rng.uniform(0.3, 1.2))
        if rng.random() < FORCE_WARNING_PROB:
            yield line(clock, "WARNING",
                       "Position is OUT OF BOUNDS. Forcing rebalance despite low fees to restore active liquidity.")
            clock.advance(rng.uniform(0.3, 1.2))

    yield line(clock, "INFO", "--- REBALANCE TRIGGERED ---")
    clock.advance(rng.uniform(0.8, 1.6))

    gas = rng.uniform(0.000004, 0.000009)
    yield line(clock, "INFO", f"Estimated Rebalance Gas Cost: {gas:.6f} ETH")
    clock.advance(rng.uniform(0.8, 1.6))

    if not is_initial and rng.random() < ERROR_PROB:
        yield line(clock, "ERROR",
                   "Error in execution loop: {'code': -32000, "
                   "'message': 'in-flight transaction limit reached for delegated accounts'}")
        yield TRACEBACK
        clock.advance(POLL_SECONDS)
        # Retry: same tick/bounds, no forcing-warning line this time.
        yield line(clock, "INFO", f"Current Pool Tick: {tick} | Price: ~{price:.2f} USDC/WETH")
        clock.advance(rng.uniform(0.3, 1.0))
        yield line(clock, "WARNING", f"Price out of bounds! Current: {tick}. Bounds: [{lo}, {hi}]")
        clock.advance(rng.uniform(0.3, 1.2))
        yield line(clock, "INFO", "--- REBALANCE TRIGGERED ---")
        clock.advance(rng.uniform(0.8, 1.6))
        yield line(clock, "INFO", f"Estimated Rebalance Gas Cost: {gas:.6f} ETH")
        clock.advance(rng.uniform(0.8, 1.6))

    fee_weth = fee_usdc = fee_eth = 0.0
    if not is_initial:
        fee_val = rng.uniform(0.00004, 0.0001)
        yield line(clock, "INFO", f"Approx Accrued Fees Value: {fee_val:.6f} ETH")
        clock.advance(rng.uniform(0.4, 1.2))

        yield line(clock, "INFO", f"Decreasing 100% liquidity for token {token_id}...")
        clock.advance(rng.uniform(0.8, 1.6))
        yield line(clock, "INFO", f"Decrease Liquidity TX: {tx_hash(rng)}")
        clock.advance(rng.uniform(0.6, 1.4))

        yield line(clock, "INFO", f"Collecting fees for token {token_id}...")
        clock.advance(rng.uniform(0.8, 1.6))
        yield line(clock, "INFO", f"Collect Fees TX: {tx_hash(rng)}")

        fee_weth = rng.uniform(0.00002, 0.0005)
        fee_usdc = rng.uniform(0.03, 0.6)
        fee_eth = fee_weth + fee_usdc / price
        yield line(clock, "INFO",
                   f"Fees earned on closed position {token_id}: "
                   f"{fee_weth:.8f} WETH + {fee_usdc:.4f} USDC (~{fee_eth:.6f} ETH)")
        clock.advance(rng.uniform(4.0, 6.0))

        wallet["weth"] += fee_weth
        wallet["usdc"] += fee_usdc

    yield line(clock, "INFO", "Waiting for RPC nodes to sync balances...")
    clock.advance(rng.uniform(0.8, 1.6))

    yield line(clock, "INFO", f"Current balances - WETH: {wallet['weth']:.4f}, USDC: {wallet['usdc']:.2f}")
    clock.advance(rng.uniform(0.1, 0.4))

    target_weth = wallet["weth"] * rng.uniform(0.95, 1.05)
    yield line(clock, "INFO", f"Targeting ~{target_weth:.4f} WETH balance for symmetric mint.")
    clock.advance(rng.uniform(0.6, 1.4))

    if rng.random() < SWAP_SKIP_PROB:
        yield line(clock, "INFO", "Balances are roughly symmetric, skipping swap.")
    else:
        if wallet["weth"] < target_weth:
            amt = rng.uniform(0.5, 2.5)
            wallet["usdc"] -= amt
            wallet["weth"] += amt / price
            yield line(clock, "INFO", f"Swapping {amt:.2f} USDC to WETH...")
        else:
            amt = rng.uniform(0.0005, 0.002)
            wallet["weth"] -= amt
            wallet["usdc"] += amt * price
            yield line(clock, "INFO", f"Swapping {amt:.4f} WETH to USDC...")
        clock.advance(rng.uniform(0.8, 1.6))
        yield line(clock, "INFO", f"Swap TX: {tx_hash(rng)}")

    clock.advance(rng.uniform(2.0, 3.0))
    yield line(clock, "INFO", "Waiting for RPC nodes to sync balances after swap...")
    clock.advance(rng.uniform(0.8, 1.6))

    yield line(clock, "INFO", f"Minting new position from tick {lo} to {hi}...")
    clock.advance(rng.uniform(0.6, 1.4))
    yield line(clock, "INFO", f"Mint TX: {tx_hash(rng)}")
    clock.advance(rng.uniform(0.1, 0.4))

    new_token_id = token_id + rng.randint(400, 2000)
    yield line(clock, "INFO", f"Successfully minted new NFT: {new_token_id}")

    if not is_initial:
        clock.advance(rng.uniform(0.1, 1.2))
        in_pos_weth = rng.uniform(0.005, 0.02)
        in_pos_usdc = rng.uniform(10, 25)
        total_eth = wallet["weth"] + wallet["native"] + in_pos_weth + in_pos_usdc / price
        yield line(clock, "INFO",
                   f"Account Value | Wallet: {wallet['weth']:.4f} WETH + {wallet['usdc']:.2f} USDC "
                   f"+ {wallet['native']:.6f} ETH(native) | In-Position: {in_pos_weth:.4f} WETH + "
                   f"{in_pos_usdc:.2f} USDC | TOTAL: {total_eth:.6f} ETH (~${total_eth * price:.2f})")
        clock.advance(rng.uniform(0.4, 1.0))
        yield line(clock, "INFO", "Alert notification sent successfully.")
        clock.advance(rng.uniform(0.5, 1.2))

    yield line(clock, "INFO", "Sleeping for 60 seconds...")

    return new_token_id


def generate(days, start, seed, out_path):
    rng = random.Random(seed)
    clock = Clock(start)
    end = start + timedelta(days=days)

    wallet = {
        "weth": rng.uniform(0.015, 0.025),
        "usdc": rng.uniform(25, 45),
        "native": rng.uniform(0.012, 0.02),
    }

    tick = rng.randint(-202200, -201600)
    price = tick_to_human_price(tick)
    token_id = rng.randint(5200000, 5210000)
    lo, hi = tick - TICK_SPACING_HALF_WIDTH, tick + TICK_SPACING_HALF_WIDTH

    with open(out_path, "w") as f:
        f.write(line(clock, "INFO", "Starting LP-Trade Bot on Base Network"))
        clock.advance(rng.uniform(0.3, 0.8))
        f.write(line(clock, "INFO", "No active token ID found. Will perform initial mint."))
        clock.advance(rng.uniform(0.6, 1.2))
        f.write(line(clock, "INFO", f"Current Pool Tick: {tick} | Price: ~{price:.2f} USDC/WETH"))
        clock.advance(rng.uniform(0.4, 1.0))
        token_id = yield_and_get(
            f, gen_rebalance(clock, rng, tick, price, token_id, (lo, hi), wallet, is_initial=True)
        )
        clock.advance(POLL_SECONDS)

        cycles = 0
        while clock.now < end:
            tick += round(rng.gauss(0, TICK_STEP_STD))
            price = tick_to_human_price(tick)

            if lo <= tick <= hi:
                f.write(line(clock, "INFO", f"Current Pool Tick: {tick} | Price: ~{price:.2f} USDC/WETH"))
                clock.advance(rng.uniform(0.1, 0.4))
                f.write(line(clock, "INFO", f"Position active and in range. Bounds: [{lo}, {hi}]."))
                clock.advance(rng.uniform(0.3, 0.8))
                f.write(line(clock, "INFO", f"Sleeping for {POLL_SECONDS} seconds..."))
                clock.advance(POLL_SECONDS)
            else:
                f.write(line(clock, "INFO", f"Current Pool Tick: {tick} | Price: ~{price:.2f} USDC/WETH"))
                clock.advance(rng.uniform(0.3, 1.0))
                lo, hi = tick - TICK_SPACING_HALF_WIDTH, tick + TICK_SPACING_HALF_WIDTH
                token_id = yield_and_get(
                    f, gen_rebalance(clock, rng, tick, price, token_id, (lo, hi), wallet, is_initial=False)
                )
                clock.advance(POLL_SECONDS)

            cycles += 1
            # Rare crash/restart: doesn't touch the open position.
            if rng.random() < 1e-5:
                f.write(line(clock, "INFO", "Starting LP-Trade Bot on Base Network"))
                clock.advance(rng.uniform(0.3, 0.8))


def yield_and_get(f, gen):
    """Write every yielded line to f and return the generator's return value."""
    result = None
    try:
        while True:
            f.write(next(gen))
    except StopIteration as stop:
        result = stop.value
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--days", type=int, required=True, help="Number of days of activity to generate")
    parser.add_argument("--out", default="bot.log", help="Output path (default: bot.log)")
    parser.add_argument("--start", default=None, metavar="'YYYY-MM-DD HH:MM:SS'",
                        help="Timestamp of the first line (default: now - --days)")
    parser.add_argument("--seed", type=int, default=42, help="RNG seed for reproducibility (default: 42)")
    args = parser.parse_args()

    if args.days <= 0:
        parser.error("--days must be positive")

    start = (datetime.strptime(args.start, "%Y-%m-%d %H:%M:%S") if args.start
             else datetime.now().replace(microsecond=0) - timedelta(days=args.days))

    generate(args.days, start, args.seed, args.out)
    print(f"Wrote {args.days} days of synthetic activity to {args.out}")


if __name__ == "__main__":
    main()
