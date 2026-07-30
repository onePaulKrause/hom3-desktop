"""
v17 -- DEX foundation layer.

Pure-fetch tools for on-chain data. No swap math, no validation logic, just
reliable reads that other modules consume.

What's here:
  - JSON-RPC client with multi-endpoint failover per chain
  - UniV3 pool state reader (slot0 + liquidity in 2 calls)
  - Gas oracle (current gas in gwei + USD-equivalent for typical swap)
  - CoinGecko price reference (anchor "fair" prices)
  - Pool catalog (well-known pools on Arbitrum/Base/Mainnet)

What's NOT here (saved for later):
  - Swap math / slippage prediction (validator territory)
  - Cross-DEX arb scoring (scanner territory)
  - Trade execution (engine territory)
  - Paper-trading ledger (post-validator)

Public RPC endpoints used (no auth required):
  - Arbitrum:  arbitrum-one-rpc.publicnode.com (+ fallbacks)
  - Base:      base-rpc.publicnode.com
  - Mainnet:   ethereum-rpc.publicnode.com
  - Optimism:  optimism-rpc.publicnode.com
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from decimal import Decimal, getcontext
from typing import Any

import httpx
from app.net import guarded_async_client, guarded_client

getcontext().prec = 80


# =============================================================================
# RPC config per chain - public endpoints, tried in order
# =============================================================================

CHAINS = {
    "arbitrum": {
        "name": "Arbitrum One",
        "chain_id": 42161,
        "rpcs": [
            "https://arbitrum-one-rpc.publicnode.com",
            "https://arb1.arbitrum.io/rpc",
            "https://arbitrum.drpc.org",
        ],
        "explorer": "https://arbiscan.io",
        "native_symbol": "ETH",
    },
    "base": {
        "name": "Base",
        "chain_id": 8453,
        "rpcs": [
            "https://base-rpc.publicnode.com",
            "https://mainnet.base.org",
            "https://base.drpc.org",
        ],
        "explorer": "https://basescan.org",
        "native_symbol": "ETH",
    },
    "mainnet": {
        "name": "Ethereum Mainnet",
        "chain_id": 1,
        "rpcs": [
            "https://ethereum-rpc.publicnode.com",
            "https://eth.drpc.org",
            "https://rpc.ankr.com/eth",
        ],
        "explorer": "https://etherscan.io",
        "native_symbol": "ETH",
    },
    "optimism": {
        "name": "Optimism",
        "chain_id": 10,
        "rpcs": [
            "https://optimism-rpc.publicnode.com",
            "https://mainnet.optimism.io",
            "https://optimism.drpc.org",
        ],
        "explorer": "https://optimistic.etherscan.io",
        "native_symbol": "ETH",
    },
}


# =============================================================================
# JSON-RPC client with failover
# =============================================================================

async def rpc_call(chain: str, method: str, params: list,
                   timeout: float = 8.0) -> dict | None:
    """Make an RPC call, trying each endpoint in order. Returns parsed result
    or None on total failure."""
    cfg = CHAINS.get(chain)
    if not cfg:
        return None
    payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    for url in cfg["rpcs"]:
        try:
            async with guarded_async_client(timeout=timeout) as client:
                r = await client.post(url, json=payload,
                                      headers={"Content-Type": "application/json"})
            if r.status_code != 200:
                continue
            data = r.json()
            if "error" in data:
                # Most RPC errors are pool-specific, not endpoint-specific.
                # Don't retry on different endpoint; return error structure.
                return {"error": data["error"]}
            if "result" in data:
                return {"result": data["result"], "endpoint": url}
        except Exception:
            continue
    return None


async def eth_call(chain: str, to: str, data: str) -> str | None:
    """Generic eth_call. Returns hex result or None."""
    res = await rpc_call(chain, "eth_call", [
        {"to": to, "data": data}, "latest"
    ])
    if not res or "result" not in res:
        return None
    return res["result"]


async def eth_gas_price(chain: str) -> int | None:
    """Returns gas price in wei."""
    res = await rpc_call(chain, "eth_gasPrice", [])
    if not res or "result" not in res:
        return None
    try:
        return int(res["result"], 16)
    except Exception:
        return None


# =============================================================================
# UniV3 pool reader (slot0 + liquidity)
# =============================================================================

# Function selectors (first 4 bytes of keccak256(signature))
SELECTOR_SLOT0     = "0x3850c7bd"   # slot0()
SELECTOR_LIQUIDITY = "0x1a686502"   # liquidity()
SELECTOR_TOKEN0    = "0x0dfe1681"   # token0()
SELECTOR_TOKEN1    = "0xd21220a7"   # token1()
SELECTOR_FEE       = "0xddca3f43"   # fee()

Q96 = Decimal(2) ** 96


@dataclass
class PoolState:
    chain: str
    address: str
    token0_addr: str = ""
    token1_addr: str = ""
    fee_tier: int = 0
    sqrt_price_x96: int = 0
    tick: int = 0
    liquidity: int = 0
    # Resolved when token metadata is supplied
    token0_symbol: str = ""
    token1_symbol: str = ""
    decimals0: int = 0
    decimals1: int = 0
    # Derived
    price_token1_per_token0: float = 0.0   # how much token1 = 1 token0 (raw, no decimals adj)
    price_human: float = 0.0               # human-readable: token1/token0 with decimals applied
    error: str = ""


def _decode_slot0(hex_data: str) -> tuple[int, int] | None:
    """slot0 returns: (sqrtPriceX96 uint160, tick int24, observationIndex,
                       observationCardinality, observationCardinalityNext,
                       feeProtocol, unlocked).
    We only need first two."""
    if not hex_data or not hex_data.startswith("0x"):
        return None
    h = hex_data[2:]
    if len(h) < 128:
        return None
    try:
        sqrt_p = int(h[0:64], 16)
        tick_raw = int(h[64:128], 16)
        # tick is int24; sign-extend if high bit set
        if tick_raw >= (1 << 23):
            tick = tick_raw - (1 << 24)
        else:
            tick = tick_raw
        return sqrt_p, tick
    except Exception:
        return None


def _decode_uint(hex_data: str) -> int | None:
    if not hex_data or not hex_data.startswith("0x"):
        return None
    try:
        return int(hex_data, 16)
    except Exception:
        return None


def _decode_address(hex_data: str) -> str | None:
    """Address is right-padded in 32 bytes."""
    if not hex_data or len(hex_data) < 66:
        return None
    return "0x" + hex_data[-40:]


async def read_pool_state(chain: str, pool_address: str,
                          decimals0: int = 0, decimals1: int = 0,
                          token0_symbol: str = "", token1_symbol: str = "") -> PoolState:
    """Read essential UniV3 pool state. Decimals/symbols are optional inputs
    (we don't fetch token metadata via RPC each time -- caller supplies)."""
    state = PoolState(
        chain=chain, address=pool_address,
        decimals0=decimals0, decimals1=decimals1,
        token0_symbol=token0_symbol, token1_symbol=token1_symbol,
    )

    # Two parallel calls: slot0 + liquidity
    slot0_task = eth_call(chain, pool_address, SELECTOR_SLOT0)
    liq_task   = eth_call(chain, pool_address, SELECTOR_LIQUIDITY)
    try:
        slot0_hex, liq_hex = await asyncio.gather(slot0_task, liq_task)
    except Exception as exc:
        state.error = f"RPC call failed: {exc}"
        return state

    if slot0_hex is None:
        state.error = "slot0() returned no data (pool may not exist or RPC down)"
        return state
    if liq_hex is None:
        state.error = "liquidity() returned no data"
        return state

    slot0 = _decode_slot0(slot0_hex)
    liq = _decode_uint(liq_hex)
    if slot0 is None or liq is None:
        state.error = "decode failed"
        return state

    state.sqrt_price_x96 = slot0[0]
    state.tick = slot0[1]
    state.liquidity = liq

    # Compute token1/token0 raw price (UniV3 formula: price = (sqrt_p / Q96)^2)
    if state.sqrt_price_x96 > 0:
        sp = Decimal(state.sqrt_price_x96)
        raw = (sp / Q96) ** 2
        state.price_token1_per_token0 = float(raw)
        # Adjust for token decimals: human price = raw * 10^(decimals0 - decimals1)
        if decimals0 > 0 and decimals1 > 0:
            adj = Decimal(10) ** (decimals0 - decimals1)
            state.price_human = float(raw * adj)

    return state


# =============================================================================
# Gas oracle - current gas costs in USD-equivalent for "typical swap"
# =============================================================================

# A typical UniV3 single-pool swap costs ~120k gas
TYPICAL_SWAP_GAS = 120_000
# A 2-hop arb across 2 pools is ~250k
TYPICAL_ARB_GAS = 250_000


@dataclass
class GasInfo:
    chain: str
    gwei: float
    eth_price_usd: float
    swap_cost_usd: float        # cost of TYPICAL_SWAP_GAS
    arb_cost_usd: float         # cost of TYPICAL_ARB_GAS
    error: str = ""


async def get_gas(chain: str, eth_price_usd: float) -> GasInfo:
    """Get current gas price in gwei and convert to USD assuming
    typical-swap/arb gas usage."""
    info = GasInfo(chain=chain, gwei=0, eth_price_usd=eth_price_usd,
                   swap_cost_usd=0, arb_cost_usd=0)
    wei = await eth_gas_price(chain)
    if wei is None:
        info.error = "eth_gasPrice failed"
        return info
    info.gwei = wei / 1e9
    eth_per_swap = (wei * TYPICAL_SWAP_GAS) / 1e18
    eth_per_arb  = (wei * TYPICAL_ARB_GAS)  / 1e18
    info.swap_cost_usd = eth_per_swap * eth_price_usd
    info.arb_cost_usd  = eth_per_arb * eth_price_usd
    return info


async def get_all_gas(eth_price_usd: float) -> dict[str, GasInfo]:
    """Pull gas for every configured chain in parallel."""
    chains = list(CHAINS.keys())
    tasks = [get_gas(c, eth_price_usd) for c in chains]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    out: dict[str, GasInfo] = {}
    for chain, res in zip(chains, results):
        if isinstance(res, Exception):
            out[chain] = GasInfo(chain=chain, gwei=0, eth_price_usd=eth_price_usd,
                                 swap_cost_usd=0, arb_cost_usd=0,
                                 error=str(res))
        else:
            out[chain] = res
    return out


# =============================================================================
# CoinGecko price reference (no key needed)
# =============================================================================

CG_BASE = "https://api.coingecko.com/api/v3"
_price_cache: dict[str, tuple[float, float]] = {}   # symbol -> (usd_price, ts)
_CG_TTL = 60.0


async def cg_price_usd(coin_ids: list[str]) -> dict[str, float]:
    """Look up USD prices by CoinGecko coin id (e.g. 'ethereum', 'bitcoin').
    Cached 60s."""
    out: dict[str, float] = {}
    now = time.time()
    needed: list[str] = []
    for cid in coin_ids:
        cached = _price_cache.get(cid)
        if cached and (now - cached[1]) < _CG_TTL:
            out[cid] = cached[0]
        else:
            needed.append(cid)
    if not needed:
        return out
    try:
        async with guarded_async_client(timeout=10.0) as client:
            r = await client.get(f"{CG_BASE}/simple/price",
                                 params={"ids": ",".join(needed),
                                         "vs_currencies": "usd"})
        if r.status_code == 200:
            data = r.json()
            for cid in needed:
                p = data.get(cid, {}).get("usd")
                if p is not None:
                    out[cid] = float(p)
                    _price_cache[cid] = (float(p), now)
    except Exception:
        pass
    return out


# =============================================================================
# Pool catalog - well-known pools we read by default
# =============================================================================

# Each entry: pool address, token0/1 symbols + decimals
# Sources: Uniswap docs, etherscan/arbiscan/basescan token pages
POOL_CATALOG: dict[str, list[dict]] = {
    "arbitrum": [
        {"name": "WETH/USDC 0.05%",
         "address": "0xC6962004f452bE9203591991D15f6b388e09E8D0",
         "token0_symbol": "WETH", "token1_symbol": "USDC",
         "decimals0": 18, "decimals1": 6, "fee": 500},
        {"name": "WBTC/WETH 0.05%",
         "address": "0x2f5e87C9312fa29aed5c179E456625D79015299c",
         "token0_symbol": "WBTC", "token1_symbol": "WETH",
         "decimals0": 8, "decimals1": 18, "fee": 500},
        {"name": "ARB/WETH 0.05%",
         "address": "0xC6F780497A95e246EB9449f5e4770916DCd6396A",
         "token0_symbol": "WETH", "token1_symbol": "ARB",
         "decimals0": 18, "decimals1": 18, "fee": 500},
    ],
    "base": [
        {"name": "WETH/USDC 0.05%",
         "address": "0xd0b53D9277642d899DF5C87A3966A349A798F224",
         "token0_symbol": "WETH", "token1_symbol": "USDC",
         "decimals0": 18, "decimals1": 6, "fee": 500},
        {"name": "cbBTC/WETH 0.05%",
         "address": "0x70aCDF2Ad0bf2402C957154f944c19Ef4e1cbAE1",
         "token0_symbol": "cbBTC", "token1_symbol": "WETH",
         "decimals0": 8, "decimals1": 18, "fee": 500},
    ],
    "mainnet": [
        {"name": "WETH/USDC 0.05%",
         "address": "0x88e6A0c2dDD26FEEb64F039a2c41296FcB3f5640",
         "token0_symbol": "USDC", "token1_symbol": "WETH",
         "decimals0": 6, "decimals1": 18, "fee": 500},
        {"name": "WBTC/WETH 0.30%",
         "address": "0xCBCdF9626bC03E24f779434178A73a0B4bad62eD",
         "token0_symbol": "WBTC", "token1_symbol": "WETH",
         "decimals0": 8, "decimals1": 18, "fee": 3000},
    ],
    "optimism": [
        {"name": "WETH/USDC 0.05%",
         "address": "0x1fb3cf6e48F1E7B10213E7b6d87D4c073C7Fdb7b",
         "token0_symbol": "WETH", "token1_symbol": "USDC",
         "decimals0": 18, "decimals1": 6, "fee": 500},
    ],
}


def list_known_pools() -> dict:
    """Return catalog as dict suitable for JSON."""
    return POOL_CATALOG


async def read_catalog_pools(chain: str | None = None) -> list[dict]:
    """Read all catalog pools for one chain (or all chains if chain=None).
    Returns list of {chain, name, ...PoolState fields}."""
    chains_to_read = [chain] if chain else list(POOL_CATALOG.keys())
    tasks = []
    metadata = []
    for c in chains_to_read:
        for pool_meta in POOL_CATALOG.get(c, []):
            tasks.append(read_pool_state(
                c, pool_meta["address"],
                decimals0=pool_meta["decimals0"],
                decimals1=pool_meta["decimals1"],
                token0_symbol=pool_meta["token0_symbol"],
                token1_symbol=pool_meta["token1_symbol"],
            ))
            metadata.append({"chain": c, **pool_meta})
    if not tasks:
        return []
    states = await asyncio.gather(*tasks, return_exceptions=True)
    out = []
    for meta, state in zip(metadata, states):
        if isinstance(state, Exception):
            out.append({**meta, "error": str(state)})
            continue
        out.append({
            "chain": meta["chain"],
            "name": meta["name"],
            "address": state.address,
            "token0_symbol": state.token0_symbol,
            "token1_symbol": state.token1_symbol,
            "decimals0": state.decimals0,
            "decimals1": state.decimals1,
            "fee_tier": meta.get("fee", 0),
            "sqrt_price_x96": str(state.sqrt_price_x96),
            "tick": state.tick,
            "liquidity": str(state.liquidity),
            "price_human": state.price_human,
            "error": state.error,
        })
    return out


async def cross_chain_spread(token_pair_symbol: str = "WETH/USDC") -> dict:
    """Find the same nominal pair across all chains and compute max spread.
    Returns dict with per-chain prices and summary."""
    pools = await read_catalog_pools()
    matches = []
    for p in pools:
        if p.get("error"):
            continue
        # Match by token symbols regardless of order
        symbols = {p["token0_symbol"].upper(), p["token1_symbol"].upper()}
        target = set(s.upper() for s in token_pair_symbol.split("/"))
        if symbols == target:
            # Normalize price to "per quote" view - if token0 is WETH and token1 is USDC,
            # price_human is USDC per WETH (e.g. 3000)
            # If reversed (token0 USDC, token1 WETH), price_human is WETH per USDC (e.g. 0.0003)
            # We want USDC per WETH always for consistent comparison
            price = p["price_human"]
            if p["token0_symbol"].upper() == "USDC" and p["token1_symbol"].upper() == "WETH":
                price = 1.0 / price if price > 0 else 0
            matches.append({**p, "normalized_price": price})

    if len(matches) < 2:
        return {
            "ok": False,
            "error": f"need at least 2 pools matching {token_pair_symbol}, found {len(matches)}",
            "pools": matches,
        }

    prices = [m["normalized_price"] for m in matches if m["normalized_price"] > 0]
    if not prices:
        return {"ok": False, "error": "no valid prices", "pools": matches}

    p_max = max(prices)
    p_min = min(prices)
    mid = (p_max + p_min) / 2
    spread_bps = ((p_max - p_min) / mid) * 10_000 if mid > 0 else 0

    return {
        "ok": True,
        "pair": token_pair_symbol,
        "max_price": p_max,
        "min_price": p_min,
        "spread_bps": round(spread_bps, 2),
        "pools": matches,
    }


# =============================================================================
# v20b: Catalog verification -- read on-chain token0/token1 and check vs
# the catalog labels. This catches the ARB/WETH-style bug where the catalog
# labels are swapped relative to what the contract actually has.
# =============================================================================

# Common token addresses we know on each chain (for verifying catalog symbols)
KNOWN_TOKEN_ADDRS: dict[str, dict[str, str]] = {
    "arbitrum": {
        "0x82af49447d8a07e3bd95bd0d56f35241523fbab1": "WETH",
        "0xaf88d065e77c8cc2239327c5edb3a432268e5831": "USDC",   # native USDC
        "0xff970a61a04b1ca14834a43f5de4533ebddb5cc8": "USDC.e", # bridged
        "0x2f2a2543b76a4166549f7aab2e75bef0aefc5b0f": "WBTC",
        "0x912ce59144191c1204e64559fe8253a0e49e6548": "ARB",
    },
    "base": {
        "0x4200000000000000000000000000000000000006": "WETH",
        "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913": "USDC",
        "0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf": "cbBTC",
    },
    "mainnet": {
        "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2": "WETH",
        "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48": "USDC",
        "0x2260fac5e5542a773aa44fbcfedf7c193bc2c599": "WBTC",
    },
    "optimism": {
        "0x4200000000000000000000000000000000000006": "WETH",
        "0x0b2c639c533813f4aa9d7837caf62653d097ff85": "USDC",
    },
}


async def verify_pool_token_order(chain: str, pool_address: str,
                                   expected_token0: str,
                                   expected_token1: str) -> dict:
    """Read token0()+token1() from pool, look up symbols, compare to expected.
    Returns:
      {ok: True, match: True} if catalog labels match on-chain order
      {ok: True, match: False, actual_token0_symbol, actual_token1_symbol}
        if labels are SWAPPED or wrong
      {ok: False, error: ...} on RPC failure
    """
    t0_hex = await eth_call(chain, pool_address, SELECTOR_TOKEN0)
    t1_hex = await eth_call(chain, pool_address, SELECTOR_TOKEN1)
    if not t0_hex or not t1_hex:
        return {"ok": False, "error": "RPC call failed"}
    t0_addr = _decode_address(t0_hex)
    t1_addr = _decode_address(t1_hex)
    if not t0_addr or not t1_addr:
        return {"ok": False, "error": "decode failed"}

    known = KNOWN_TOKEN_ADDRS.get(chain, {})
    t0_sym = known.get(t0_addr.lower(), "")
    t1_sym = known.get(t1_addr.lower(), "")

    expected_t0 = expected_token0.upper().strip()
    expected_t1 = expected_token1.upper().strip()
    actual_t0 = t0_sym.upper().strip()
    actual_t1 = t1_sym.upper().strip()

    match = (actual_t0 == expected_t0 and actual_t1 == expected_t1)
    swapped = (actual_t0 == expected_t1 and actual_t1 == expected_t0)
    return {
        "ok": True,
        "match": match,
        "swapped": swapped,
        "actual_token0_addr": t0_addr,
        "actual_token1_addr": t1_addr,
        "actual_token0_symbol": t0_sym or "(unknown)",
        "actual_token1_symbol": t1_sym or "(unknown)",
        "expected_token0_symbol": expected_token0,
        "expected_token1_symbol": expected_token1,
    }


async def verify_full_catalog() -> dict:
    """Verify every pool in POOL_CATALOG against on-chain token order.
    Returns {pools: [{name, chain, status, ...}, ...], swapped_count, mismatched_count}.
    Run on demand or at startup to catch labeling bugs."""
    rows = []
    swapped_count = 0
    mismatched_count = 0
    for chain, pools in POOL_CATALOG.items():
        for p in pools:
            res = await verify_pool_token_order(
                chain, p["address"],
                p["token0_symbol"], p["token1_symbol"],
            )
            status = "ok"
            if not res.get("ok"):
                status = "rpc_failed"
            elif res.get("swapped"):
                status = "swapped"
                swapped_count += 1
            elif not res.get("match"):
                status = "mismatched"
                mismatched_count += 1
            rows.append({
                "chain": chain,
                "name": p.get("name"),
                "address": p["address"],
                "expected": f"{p['token0_symbol']}/{p['token1_symbol']}",
                "actual": (f"{res.get('actual_token0_symbol')}/"
                           f"{res.get('actual_token1_symbol')}"
                           if res.get("ok") else "n/a"),
                "status": status,
                "error": res.get("error", ""),
            })
    return {
        "pools": rows,
        "swapped_count": swapped_count,
        "mismatched_count": mismatched_count,
        "total_pools": len(rows),
    }
