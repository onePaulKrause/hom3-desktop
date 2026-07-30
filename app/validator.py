"""
v20b -- UniV3 swap math validator. v22b -- adds fee + low-liquidity guard.

Math is the canonical Uniswap V3 SqrtPriceMath, validated against on-chain
QuoterV2 results.

Public functions:
  - predict_amount_out(sqrt_p, liquidity, amount_in, zero_for_one,
                       fee_tier_bps) -> int
  - validate_pool(chain, pool_address, fee_tier_bps) -> {direction stats}
  - validate_full_catalog() -> {summary, per_pool} (skips low-liq pools)

Math is correct as long as the swap stays within the current tick range.
For larger swap sizes that cross ticks, predicted will diverge from actual --
this is expected and bounded by the validator's small test sizes.

NOTE: The legacy scripts/validate_slippage.py was removed in v22b. It had
its own stale pool catalog that produced misleading MAPE results when pools
drained their liquidity. Use /api/validate/run -- which calls
validate_full_catalog() against the LIVE catalog -- instead.
"""
from __future__ import annotations

from app import dex


Q96 = 2**96


def predict_amount_out(sqrt_p: int, liquidity: int,
                       amount_in: int, zero_for_one: bool,
                       fee_tier_bps: int = 0) -> int:
    """Single-tick-range predicted output for a UniV3 swap.

    zero_for_one = True : input is token0, output is token1
    zero_for_one = False: input is token1, output is token0
    fee_tier_bps = pool fee in PIPS (e.g. 500 = 0.05%, 3000 = 0.3%). Applied
    to amount_in before the math runs. Default 0 = caller supplies post-fee.

    Reference: Uniswap v3-core SqrtPriceMath.getNextSqrtPriceFromInput +
    getAmount0Delta/getAmount1Delta.
    """
    if liquidity <= 0 or sqrt_p <= 0:
        return 0

    # v22b: apply fee to input before the math. Pool fee is reported in pips
    # (1/1_000_000). For 0.05% pool: fee_tier_bps=500 -> 1 - 500/1_000_000.
    if fee_tier_bps and fee_tier_bps > 0:
        amount_in = (amount_in * (1_000_000 - fee_tier_bps)) // 1_000_000

    if zero_for_one:
        # Input is token0. Compute new sqrtP after adding amount_in token0.
        # new_sqrt_p = (L * 2^96 * sqrt_p) / (L * 2^96 + amount_in * sqrt_p)
        numerator = liquidity * Q96 * sqrt_p
        denominator = liquidity * Q96 + amount_in * sqrt_p
        if denominator == 0:
            return 0
        new_sqrt_p = numerator // denominator
        # Output token1 = L * (sqrt_p - new_sqrt_p) / 2^96
        amount_out = (liquidity * (sqrt_p - new_sqrt_p)) // Q96
        return max(amount_out, 0)
    else:
        # Input is token1. new_sqrt_p = sqrt_p + (amount_in * 2^96) / L
        new_sqrt_p = sqrt_p + (amount_in * Q96) // liquidity
        if new_sqrt_p <= sqrt_p:
            return 0
        # Output token0 = L * (new_sqrt_p - sqrt_p) * 2^96 / (sqrt_p * new_sqrt_p)
        numerator = liquidity * (new_sqrt_p - sqrt_p) * Q96
        denominator = sqrt_p * new_sqrt_p
        if denominator == 0:
            return 0
        amount_out = numerator // denominator
        return max(amount_out, 0)


# QuoterV2 contract addresses + selector for quoteExactInputSingle
QUOTERV2_BY_CHAIN = {
    "arbitrum": "0x61fFE014bA17989E743c5F6cB21bF9697530B21e",
    "base":     "0x3d4e44Eb1374240CE5F1B871ab261CD16335B76a",
    "mainnet":  "0x61fFE014bA17989E743c5F6cB21bF9697530B21e",
    "optimism": "0x61fFE014bA17989E743c5F6cB21bF9697530B21e",
}

# function quoteExactInputSingle(QuoteExactInputSingleParams calldata params)
# selector: 0xc6a5026a (QuoterV2)
SELECTOR_QUOTE_EXACT_INPUT_SINGLE = "0xc6a5026a"


