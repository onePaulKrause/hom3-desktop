"""
v14 Research module -- Tier 1 tools for Paul/Paulie's research workstation.

Sources:
  - Yahoo Finance (yfinance) -- stock quotes, charts, fundamentals
  - CoinGecko free API -- crypto prices, market cap, history
  - FRED (Federal Reserve Economic Data) -- macro indicators (requires API key in vault)
  - RSS news aggregation -- financial headlines from public feeds

All endpoints have generous caches to be polite to free APIs.
"""
from __future__ import annotations

import asyncio
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any

import httpx
from app.net import guarded_async_client, guarded_client

from app import db
from app import secrets_vault


# =============================================================================
# Caching primitives
# =============================================================================

@dataclass
class CacheEntry:
    data: Any
    ts: float

class TTLCache:
    def __init__(self, ttl_seconds: float):
        self.ttl = ttl_seconds
        self._store: dict[str, CacheEntry] = {}
    def get(self, key: str):
        e = self._store.get(key)
        if not e: return None
        if time.time() - e.ts > self.ttl:
            return None
        return e.data
    def set(self, key: str, value: Any):
        self._store[key] = CacheEntry(value, time.time())


# Caches sized by source freshness needs
_quote_cache  = TTLCache(60.0)        # 1 min for stock quotes
_chart_cache  = TTLCache(300.0)       # 5 min for chart series
_crypto_cache = TTLCache(60.0)
_fred_cache   = TTLCache(3600.0)      # 1 hour for macro
_news_cache   = TTLCache(600.0)       # 10 min for news


# =============================================================================
# YAHOO FINANCE -- stock quote + chart + fundamentals
# Uses Yahoo's public chart endpoint (no key needed)
# =============================================================================

YF_QUOTE_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
YF_QUOTE_SUMMARY_URL = "https://query2.finance.yahoo.com/v10/finance/quoteSummary/{symbol}"

YF_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; LLMOpsResearch/1.0)",
    "Accept": "application/json",
}


async def yahoo_quote(symbol: str) -> dict:
    """Real-time-ish quote + minimal stats. Cached 60s."""
    symbol = symbol.upper().strip()
    if not symbol or len(symbol) > 12:
        return {"ok": False, "error": "invalid symbol"}
    cached = _quote_cache.get(symbol)
    if cached: return cached

    try:
        async with guarded_async_client(timeout=10.0) as client:
            r = await client.get(
                YF_QUOTE_URL.format(symbol=symbol),
                params={"interval": "1d", "range": "1d"},
                headers=YF_HEADERS,
            )
        if r.status_code != 200:
            return {"ok": False, "error": f"yahoo returned {r.status_code}"}
        data = r.json()
        result = data.get("chart", {}).get("result")
        if not result:
            return {"ok": False, "error": "symbol not found"}
        meta = result[0].get("meta", {})
        out = {
            "ok": True,
            "symbol": meta.get("symbol", symbol),
            "name": meta.get("longName") or meta.get("shortName") or symbol,
            "exchange": meta.get("exchangeName", ""),
            "currency": meta.get("currency", "USD"),
            "regular_price": meta.get("regularMarketPrice"),
            "previous_close": meta.get("chartPreviousClose"),
            "day_high": meta.get("regularMarketDayHigh"),
            "day_low": meta.get("regularMarketDayLow"),
            "volume": meta.get("regularMarketVolume"),
            "fifty_two_week_high": meta.get("fiftyTwoWeekHigh"),
            "fifty_two_week_low": meta.get("fiftyTwoWeekLow"),
        }
        # Compute change %
        if out["regular_price"] and out["previous_close"]:
            out["change"] = out["regular_price"] - out["previous_close"]
            out["change_pct"] = (out["change"] / out["previous_close"]) * 100
        _quote_cache.set(symbol, out)
        return out
    except Exception as exc:
        return {"ok": False, "error": f"fetch failed: {exc}"}


