"""
Arby Scanner -- DeFi arbitrage opportunity service.

Fetches live data from public APIs, scores opportunities net-of-fees, caches
results, and flags critical/warn alerts. All external calls are server-side.

Endpoints scraped (all public, no auth):
  - Hyperliquid  POST https://api.hyperliquid.xyz/info  {"type":"metaAndAssetCtxs"}
  - dYdX v4      GET  https://indexer.dydx.trade/v4/perpetualMarkets
  - Jupiter      GET  https://api.jup.ag/price/v2?ids=<mints>

Smart polling: the scanner caches for 25 seconds. The /api/scanner/snapshot
endpoint returns the cached result instantly and refreshes in the background
when stale, so multiple clients polling at different rates share the same cache.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field, asdict
from typing import Any

import httpx
from app.net import guarded_async_client, guarded_client


# =============================================================================
# STATIC CONFIG
# =============================================================================

VENUES = {
    "hyperliquid": {"name": "Hyperliquid", "taker_fee": 0.0005, "color": "#00FFA3"},
    "dydx":        {"name": "dYdX v4",     "taker_fee": 0.0005, "color": "#6366F1"},
    "drift":       {"name": "Drift",       "taker_fee": 0.0010, "color": "#E879F9"},
    "gmx":         {"name": "GMX v2",      "taker_fee": 0.0007, "color": "#3B82F6"},
}

# Stablecoin mints for Jupiter price lookup
STABLES = {
    "USDC":  {"mint": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", "chain": "solana", "redeem": "instant"},
    "USDT":  {"mint": "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB", "chain": "solana", "redeem": "instant"},
    "PYUSD": {"mint": "2b1kV6DkPAnxd5ixfnxCpjxmKwqjjaYmCZfHsFu24GXo", "chain": "solana", "redeem": "instant"},
}

# LST tokens (Solana) with their underlying and unstake delays
LSTS = {
    "jitoSOL": {"mint": "J1toso1uCk3RLmjorhTtrVwY9HJ7X8V9yYac6Y7kGCPn", "venue": "Jito",       "unstake_days": 2, "apy": 7.2},
    "mSOL":    {"mint": "mSoLzYCxHdYgdzU16g5QSh3i5K3z3KZK7ytfqcJm7So", "venue": "Marinade",   "unstake_days": 2, "apy": 6.8},
    "bSOL":    {"mint": "bSo13r4TkiE4KumL71LsHTPpL2euBYLFx6h9HP3piy1", "venue": "BlazeStake", "unstake_days": 2, "apy": 7.0},
}
SOL_MINT = "So11111111111111111111111111111111111111112"

# Alert thresholds (net of fees). Tune these in one place.
ALERT_THRESHOLDS = {
    "funding": {
        "warn_8h_bp":     15.0,   # 15 bp / 8 hours net
        "critical_8h_bp": 30.0,   # 30 bp / 8 hours net
    },
    "depeg": {
        "warn_bp":     25.0,      # 25 bp deviation
        "critical_bp": 80.0,      # 80 bp deviation
    },
    "lst": {
        "warn_pct":     0.5,      # 0.5% below NAV
        "critical_pct": 1.5,      # 1.5% below NAV
    },
}


# =============================================================================
# DATA CLASSES
# =============================================================================

@dataclass
class FundingOpp:
    asset: str
    long_venue: str
    short_venue: str
    long_rate_hourly: float        # decimal, per hour
    short_rate_hourly: float
    spread_hourly: float           # abs(long - short)
    total_fees: float              # 4 fee events: entry+exit on both legs
    gross_8h_bp: float             # 8-hour profit BEFORE fees
    net_8h_bp: float               # 8-hour profit AFTER fees (this is what matters)
    fee_bp: float                  # total fees in basis points
    open_interest_usd: float
    severity: str = "normal"       # normal | warn | critical

    @property
    def summary(self) -> str:
        """Human-readable summary for bot context injection."""
        return (
            f"{self.asset}: NET +{self.net_8h_bp}bp/8h after fees "
            f"(gross {self.gross_8h_bp}bp - {self.fee_bp}bp fees). "
            f"Long {self.long_venue} ({self.long_rate_hourly*100:.4f}%/hr) / "
            f"Short {self.short_venue} ({self.short_rate_hourly*100:.4f}%/hr). "
            f"OI ${self.open_interest_usd/1e6:.1f}M. "
            f"Fees: 4 events (enter+exit both legs) = {self.fee_bp:.1f}bp total."
        )


@dataclass
class DepegOpp:
    symbol: str
    chain: str
    price: float
    deviation_pct: float           # signed
    direction: str                 # BUY if below peg, SELL if above
    net_edge_bp: float
    redeem_delay: str
    severity: str = "normal"


@dataclass
class LSTOpp:
    symbol: str
    venue: str
    underlying: str = "SOL"
    price: float = 0.0
    sol_price: float = 0.0
    discount_pct: float = 0.0      # positive = trading below fair value
    net_edge_pct: float = 0.0
    unstake_days: int = 2
    staking_apy: float = 0.0
    severity: str = "normal"


@dataclass
class SourceStatus:
    name: str
    state: str                     # live | error | stale
    last_ok: float = 0.0
    error: str = ""


@dataclass
class Snapshot:
    ts: float
    funding_opps: list[FundingOpp]
    depeg_opps: list[DepegOpp]
    lst_opps: list[LSTOpp]
    sources: list[SourceStatus]
    top_severity: str = "normal"   # highest severity across all opps
    critical_count: int = 0
    warn_count: int = 0

    def to_dict(self) -> dict:
        return {
            "ts": self.ts,
            "age_seconds": int(time.time() - self.ts) if self.ts else -1,
            "funding": [asdict(o) for o in self.funding_opps],
            "depegs":  [asdict(o) for o in self.depeg_opps],
            "lsts":    [asdict(o) for o in self.lst_opps],
            "sources": [asdict(s) for s in self.sources],
            "top_severity": self.top_severity,
            "critical_count": self.critical_count,
            "warn_count": self.warn_count,
        }


# =============================================================================
# FETCHERS
# =============================================================================

async def fetch_hyperliquid(client: httpx.AsyncClient) -> tuple[dict, str]:
    """Returns ({asset: {funding, oi, price}}, status_str)."""
    try:
        r = await client.post("https://api.hyperliquid.xyz/info",
                              json={"type": "metaAndAssetCtxs"})
        r.raise_for_status()
        data = r.json()
        universe = data[0]["universe"]
        ctxs = data[1]
        out = {}
        for asset_meta, ctx in zip(universe, ctxs):
            name = asset_meta.get("name", "")
            if name and ctx:
                out[name] = {
                    "funding": float(ctx.get("funding", 0) or 0),
                    "oi":      float(ctx.get("openInterest", 0) or 0),
                    "price":   float(ctx.get("markPx", 0) or 0),
                }
        return out, "live"
    except Exception as exc:
        return {}, f"error: {type(exc).__name__}"


async def fetch_dydx(client: httpx.AsyncClient) -> tuple[dict, str]:
    try:
        r = await client.get("https://indexer.dydx.trade/v4/perpetualMarkets")
        r.raise_for_status()
        markets = r.json().get("markets", {})
        out = {}
        for ticker, m in markets.items():
            if not ticker.endswith("-USD"):
                continue
            symbol = ticker.split("-")[0]
            try:
                # dYdX reports 8-hour funding; normalize to hourly
                hourly = float(m.get("nextFundingRate", 0) or 0) / 8
                out[symbol] = {
                    "funding": hourly,
                    "oi":      float(m.get("openInterest", 0) or 0),
                    "price":   float(m.get("oraclePrice", 0) or 0),
                }
            except (ValueError, TypeError):
                continue
        return out, "live"
    except Exception as exc:
        return {}, f"error: {type(exc).__name__}"


async def fetch_jupiter_prices(client: httpx.AsyncClient, mints: list[str]) -> tuple[dict, str]:
    """
    Fetch stablecoin + LST prices. Uses CoinGecko as primary (no API key needed),
    falls back to Jupiter V3 if a JUPITER_API_KEY is set in the environment.
    Returns ({mint: price}, status).
    """
    import os

    # Try Jupiter V3 first if API key is available
    jup_key = os.environ.get("JUPITER_API_KEY", "")
    if jup_key:
        try:
            r = await client.get(
                f"https://api.jup.ag/price/v3?ids={','.join(mints)}",
                headers={"x-api-key": jup_key, "Accept": "application/json"},
            )
            r.raise_for_status()
            data = r.json()
            out = {}
            for mint, info in data.items():
                if isinstance(info, dict) and info.get("usdPrice"):
                    out[mint] = float(info["usdPrice"])
            if out:
                return out, "live (jupiter v3)"
        except Exception:
            pass  # fall through to CoinGecko

    # CoinGecko fallback -- map our mints to CoinGecko IDs
    MINT_TO_CG = {
        "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v": "usd-coin",       # USDC
        "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB": "tether",          # USDT
        "2b1kV6DkPAnxd5ixfnxCpjxmKwqjjaYmCZfHsFu24GXo": "paypal-usd",     # PYUSD
        "J1toso1uCk3RLmjorhTtrVwY9HJ7X8V9yYac6Y7kGCPn": "jito-staked-sol", # jitoSOL
        "mSoLzYCxHdYgdzU16g5QSh3i5K3z3KZK7ytfqcJm7So":  "msol",           # mSOL
        "bSo13r4TkiE4KumL71LsHTPpL2euBYLFx6h9HP3piy1":  "blazestake-staked-sol", # bSOL
        "So11111111111111111111111111111111111111112":     "solana",         # SOL
    }

    # Build CoinGecko query from the mints we actually need
    cg_ids = []
    mint_to_cgid = {}
    for mint in mints:
        cgid = MINT_TO_CG.get(mint)
        if cgid and cgid not in cg_ids:
            cg_ids.append(cgid)
            mint_to_cgid[mint] = cgid

    if not cg_ids:
        return {}, "error: no mappable mints"

    for attempt in range(2):
        try:
            if attempt > 0:
                await asyncio.sleep(1.0)
            r = await client.get(
                "https://api.coingecko.com/api/v3/simple/price",
                params={"ids": ",".join(cg_ids), "vs_currencies": "usd"},
            )
            r.raise_for_status()
            cg_data = r.json()

            out = {}
            for mint, cgid in mint_to_cgid.items():
                if cgid in cg_data and "usd" in cg_data[cgid]:
                    out[mint] = float(cg_data[cgid]["usd"])

            if out:
                return out, "live (coingecko)"
        except Exception as exc:
            last_err = f"error: {type(exc).__name__}"
            if attempt == 1:
                return {}, last_err

    return {}, "error: exhausted retries"


# =============================================================================
# SCORING
# =============================================================================

def score_funding(hl: dict, dydx: dict) -> list[FundingOpp]:
    """Cross-venue funding spread opportunities between live venues."""
    opps: list[FundingOpp] = []
    assets = set(hl.keys()) & set(dydx.keys())

    for asset in assets:
        hl_rate = hl[asset]["funding"]
        dy_rate = dydx[asset]["funding"]
        if abs(hl_rate - dy_rate) < 1e-7:
            continue

        # Long the cheaper, short the more expensive
        if hl_rate < dy_rate:
            long_v, short_v = "hyperliquid", "dydx"
            long_r, short_r = hl_rate, dy_rate
        else:
            long_v, short_v = "dydx", "hyperliquid"
            long_r, short_r = dy_rate, hl_rate

        # 4 fee events: enter long, enter short, exit long, exit short
        total_fees = (VENUES[long_v]["taker_fee"] + VENUES[short_v]["taker_fee"]) * 2
        fee_bp = total_fees * 10000
        # Short collects funding, long pays. Net hourly edge:
        hourly_edge = short_r - max(long_r, 0)
        if hourly_edge <= 0:
            continue
        gross_8h_bp = hourly_edge * 8 * 10000
        net_8h_bp = gross_8h_bp - fee_bp
        if net_8h_bp <= 0:
            continue

        sev = "normal"
        if net_8h_bp >= ALERT_THRESHOLDS["funding"]["critical_8h_bp"]:
            sev = "critical"
        elif net_8h_bp >= ALERT_THRESHOLDS["funding"]["warn_8h_bp"]:
            sev = "warn"

        opps.append(FundingOpp(
            asset=asset,
            long_venue=long_v,
            short_venue=short_v,
            long_rate_hourly=long_r,
            short_rate_hourly=short_r,
            spread_hourly=abs(hl_rate - dy_rate),
            total_fees=total_fees,
            gross_8h_bp=round(gross_8h_bp, 2),
            net_8h_bp=round(net_8h_bp, 2),
            fee_bp=round(fee_bp, 1),
            open_interest_usd=max(hl[asset]["oi"], dydx[asset]["oi"]),
            severity=sev,
        ))

    opps.sort(key=lambda o: o.net_8h_bp, reverse=True)
    return opps


def score_depegs(prices: dict) -> list[DepegOpp]:
    """Stablecoin deviations from $1.00."""
    opps: list[DepegOpp] = []
    for symbol, info in STABLES.items():
        price = prices.get(info["mint"])
        if price is None:
            continue
        dev = price - 1.0
        abs_dev_bp = abs(dev) * 10000
        # ~3 bp swap on Solana + small gas
        swap_fee_bp = 5.0
        gas_bp = 2.0
        net_edge_bp = abs_dev_bp - swap_fee_bp - gas_bp
        if abs_dev_bp < 10:      # ignore sub-10-bp noise
            continue

        sev = "normal"
        if abs_dev_bp >= ALERT_THRESHOLDS["depeg"]["critical_bp"]:
            sev = "critical"
        elif abs_dev_bp >= ALERT_THRESHOLDS["depeg"]["warn_bp"]:
            sev = "warn"

        opps.append(DepegOpp(
            symbol=symbol,
            chain=info["chain"],
            price=round(price, 5),
            deviation_pct=round(dev * 100, 4),
            direction="BUY" if dev < 0 else "SELL",
            net_edge_bp=round(net_edge_bp, 1),
            redeem_delay=info["redeem"],
            severity=sev,
        ))
    opps.sort(key=lambda o: abs(o.deviation_pct), reverse=True)
    return opps


def score_lsts(prices: dict) -> list[LSTOpp]:
    """LST discounts to SOL. Note: this is a simplified ratio check;
    true NAV needs on-chain stake pool query. Good enough as a signal."""
    opps: list[LSTOpp] = []
    sol_price = prices.get(SOL_MINT)
    if not sol_price:
        return opps

    for symbol, info in LSTS.items():
        price = prices.get(info["mint"])
        if not price:
            continue
        ratio = price / sol_price
        # LSTs trade at a premium to SOL (accumulated rewards). Simplified:
        # flag if ratio < 1.0 (below pure SOL parity -- definite discount).
        # Real comparison requires stake pool NAV; this is conservative.
        discount_pct = (1.0 - ratio) * 100
        net_edge = discount_pct - 0.1  # ~10 bp swap fee

        sev = "normal"
        if discount_pct >= ALERT_THRESHOLDS["lst"]["critical_pct"]:
            sev = "critical"
        elif discount_pct >= ALERT_THRESHOLDS["lst"]["warn_pct"]:
            sev = "warn"

        opps.append(LSTOpp(
            symbol=symbol,
            venue=info["venue"],
            price=round(price, 4),
            sol_price=round(sol_price, 2),
            discount_pct=round(discount_pct, 3),
            net_edge_pct=round(net_edge, 3),
            unstake_days=info["unstake_days"],
            staking_apy=info["apy"],
            severity=sev,
        ))
    opps.sort(key=lambda o: o.discount_pct, reverse=True)
    return opps


# =============================================================================
# SERVICE -- cache + background refresh
# =============================================================================

class ScannerService:
    CACHE_TTL = 25.0           # seconds for funding data
    JUPITER_CACHE_TTL = 120.0  # 2 min for Jupiter (rate-limited)

    def __init__(self) -> None:
        self._snapshot: Snapshot | None = None
        self._lock = asyncio.Lock()
        self._jup_cache: dict = {}       # {mint: price}
        self._jup_cache_ts: float = 0.0
        self._jup_status: str = "stale"

    async def get_snapshot(self, force: bool = False) -> Snapshot:
        """Return cached snapshot if fresh, otherwise refresh."""
        now = time.time()
        cached = self._snapshot
        is_fresh = cached and (now - cached.ts) < self.CACHE_TTL

        if is_fresh and not force:
            return cached

        async with self._lock:
            # Another caller may have refreshed while we waited
            if self._snapshot and (time.time() - self._snapshot.ts) < self.CACHE_TTL and not force:
                return self._snapshot
            self._snapshot = await self._refresh()
            return self._snapshot

    async def _refresh(self) -> Snapshot:
        sources: list[SourceStatus] = []
        now = time.time()

        # Jupiter has its own cache -- only refetch if stale
        jup_fresh = (now - self._jup_cache_ts) < self.JUPITER_CACHE_TTL and self._jup_cache
        jup_data = self._jup_cache if jup_fresh else {}
        jup_status = self._jup_status if jup_fresh else "stale"

        async with guarded_async_client(timeout=10.0) as client:
            hl_task   = fetch_hyperliquid(client)
            dydx_task = fetch_dydx(client)

            tasks = [hl_task, dydx_task]
            if not jup_fresh:
                jup_mints = [info["mint"] for info in STABLES.values()] \
                          + [info["mint"] for info in LSTS.values()] \
                          + [SOL_MINT]
                jup_task = fetch_jupiter_prices(client, jup_mints)
                tasks.append(jup_task)

            results = await asyncio.gather(*tasks, return_exceptions=True)

        hl_data, hl_status = (results[0] if not isinstance(results[0], Exception) else ({}, f"error: {results[0]}"))
        dy_data, dy_status = (results[1] if not isinstance(results[1], Exception) else ({}, f"error: {results[1]}"))

        if not jup_fresh and len(results) > 2:
            jup_data, jup_status = (results[2] if not isinstance(results[2], Exception) else ({}, f"error: {results[2]}"))
            if jup_data:
                self._jup_cache = jup_data
                self._jup_cache_ts = now
                self._jup_status = jup_status

        # If Jupiter failed but we have a recent-ish cache, use it with "cached" status
        if not jup_data and self._jup_cache:
            jup_data = self._jup_cache
            jup_status = f"cached ({int(now - self._jup_cache_ts)}s ago)"

        sources.append(SourceStatus("hyperliquid", hl_status, now if hl_status == "live" else 0))
        sources.append(SourceStatus("dydx",        dy_status, now if dy_status == "live" else 0))
        sources.append(SourceStatus("prices",      jup_status, self._jup_cache_ts if jup_data else 0))
        sources.append(SourceStatus("drift",       "not_impl", 0, "no public funding endpoint"))
        sources.append(SourceStatus("gmx",         "not_impl", 0, "no public funding endpoint"))

        funding = score_funding(hl_data, dy_data) if (hl_data and dy_data) else []
        depegs  = score_depegs(jup_data) if jup_data else []
        lsts    = score_lsts(jup_data) if jup_data else []

        all_opps = funding + depegs + lsts
        critical = sum(1 for o in all_opps if o.severity == "critical")
        warn     = sum(1 for o in all_opps if o.severity == "warn")
        top = "critical" if critical else ("warn" if warn else "normal")

        return Snapshot(
            ts=time.time(),
            funding_opps=funding,
            depeg_opps=depegs,
            lst_opps=lsts,
            sources=sources,
            top_severity=top,
            critical_count=critical,
            warn_count=warn,
        )


scanner = ScannerService()