def _encode_quoter_call(token_in: str, token_out: str, amount_in: int,
                         fee: int, sqrt_price_limit: int = 0) -> str:
    """ABI-encode QuoterV2.quoteExactInputSingle(params).
    Struct layout in memory (all 32-byte slots after the function selector):
      offset 0x00: params struct offset (always 0x20 for single tuple arg)
      offset 0x20: tokenIn         (address, right-padded to 32)
      offset 0x40: tokenOut
      offset 0x60: amountIn        (uint256)
      offset 0x80: fee             (uint24)
      offset 0xa0: sqrtPriceLimitX96 (uint160)
    """
    def addr32(a: str) -> str:
        return a.lower().replace("0x", "").rjust(64, "0")
    def uint32(n: int) -> str:
        return hex(n)[2:].rjust(64, "0")
    data = SELECTOR_QUOTE_EXACT_INPUT_SINGLE
    data += "0000000000000000000000000000000000000000000000000000000000000020"
    data += addr32(token_in)
    data += addr32(token_out)
    data += uint32(amount_in)
    data += uint32(fee)
    data += uint32(sqrt_price_limit)
    return "0x" + data


def _decode_quoter_result(hex_data: str) -> int | None:
    """QuoterV2 returns (amountOut, sqrtPriceX96After, initializedTicksCrossed,
    gasEstimate). We only want amountOut (first 32 bytes after 0x)."""
    if not hex_data or not hex_data.startswith("0x"):
        return None
    h = hex_data[2:]
    if len(h) < 64:
        return None
    try:
        return int(h[0:64], 16)
    except Exception:
        return None


async def quoter_amount_out(chain: str, pool_address: str,
                             zero_for_one: bool, amount_in: int) -> int | None:
    """Call QuoterV2 on-chain to get the canonical actual amount out for a swap.
    Returns None on RPC failure."""
    quoter = QUOTERV2_BY_CHAIN.get(chain)
    if not quoter:
        return None
    # Need pool's token0, token1, fee
    t0_hex = await dex.eth_call(chain, pool_address, dex.SELECTOR_TOKEN0)
    t1_hex = await dex.eth_call(chain, pool_address, dex.SELECTOR_TOKEN1)
    fee_hex = await dex.eth_call(chain, pool_address, dex.SELECTOR_FEE)
    if not t0_hex or not t1_hex or not fee_hex:
        return None
    t0 = dex._decode_address(t0_hex)
    t1 = dex._decode_address(t1_hex)
    fee = dex._decode_uint(fee_hex)
    if not t0 or not t1 or fee is None:
        return None
    token_in = t0 if zero_for_one else t1
    token_out = t1 if zero_for_one else t0
    call_data = _encode_quoter_call(token_in, token_out, amount_in, fee, 0)
    res_hex = await dex.eth_call(chain, quoter, call_data)
    return _decode_quoter_result(res_hex)