async def yahoo_chart(symbol: str, range_: str = "1mo") -> dict:
    """OHLC chart series. range: 1d / 5d / 1mo / 3mo / 6mo / 1y / 5y / max."""
    symbol = symbol.upper().strip()
    valid_ranges = {"1d", "5d", "1mo", "3mo", "6mo", "1y", "5y", "max"}
    if range_ not in valid_ranges:
        range_ = "1mo"
    cache_key = f"{symbol}:{range_}"
    cached = _chart_cache.get(cache_key)
    if cached: return cached

    interval_map = {"1d": "5m", "5d": "30m", "1mo": "1d", "3mo": "1d",
                    "6mo": "1d", "1y": "1d", "5y": "1wk", "max": "1mo"}
    try:
        async with guarded_async_client(timeout=15.0) as client:
            r = await client.get(
                YF_QUOTE_URL.format(symbol=symbol),
                params={"interval": interval_map[range_], "range": range_},
                headers=YF_HEADERS,
            )
        if r.status_code != 200:
            return {"ok": False, "error": f"yahoo returned {r.status_code}"}
        data = r.json()
        result = data.get("chart", {}).get("result")
        if not result:
            return {"ok": False, "error": "no chart data"}
        result = result[0]
        timestamps = result.get("timestamp", [])
        quote = (result.get("indicators", {}).get("quote") or [{}])[0]
        out = {
            "ok": True,
            "symbol": symbol,
            "range": range_,
            "timestamps": timestamps,
            "open":   quote.get("open", []),
            "high":   quote.get("high", []),
            "low":    quote.get("low", []),
            "close":  quote.get("close", []),
            "volume": quote.get("volume", []),
        }
        _chart_cache.set(cache_key, out)
        return out
    except Exception as exc:
        return {"ok": False, "error": f"fetch failed: {exc}"}


async def yahoo_fundamentals(symbol: str) -> dict:
    """Basic fundamentals: P/E, market cap, EPS, revenue."""
    symbol = symbol.upper().strip()
    cache_key = f"fund:{symbol}"
    cached = _quote_cache.get(cache_key)
    if cached: return cached
    try:
        async with guarded_async_client(timeout=15.0) as client:
            r = await client.get(
                YF_QUOTE_SUMMARY_URL.format(symbol=symbol),
                params={"modules": "summaryDetail,defaultKeyStatistics,financialData,price"},
                headers=YF_HEADERS,
            )
        if r.status_code != 200:
            return {"ok": False, "error": f"yahoo returned {r.status_code}"}
        data = r.json()
        result = (data.get("quoteSummary", {}).get("result") or [None])[0]
        if not result:
            return {"ok": False, "error": "no fundamentals"}
        sd = result.get("summaryDetail", {}) or {}
        ks = result.get("defaultKeyStatistics", {}) or {}
        fd = result.get("financialData", {}) or {}
        pr = result.get("price", {}) or {}

        def _v(d, k):
            x = d.get(k)
            if isinstance(x, dict):
                return x.get("raw")
            return x

        out = {
            "ok": True,
            "symbol": symbol,
            "name": _v(pr, "longName") or symbol,
            "market_cap": _v(sd, "marketCap"),
            "pe_ratio": _v(sd, "trailingPE"),
            "forward_pe": _v(sd, "forwardPE"),
            "eps": _v(ks, "trailingEps"),
            "dividend_yield": _v(sd, "dividendYield"),
            "beta": _v(sd, "beta"),
            "revenue": _v(fd, "totalRevenue"),
            "profit_margin": _v(fd, "profitMargins"),
            "debt_to_equity": _v(fd, "debtToEquity"),
            "return_on_equity": _v(fd, "returnOnEquity"),
            "fifty_two_week_high": _v(sd, "fiftyTwoWeekHigh"),
            "fifty_two_week_low": _v(sd, "fiftyTwoWeekLow"),
        }
        _quote_cache.set(cache_key, out)
        return out
    except Exception as exc:
        return {"ok": False, "error": f"fetch failed: {exc}"}


# =============================================================================
# COINGECKO -- crypto prices, market cap, top movers
# =============================================================================

CG_BASE = "https://api.coingecko.com/api/v3"


async def crypto_quote(coin_id: str) -> dict:
    """coin_id is the CoinGecko id (e.g. 'bitcoin', 'ethereum')."""
    coin_id = coin_id.lower().strip()
    cached = _crypto_cache.get(f"q:{coin_id}")
    if cached: return cached
    try:
        async with guarded_async_client(timeout=10.0) as client:
            r = await client.get(
                f"{CG_BASE}/simple/price",
                params={
                    "ids": coin_id, "vs_currencies": "usd",
                    "include_market_cap": "true",
                    "include_24hr_vol": "true",
                    "include_24hr_change": "true",
                },
            )
        if r.status_code != 200:
            return {"ok": False, "error": f"coingecko {r.status_code}"}
        data = r.json()
        if coin_id not in data:
            return {"ok": False, "error": "coin not found"}
        d = data[coin_id]
        out = {
            "ok": True,
            "coin_id": coin_id,
            "price_usd": d.get("usd"),
            "market_cap_usd": d.get("usd_market_cap"),
            "volume_24h_usd": d.get("usd_24h_vol"),
            "change_24h_pct": d.get("usd_24h_change"),
        }
        _crypto_cache.set(f"q:{coin_id}", out)
        return out
    except Exception as exc:
        return {"ok": False, "error": f"fetch failed: {exc}"}


