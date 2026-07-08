import math
from typing import Tuple

# Q96 is 2^96, used for fixed-point math in Uniswap V3
Q96 = 2**96

def tick_to_sqrt_price_x96(tick: int) -> int:
    """
    Computes sqrtPriceX96 from a given tick.
    Equation: sqrtPriceX96 = sqrt(1.0001^tick) * 2^96
    """
    return int(math.sqrt(1.0001 ** tick) * Q96)

def sqrt_price_x96_to_tick(sqrt_price_x96: int) -> int:
    """
    Computes tick from a given sqrtPriceX96.
    Equation: tick = log_{1.0001}((sqrtPriceX96 / 2^96)^2)
    """
    price = (sqrt_price_x96 / Q96) ** 2
    return int(math.log(price, 1.0001))

def human_price_to_tick(human_price: float, decimal_diff: int = 12) -> int:
    """
    Converts a human-readable price to a Uniswap V3 tick.
    By default, assumes Token0 is WETH (18 decimals) and Token1 is USDC (6 decimals).
    decimal_diff = decimals0 - decimals1 = 18 - 6 = 12
    
    Human Price = (Raw Token1 / Raw Token0) * 10^(decimals0 - decimals1)
    Raw Price (P) = Human Price / 10^(decimal_diff)
    tick = log_{1.0001}(P)
    """
    raw_price = human_price / (10 ** decimal_diff)
    return int(math.log(raw_price, 1.0001))

def tick_to_human_price(tick: int, decimal_diff: int = 12) -> float:
    """
    Converts a Uniswap V3 tick back to a human-readable price.
    """
    raw_price = 1.0001 ** tick
    return raw_price * (10 ** decimal_diff)

def get_liquidity_for_amounts(
    sqrt_price_x96: int, 
    sqrt_ratio_a_x96: int, 
    sqrt_ratio_b_x96: int, 
    amount0: int, 
    amount1: int
) -> int:
    """
    Calculates the liquidity provided by a given amount of Token0 and Token1
    given the current pool price and a tick range.
    
    If current price < min price of range: Only token0 is needed.
    If current price > max price of range: Only token1 is needed.
    If in range: Requires a mix of both.
    """
    if sqrt_ratio_a_x96 > sqrt_ratio_b_x96:
        sqrt_ratio_a_x96, sqrt_ratio_b_x96 = sqrt_ratio_b_x96, sqrt_ratio_a_x96

    liquidity = 0
    if sqrt_price_x96 <= sqrt_ratio_a_x96:
        # P <= P_a: position is entirely token0
        liquidity = (amount0 * (sqrt_ratio_a_x96 * sqrt_ratio_b_x96) / Q96) // (sqrt_ratio_b_x96 - sqrt_ratio_a_x96)
    elif sqrt_price_x96 < sqrt_ratio_b_x96:
        # P_a < P < P_b: position is a mix of token0 and token1
        liquidity0 = (amount0 * (sqrt_price_x96 * sqrt_ratio_b_x96) / Q96) // (sqrt_ratio_b_x96 - sqrt_price_x96)
        liquidity1 = (amount1 * Q96) // (sqrt_price_x96 - sqrt_ratio_a_x96)
        liquidity = int(min(liquidity0, liquidity1))
    else:
        # P >= P_b: position is entirely token1
        liquidity = (amount1 * Q96) // (sqrt_ratio_b_x96 - sqrt_ratio_a_x96)

    return int(liquidity)

def get_amounts_for_liquidity(
    sqrt_price_x96: int, 
    sqrt_ratio_a_x96: int, 
    sqrt_ratio_b_x96: int, 
    liquidity: int
) -> Tuple[int, int]:
    """
    Calculates the required amounts of Token0 and Token1 given a target liquidity
    and the current pool price.
    """
    if sqrt_ratio_a_x96 > sqrt_ratio_b_x96:
        sqrt_ratio_a_x96, sqrt_ratio_b_x96 = sqrt_ratio_b_x96, sqrt_ratio_a_x96

    amount0 = 0
    amount1 = 0

    if sqrt_price_x96 <= sqrt_ratio_a_x96:
        # P <= P_a: requires only token0
        amount0 = int((liquidity * Q96 * (sqrt_ratio_b_x96 - sqrt_ratio_a_x96)) / (sqrt_ratio_b_x96 * sqrt_ratio_a_x96))
    elif sqrt_price_x96 < sqrt_ratio_b_x96:
        # P_a < P < P_b: requires both
        amount0 = int((liquidity * Q96 * (sqrt_ratio_b_x96 - sqrt_price_x96)) / (sqrt_price_x96 * sqrt_ratio_b_x96))
        amount1 = int((liquidity * (sqrt_price_x96 - sqrt_ratio_a_x96)) / Q96)
    else:
        # P >= P_b: requires only token1
        amount1 = int((liquidity * (sqrt_ratio_b_x96 - sqrt_ratio_a_x96)) / Q96)

    return amount0, amount1

def apply_slippage(amount: int, slippage_bps: int, is_min: bool = True) -> int:
    """
    Applies slippage (in basis points) to an amount.
    If is_min=True, decreases the amount (used for minimum acceptable output).
    If is_min=False, increases the amount (used for maximum acceptable input).
    """
    if is_min:
        return int(amount * (10000 - slippage_bps) / 10000)
    else:
        return int(amount * (10000 + slippage_bps) / 10000)

def nearest_usable_tick(tick: int, tick_spacing: int) -> int:
    """
    Rounds a tick to the nearest usable tick given the pool's tick spacing.
    """
    rounded = round(tick / tick_spacing) * tick_spacing
    # Uniswap V3 tick limits
    MAX_TICK = 887272
    MIN_TICK = -887272
    if rounded < MIN_TICK:
        rounded += tick_spacing
    elif rounded > MAX_TICK:
        rounded -= tick_spacing
    return rounded