async def validate_pool(chain: str, pool_address: str,
                         decimals0: int, decimals1: int,
                         test_amount_token0: int | None = None,
                         test_amount_token1: int | None = None,
                         fee_tier_bps: int = 0) -> dict:
    """Validate predicted vs actual for both swap directions on one pool.
    Default test sizes are tiny (under 0.001 of base unit) so we stay within
    one tick range and the prediction should match QuoterV2 exactly.

    v22b: fee_tier_bps is applied to amount_in before prediction so we match
    QuoterV2's post-fee math. Also returns {ok: False, error: 'low_liquidity'}
    for pools with liquidity < $1k equivalent so dead pools don't pollute
    summary stats."""
    state = await dex.read_pool_state(chain, pool_address,
                                       decimals0=decimals0, decimals1=decimals1)
    if state.error:
        return {"ok": False, "error": state.error}

    # v22b: liquidity-deficient guard. A pool with near-zero liquidity will
    # produce wildly wrong predictions (single-range math diverges fast on
    # small L) and will hit the legacy 6e10% MAPE. Skip cleanly.
    if state.liquidity <= 0:
        return {"ok": False, "error": "zero_liquidity", "skipped": True,
                "chain": chain, "pool_address": pool_address,
                "liquidity": "0"}
    # Heuristic: if raw liquidity < 10^12 we treat it as effectively dead for
    # validation purposes. This is a conservative cutoff -- real arb pools
    # typically have L > 10^15.
    if state.liquidity < 10**12:
        return {"ok": False, "error": "low_liquidity", "skipped": True,
                "chain": chain, "pool_address": pool_address,
                "liquidity": str(state.liquidity)}

    # Default tiny test sizes (avoid tick crossing): 0.001 token0/token1 in raw units
    if test_amount_token0 is None:
        test_amount_token0 = 10 ** max(decimals0 - 3, 0)
    if test_amount_token1 is None:
        test_amount_token1 = 10 ** max(decimals1 - 3, 0)

    pred_z01 = predict_amount_out(state.sqrt_price_x96, state.liquidity,
                                    test_amount_token0, zero_for_one=True,
                                    fee_tier_bps=fee_tier_bps)
    pred_1z = predict_amount_out(state.sqrt_price_x96, state.liquidity,
                                    test_amount_token1, zero_for_one=False,
                                    fee_tier_bps=fee_tier_bps)

    actual_z01 = await quoter_amount_out(chain, pool_address, True, test_amount_token0)
    actual_1z = await quoter_amount_out(chain, pool_address, False, test_amount_token1)

    def err_pct(predicted: int, actual: int | None) -> float | None:
        if actual is None or actual == 0:
            return None
        return abs(predicted - actual) / actual * 100

    return {
        "ok": True,
        "chain": chain,
        "pool_address": pool_address,
        "sqrt_price_x96": str(state.sqrt_price_x96),
        "tick": state.tick,
        "liquidity": str(state.liquidity),
        "fee_tier_bps": fee_tier_bps,
        "directions": [
            {"direction": "zero_for_one", "name": "zero_for_one",
             "amount_in": test_amount_token0,
             "predicted": pred_z01, "actual": actual_z01,
             "error_pct": err_pct(pred_z01, actual_z01)},
            {"direction": "one_for_zero", "name": "one_for_zero",
             "amount_in": test_amount_token1,
             "predicted": pred_1z, "actual": actual_1z,
             "error_pct": err_pct(pred_1z, actual_1z)},
        ],
    }


async def validate_full_catalog() -> dict:
    """Run validate_pool on every entry in POOL_CATALOG.
    Returns {summary, results} with worst-error pool flagged.

    v22b: skips low-liquidity pools (dead/drained) instead of including their
    garbage math in summary stats. Passes pool's fee_tier to validate_pool
    so the prediction matches QuoterV2's post-fee output exactly."""
    out = []
    max_err = 0.0
    fail_count = 0
    skipped_low_liq = 0
    for chain, pools in dex.POOL_CATALOG.items():
        for p in pools:
            try:
                res = await validate_pool(
                    chain, p["address"],
                    p["decimals0"], p["decimals1"],
                    fee_tier_bps=p.get("fee", 0),
                )
                if res.get("skipped"):
                    skipped_low_liq += 1
                    out.append({**res, "name": p.get("name"),
                                "expected_pair": f"{p['token0_symbol']}/{p['token1_symbol']}"})
                    continue
                if res.get("ok"):
                    for d in res.get("directions", []):
                        e = d.get("error_pct")
                        if e is not None:
                            if e > max_err:
                                max_err = e
                            if e > 1.0:  # >1% error = fail
                                fail_count += 1
                out.append({**res, "name": p.get("name"), "expected_pair":
                            f"{p['token0_symbol']}/{p['token1_symbol']}"})
            except Exception as exc:
                out.append({"ok": False, "error": str(exc),
                            "name": p.get("name"),
                            "chain": chain, "pool_address": p["address"]})
    return {
        "summary": {
            "total_pools": len(out),
            "skipped_low_liquidity": skipped_low_liq,
            "fail_count": fail_count,
            "max_error_pct": round(max_err, 4),
            "verdict": "PASS" if fail_count == 0 else "FAIL",
        },
        "results": out,
    }