async def crypto_chart(coin_id: str, days: int = 30) -> dict:
    """Historical price chart. days: 1, 7, 14, 30, 90, 180, 365, max."""
    coin_id = coin_id.lower().strip()
    if days not in (1, 7, 14, 30, 90, 180, 365):
        days = 30
    cache_key = f"chart:{coin_id}:{days}"
    cached = _chart_cache.get(cache_key)
    if cached: return cached
    try:
        async with guarded_async_client(timeout=15.0) as client:
            r = await client.get(
                f"{CG_BASE}/coins/{coin_id}/market_chart",
                params={"vs_currency": "usd", "days": days},
            )
        if r.status_code != 200:
            return {"ok": False, "error": f"coingecko {r.status_code}"}
        data = r.json()
        prices = data.get("prices", [])
        out = {
            "ok": True,
            "coin_id": coin_id,
            "days": days,
            "timestamps": [int(p[0] / 1000) for p in prices],
            "prices_usd": [p[1] for p in prices],
        }
        _chart_cache.set(cache_key, out)
        return out
    except Exception as exc:
        return {"ok": False, "error": f"fetch failed: {exc}"}


async def crypto_top(limit: int = 25) -> dict:
    """Top N coins by market cap."""
    limit = max(1, min(100, limit))
    cache_key = f"top:{limit}"
    cached = _crypto_cache.get(cache_key)
    if cached: return cached
    try:
        async with guarded_async_client(timeout=15.0) as client:
            r = await client.get(
                f"{CG_BASE}/coins/markets",
                params={
                    "vs_currency": "usd",
                    "order": "market_cap_desc",
                    "per_page": limit,
                    "page": 1,
                    "price_change_percentage": "24h",
                },
            )
        if r.status_code != 200:
            return {"ok": False, "error": f"coingecko {r.status_code}"}
        data = r.json()
        coins = []
        for c in data:
            coins.append({
                "id": c.get("id"),
                "symbol": (c.get("symbol") or "").upper(),
                "name": c.get("name"),
                "price_usd": c.get("current_price"),
                "market_cap": c.get("market_cap"),
                "volume_24h": c.get("total_volume"),
                "change_24h_pct": c.get("price_change_percentage_24h"),
                "rank": c.get("market_cap_rank"),
            })
        out = {"ok": True, "coins": coins}
        _crypto_cache.set(cache_key, out)
        return out
    except Exception as exc:
        return {"ok": False, "error": f"fetch failed: {exc}"}


# =============================================================================
# FRED -- economic indicators (Fed funds rate, CPI, GDP, unemployment, etc.)
# Requires free API key from https://fred.stlouisfed.org/docs/api/api_key.html
# Stored in secrets vault as 'fred_api_key'
# =============================================================================

FRED_BASE = "https://api.stlouisfed.org/fred"

# Curated set of high-signal series for a research dashboard
FRED_SERIES = {
    "DFF":         {"name": "Federal Funds Rate (daily)",       "units": "%"},
    "DGS10":       {"name": "10-Year Treasury Yield",           "units": "%"},
    "DGS2":        {"name": "2-Year Treasury Yield",            "units": "%"},
    "T10Y2Y":      {"name": "10y-2y Spread (recession signal)", "units": "%"},
    "CPIAUCSL":    {"name": "CPI (all items)",                  "units": "Index"},
    "CPILFESL":    {"name": "Core CPI (ex food & energy)",      "units": "Index"},
    "UNRATE":      {"name": "Unemployment Rate",                "units": "%"},
    "GDP":         {"name": "GDP (nominal)",                    "units": "$B"},
    "GDPC1":       {"name": "Real GDP",                         "units": "$B"},
    "M2SL":        {"name": "M2 Money Supply",                  "units": "$B"},
    "VIXCLS":      {"name": "VIX (volatility)",                 "units": "Index"},
    "DCOILWTICO":  {"name": "WTI Crude Oil",                    "units": "$/barrel"},
}


# home2f: Yahoo symbols for macro series that are market-priced, so the
# macro tool returns data WITHOUT a FRED key (the operator's WTI / yields /
# VIX examples). FRED is still preferred + needed for non-market series
# (CPI, M2, GDP, unemployment, fed funds rate itself).
_MACRO_YAHOO_FALLBACK = {
    "DCOILWTICO": "CL=F",   # WTI crude futures
    "DGS10":      "^TNX",   # 10y yield index (x10)
    "VIXCLS":     "^VIX",   # VIX
}


async def fred_series(series_id: str, observations: int = 30) -> dict:
    """Fetch the latest N observations for a FRED series.

    home2f: if no FRED key is configured, market-priced series
    (WTI/10y/VIX) fall back to Yahoo so the macro tool still returns data.
    Non-market series (CPI, M2, GDP, fed funds rate, unemployment) require
    the free FRED key -- the response says so clearly with a link.
    """
    series_id = series_id.upper().strip()
    api_key = secrets_vault.get_secret_by_name("fred_api_key")
    if not api_key:
        # Key-free fallback for the market-priced series
        ysym = _MACRO_YAHOO_FALLBACK.get(series_id)
        if ysym:
            return await _macro_via_yahoo(series_id, ysym, observations)
        meta = FRED_SERIES.get(series_id, {"name": series_id, "units": ""})
        return {
            "ok": False,
            "series_id": series_id,
            "name": meta["name"],
            "error": (f"{meta['name']} needs a free FRED key. Get one at "
                      "fred.stlouisfed.org/docs/api/api_key.html and add it as "
                      "'fred_api_key' in Settings -> Secrets Vault. "
                      "(Market-priced series like WTI/10y/VIX work without a key.)"),
            "needs_fred_key": True,
        }
    cache_key = f"fred:{series_id}:{observations}"
    cached = _fred_cache.get(cache_key)
    if cached: return cached
    try:
        async with guarded_async_client(timeout=15.0) as client:
            r = await client.get(
                f"{FRED_BASE}/series/observations",
                params={
                    "series_id": series_id,
                    "api_key": api_key,
                    "file_type": "json",
                    "limit": observations,
                    "sort_order": "desc",
                },
            )
        if r.status_code != 200:
            return {"ok": False, "error": f"fred {r.status_code}"}
        data = r.json()
        obs = data.get("observations", [])
        # Reverse so chronological
        obs = list(reversed(obs))
        meta = FRED_SERIES.get(series_id, {"name": series_id, "units": ""})
        out = {
            "ok": True,
            "series_id": series_id,
            "name": meta["name"],
            "units": meta["units"],
            "source": "fred",
            "observations": [
                {"date": o.get("date"),
                 "value": float(o["value"]) if o.get("value") not in (".", None, "") else None}
                for o in obs
            ],
        }
        _fred_cache.set(cache_key, out)
        return out
    except Exception as exc:
        return {"ok": False, "error": f"fetch failed: {exc}"}


async def _macro_via_yahoo(series_id: str, ysym: str, observations: int) -> dict:
    """Key-free macro fallback: pull a daily series from Yahoo charts."""
    cache_key = f"macro_yf:{series_id}:{observations}"
    cached = _fred_cache.get(cache_key)
    if cached: return cached
    meta = FRED_SERIES.get(series_id, {"name": series_id, "units": ""})
    rng = "3mo" if observations <= 70 else "1y"
    chart = await yahoo_chart(ysym, range_=rng)
    if not chart.get("ok"):
        return {"ok": False, "series_id": series_id, "name": meta["name"],
                "error": f"yahoo fallback failed: {chart.get('error')}"}
    pts = chart.get("points") or chart.get("observations") or []
    obs = []
    for p in pts[-observations:]:
        date = p.get("date") or p.get("t") or ""
        val = p.get("close") if "close" in p else p.get("value")
        # ^TNX is yield x10; normalize to percent
        if series_id == "DGS10" and val is not None:
            val = round(val / 1.0, 4)
        obs.append({"date": date, "value": val})
    out = {"ok": True, "series_id": series_id, "name": meta["name"],
           "units": meta["units"], "source": "yahoo_fallback", "observations": obs}
    _fred_cache.set(cache_key, out)
    return out


def fred_catalog() -> dict:
    """Return the curated list of FRED series we expose."""
    return {
        "ok": True,
        "series": [
            {"id": k, "name": v["name"], "units": v["units"]}
            for k, v in FRED_SERIES.items()
        ],
    }


# =============================================================================
# NEWS -- RSS aggregation (no key required for these public feeds)
# =============================================================================

NEWS_FEEDS = [
    # home2f: the old Reuters feeds endpoint was shut down by Reuters
    # (returns dead) -- that's why news "never worked." Replaced dead/moved
    # feeds with currently-live public RSS endpoints.
    {"id": "cnbc_top",         "name": "CNBC Top News",
     "url": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114"},
    {"id": "cnbc_finance",     "name": "CNBC Finance",
     "url": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664"},
    {"id": "marketwatch_top",  "name": "MarketWatch Top",
     "url": "https://feeds.content.dowjones.io/public/rss/mw_topstories"},
    {"id": "marketwatch_markets", "name": "MarketWatch Markets",
     "url": "https://feeds.content.dowjones.io/public/rss/mw_marketpulse"},
    {"id": "yahoo_finance_top","name": "Yahoo Finance",
     "url": "https://finance.yahoo.com/news/rssindex"},
    {"id": "nyt_business",     "name": "NYT Business",
     "url": "https://rss.nytimes.com/services/xml/rss/nyt/Business.xml"},
    {"id": "npr_business",     "name": "NPR Business",
     "url": "https://feeds.npr.org/1006/rss.xml"},
    {"id": "seekingalpha_mkt", "name": "Seeking Alpha Market News",
     "url": "https://seekingalpha.com/market_currents.xml"},
]


async def news_feed(feed_id: str = "cnbc_top", limit: int = 20) -> dict:
    """Fetch a single RSS feed. Returns parsed items."""
    feed = next((f for f in NEWS_FEEDS if f["id"] == feed_id), None)
    if not feed:
        return {"ok": False, "error": "unknown feed", "available": [f["id"] for f in NEWS_FEEDS]}
    cache_key = f"news:{feed_id}"
    cached = _news_cache.get(cache_key)
    if cached:
        return {"ok": True, "feed_id": feed_id, "feed_name": feed["name"],
                "items": cached[:limit]}
    try:
        async with guarded_async_client(timeout=15.0, follow_redirects=True) as client:
            r = await client.get(feed["url"], headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code != 200:
            return {"ok": False, "error": f"feed returned {r.status_code}"}
        items = _parse_rss(r.text)
        _news_cache.set(cache_key, items)
        return {"ok": True, "feed_id": feed_id, "feed_name": feed["name"],
                "items": items[:limit]}
    except Exception as exc:
        return {"ok": False, "error": f"fetch failed: {exc}"}


def news_feed_list() -> dict:
    return {"ok": True, "feeds": [{"id": f["id"], "name": f["name"]} for f in NEWS_FEEDS]}


def _parse_rss(text: str) -> list[dict]:
    """Minimal RSS/Atom parser using stdlib."""
    items = []
    try:
        # Strip namespaces for simpler parsing
        text = re.sub(r' xmlns(:\w+)?="[^"]*"', '', text, count=20)
        root = ET.fromstring(text)
    except ET.ParseError:
        return items

    # RSS 2.0
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link  = (it.findtext("link") or "").strip()
        date  = (it.findtext("pubDate") or "").strip()
        desc  = (it.findtext("description") or "").strip()
        # Strip HTML from description
        desc = re.sub(r"<[^>]+>", " ", desc)
        desc = re.sub(r"\s+", " ", desc).strip()[:300]
        if title and link:
            items.append({"title": title, "link": link, "date": date, "desc": desc})

    # Atom feeds
    if not items:
        for it in root.iter("entry"):
            title = (it.findtext("title") or "").strip()
            link_el = it.find("link")
            link = link_el.get("href") if link_el is not None else ""
            date = (it.findtext("updated") or it.findtext("published") or "").strip()
            desc = (it.findtext("summary") or "").strip()
            desc = re.sub(r"<[^>]+>", " ", desc)
            desc = re.sub(r"\s+", " ", desc).strip()[:300]
            if title and link:
                items.append({"title": title, "link": link, "date": date, "desc": desc})

    return items


# =============================================================================
# v20: Earnings calendar (Yahoo Finance)
# =============================================================================
# Yahoo's calendar endpoint returns upcoming earnings reports for a symbol.
# Useful for: pre-earnings IV plays, scheduling research, watchlist alerts.

async def yahoo_earnings(symbol: str) -> dict:
    """Fetch upcoming + recent earnings for a symbol from Yahoo's quoteSummary.
    Returns next-earnings-date, EPS estimate, and last 4 quarterly results."""
    symbol = symbol.upper().strip()
    if not symbol:
        return {"ok": False, "error": "symbol required"}
    cache_key = f"earn:{symbol}"
    cached = _quote_cache.get(cache_key)
    if cached: return cached
    try:
        async with guarded_async_client(timeout=15.0) as client:
            r = await client.get(
                YF_QUOTE_SUMMARY_URL.format(symbol=symbol),
                params={"modules": "earnings,calendarEvents,earningsHistory,earningsTrend"},
                headers=YF_HEADERS,
            )
        if r.status_code != 200:
            return {"ok": False, "error": f"yahoo {r.status_code}"}
        data = r.json()
        result = (data.get("quoteSummary", {}).get("result") or [None])[0]
        if not result:
            return {"ok": False, "error": "no data"}

        cal = result.get("calendarEvents", {}) or {}
        earnings = result.get("earnings", {}) or {}
        history = result.get("earningsHistory", {}) or {}
        trend = result.get("earningsTrend", {}) or {}

        # Next earnings date
        ce = cal.get("earnings", {}) or {}
        ed_list = ce.get("earningsDate") or []
        next_earnings_ts = None
        if ed_list:
            ed = ed_list[0]
            if isinstance(ed, dict):
                next_earnings_ts = ed.get("raw")
        next_earnings_date = ""
        if next_earnings_ts:
            from datetime import datetime as _dt
            next_earnings_date = _dt.utcfromtimestamp(next_earnings_ts).strftime("%Y-%m-%d")

        eps_estimate = None
        ee = ce.get("earningsAverage")
        if isinstance(ee, dict):
            eps_estimate = ee.get("raw")

        # Recent earnings history (last 4 quarters)
        recent = []
        for h in (history.get("history") or [])[:4]:
            if isinstance(h, dict):
                actual = h.get("epsActual", {}).get("raw") if isinstance(h.get("epsActual"), dict) else h.get("epsActual")
                est = h.get("epsEstimate", {}).get("raw") if isinstance(h.get("epsEstimate"), dict) else h.get("epsEstimate")
                surprise = h.get("surprisePercent", {}).get("raw") if isinstance(h.get("surprisePercent"), dict) else h.get("surprisePercent")
                quarter = h.get("quarter", {}).get("fmt") if isinstance(h.get("quarter"), dict) else h.get("quarter")
                recent.append({
                    "quarter": quarter,
                    "eps_actual": actual,
                    "eps_estimate": est,
                    "surprise_pct": surprise,
                })

        out = {
            "ok": True,
            "symbol": symbol,
            "next_earnings_date": next_earnings_date,
            "next_eps_estimate": eps_estimate,
            "recent_quarters": recent,
            "days_until_next": _days_until(next_earnings_date),
        }
        _quote_cache.set(cache_key, out)
        return out
    except Exception as exc:
        return {"ok": False, "error": f"fetch failed: {exc}"}


def _days_until(date_str: str) -> int | None:
    if not date_str:
        return None
    try:
        from datetime import date as _date, datetime as _dt
        target = _dt.strptime(date_str, "%Y-%m-%d").date()
        return (target - _date.today()).days
    except Exception:
        return None


async def earnings_calendar_batch(symbols: list[str]) -> dict:
    """Batch lookup for many symbols. Returns dict {symbol: earnings_data}."""
    import asyncio as _aio
    if not symbols:
        return {"ok": True, "calendar": []}
    tasks = [yahoo_earnings(s) for s in symbols]
    results = await _aio.gather(*tasks, return_exceptions=True)
    cal = []
    for sym, res in zip(symbols, results):
        if isinstance(res, Exception):
            cal.append({"symbol": sym, "ok": False, "error": str(res)})
        else:
            cal.append({"symbol": sym, **res})
    # Sort by days_until_next ascending (None last)
    cal.sort(key=lambda x: (x.get("days_until_next") is None,
                              x.get("days_until_next") or 9999))
    return {"ok": True, "calendar": cal}
