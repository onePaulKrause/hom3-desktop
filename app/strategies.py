"""
v16 -- Paulie strategy plugin system.

Each strategy is a self-contained class with a name, default parameters, and
a score_markets() method. The Paulie orchestrator runs every active strategy
each cycle and lets the capital allocator decide stake sizes based on each
strategy's track record.

Adding a new strategy: subclass Strategy, implement score_markets(), register
it in STRATEGIES dict at the bottom.

Each strategy returns a list of Candidate(score, market, side, reasoning,
fingerprint) -- fingerprint is the rich JSON snapshot persisted to
arena_pick_fingerprints for later learning.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


# =============================================================================
# Common types
# =============================================================================

@dataclass
class Candidate:
    score: float                  # higher = stronger conviction
    market: Any                   # PolyMarket instance
    side: str                     # 'YES' or 'NO'
    reasoning: str                # human-readable
    fingerprint: dict             # full JSON snapshot for learning


# =============================================================================
# Base class
# =============================================================================

class Strategy:
    """Override these in subclasses."""
    name: str = "base"
    version: str = "v0"
    description: str = ""

    # Default parameters - subclasses override.
    # These are persisted in arena_strategy_state and can be tuned over time.
    default_params: dict = {}

    def __init__(self, params: dict | None = None):
        self.params = {**self.default_params, **(params or {})}

    async def score_markets(self, snap, top_traders: list[dict] | None = None) -> list[Candidate]:
        """Return ranked candidates. Subclass must implement."""
        raise NotImplementedError

    def _make_fingerprint(self, market, side, score, score_breakdown,
                           extra_state: dict | None = None) -> dict:
        """Standard fingerprint shape every strategy uses."""
        chosen_price = market.yes_price if side == "YES" else market.no_price
        days_to_end = None
        if market.end_dt:
            days_to_end = round((market.end_dt - datetime.now(tz=timezone.utc))
                                 .total_seconds() / 86400, 2)
        market_state = {
            "yes_price":   round(market.yes_price, 4),
            "no_price":    round(market.no_price, 4),
            "liquidity":   round(market.liquidity, 2),
            "volume_24h":  round(market.volume_24h, 2),
            "vol_ratio":   round(market.volume_24h / max(market.liquidity, 1), 3),
            "move_pct_1h": round(market.move_pct_1h, 3),
            "days_to_end": days_to_end,
            "chosen_side":  side,
            "chosen_price": round(chosen_price, 4),
        }
        if extra_state:
            market_state.update(extra_state)
        return {
            "strategy_name":   f"{self.name}_{self.version}",
            "strategy_params": dict(self.params),
            "market_state":    market_state,
            "score_breakdown": score_breakdown,
            "total_score":     score,
            "expected_resolution": market.end_dt.isoformat() if market.end_dt else None,
        }


# =============================================================================
# 1. VOLUME BREAKOUT
# =============================================================================

class VolumeBreakoutStrategy(Strategy):
    name = "volume_breakout"
    version = "v1"
    description = ("Markets with 24h volume >= Nx liquidity. Thesis: unusual "
                   "interest = informed money entering = directional edge.")
    default_params = {
        "entry_band":          [0.05, 0.25],
        "min_days_to_resolve": 7,
        "min_liquidity":       1000,
        "vol_breakout_x":      10.0,
        "vol_elevated_x":      3.0,
        "sweet_spot_band":     [0.08, 0.18],
    }

    async def score_markets(self, snap, top_traders=None) -> list[Candidate]:
        candidates = []
        now_dt = datetime.now(tz=timezone.utc)
        p = self.params

        for m in snap.markets:
            cheaper_price = min(m.yes_price, m.no_price)
            if not (p["entry_band"][0] <= cheaper_price <= p["entry_band"][1]):
                continue
            if m.end_dt is None:
                continue
            days = (m.end_dt - now_dt).total_seconds() / 86400
            if days < p["min_days_to_resolve"]:
                continue
            if m.liquidity < p["min_liquidity"]:
                continue

            score = 0.0
            breakdown = {}
            vol_ratio = m.volume_24h / max(m.liquidity, 1)
            if vol_ratio >= p["vol_breakout_x"]:
                score += 50
                breakdown["volume_breakout"] = 50
            elif vol_ratio >= p["vol_elevated_x"]:
                score += 20
                breakdown["volume_elevated"] = 20

            if abs(m.move_pct_1h) >= 5:
                score += 15
                breakdown["one_hour_move"] = 15

            ss = p["sweet_spot_band"]
            if ss[0] <= cheaper_price <= ss[1]:
                score += 10
                breakdown["sweet_spot"] = 10

            if days < 30:
                score += 5
                breakdown["time_urgency"] = 5

            if score > 0:
                side = "YES" if m.yes_price <= m.no_price else "NO"
                fp = self._make_fingerprint(m, side, score, breakdown)
                reasoning = (f"VolumeBreakout: {side} @ {cheaper_price:.3f} | "
                             f"vol {vol_ratio:.1f}x liq")
                candidates.append(Candidate(score, m, side, reasoning, fp))
        candidates.sort(key=lambda c: c.score, reverse=True)
        return candidates


# =============================================================================
# 2. WHALE FOLLOW
# =============================================================================

class WhaleFollowStrategy(Strategy):
    name = "whale_follow"
    version = "v1"
    description = ("3+ top-100 traders converge on same market within 24h. "
                   "Thesis: persistent winners have edge worth following.")
    default_params = {
        "entry_band":          [0.05, 0.50],
        "min_days_to_resolve": 5,
        "min_liquidity":       500,
        "min_trader_overlap":  3,         # how many top traders converging
        "score_per_overlap":   25,        # bonus per converging trader
    }

    async def score_markets(self, snap, top_traders=None) -> list[Candidate]:
        candidates = []
        now_dt = datetime.now(tz=timezone.utc)
        p = self.params

        # snap should have arb_opportunities or collab data. We use arb_opportunities
        # field if present, else derive from snap.collab_signals if available.
        collab = getattr(snap, "collab_signals", None) or []
        if not collab:
            return []

        # Each collab entry: {slug, side, traders: [list], started_ts}
        for c in collab:
            n = len(c.get("traders", []))
            if n < p["min_trader_overlap"]:
                continue
            slug = c.get("slug")
            side = c.get("side", "YES")
            market = next((m for m in snap.markets if m.slug == slug), None)
            if not market:
                continue
            chosen_price = market.yes_price if side == "YES" else market.no_price
            if not (p["entry_band"][0] <= chosen_price <= p["entry_band"][1]):
                continue
            if market.end_dt is None:
                continue
            days = (market.end_dt - now_dt).total_seconds() / 86400
            if days < p["min_days_to_resolve"]:
                continue
            if market.liquidity < p["min_liquidity"]:
                continue

            score = n * p["score_per_overlap"]
            breakdown = {"trader_overlap": score}
            extra = {"converging_traders": n}
            fp = self._make_fingerprint(market, side, score, breakdown, extra_state=extra)
            reasoning = f"WhaleFollow: {side} @ {chosen_price:.3f} | {n} top-100 traders converging"
            candidates.append(Candidate(score, market, side, reasoning, fp))

        candidates.sort(key=lambda c: c.score, reverse=True)
        return candidates


# =============================================================================
# 3. CONTRARIAN LONG-TAIL
# =============================================================================

class ContrarianLongTailStrategy(Strategy):
    name = "contrarian_longtail"
    version = "v1"
    description = ("Markets priced 3-8c YES with high volume. Thesis: "
                   "deep-out-of-money pays asymmetric. Most lose, occasional "
                   "10-20x wins make it up.")
    default_params = {
        "yes_price_band":      [0.03, 0.08],
        "min_days_to_resolve": 14,
        "min_liquidity":       2000,        # need real liquidity for the longshot
        "min_volume_24h":      10000,       # interest must be there
    }

    async def score_markets(self, snap, top_traders=None) -> list[Candidate]:
        candidates = []
        now_dt = datetime.now(tz=timezone.utc)
        p = self.params

        for m in snap.markets:
            if not (p["yes_price_band"][0] <= m.yes_price <= p["yes_price_band"][1]):
                continue
            if m.end_dt is None:
                continue
            days = (m.end_dt - now_dt).total_seconds() / 86400
            if days < p["min_days_to_resolve"]:
                continue
            if m.liquidity < p["min_liquidity"]:
                continue
            if m.volume_24h < p["min_volume_24h"]:
                continue

            # Lower price = bigger payoff, higher score
            payoff_multiplier = 1.0 / max(m.yes_price, 0.01)
            score = 30 + min(payoff_multiplier * 2, 30)
            breakdown = {"longshot_payoff": round(score, 1)}

            # Bonus: volume well above floor
            vol_ratio = m.volume_24h / p["min_volume_24h"]
            if vol_ratio > 3:
                score += 10
                breakdown["volume_bonus"] = 10

            side = "YES"
            fp = self._make_fingerprint(m, side, score, breakdown)
            reasoning = (f"ContrarianLongTail: YES @ {m.yes_price:.3f} | "
                         f"{payoff_multiplier:.0f}x payoff potential")
            candidates.append(Candidate(score, m, side, reasoning, fp))

        candidates.sort(key=lambda c: c.score, reverse=True)
        return candidates


# =============================================================================
# 4. TIME DECAY SNIPER (favorite-grinder)
# =============================================================================

class TimeDecaySniperStrategy(Strategy):
    name = "time_decay_sniper"
    version = "v1"
    description = ("Heavy favorites resolving within 7d. Thesis: late-stage "
                   "favorites converge to 100c; collect the small spread.")
    default_params = {
        "favorite_price_band":  [0.70, 0.92],
        "max_days_to_resolve":  7,
        "min_days_to_resolve":  0.5,        # at least 12h out
        "min_liquidity":        1000,
        "min_volume_24h":       1000,
        # Max move in last hour - if market is volatile, skip (favorite could flip)
        "max_recent_volatility_pct": 8.0,
    }

    async def score_markets(self, snap, top_traders=None) -> list[Candidate]:
        candidates = []
        now_dt = datetime.now(tz=timezone.utc)
        p = self.params

        for m in snap.markets:
            # Pick whichever side is the favorite
            if m.yes_price >= p["favorite_price_band"][0] and m.yes_price <= p["favorite_price_band"][1]:
                side, fav_price = "YES", m.yes_price
            elif m.no_price >= p["favorite_price_band"][0] and m.no_price <= p["favorite_price_band"][1]:
                side, fav_price = "NO", m.no_price
            else:
                continue
            if m.end_dt is None:
                continue
            days = (m.end_dt - now_dt).total_seconds() / 86400
            if days > p["max_days_to_resolve"] or days < p["min_days_to_resolve"]:
                continue
            if m.liquidity < p["min_liquidity"]:
                continue
            if m.volume_24h < p["min_volume_24h"]:
                continue
            if abs(m.move_pct_1h) > p["max_recent_volatility_pct"]:
                continue

            # Score: closer to resolution AND higher fav_price (more confidence) = better
            time_score = (1 - days / p["max_days_to_resolve"]) * 25
            confidence_score = (fav_price - p["favorite_price_band"][0]) * 100
            score = time_score + confidence_score
            breakdown = {
                "time_proximity": round(time_score, 1),
                "favorite_confidence": round(confidence_score, 1),
            }

            fp = self._make_fingerprint(m, side, score, breakdown)
            reasoning = (f"TimeDecay: {side} @ {fav_price:.3f} | "
                         f"{days:.1f}d to resolve · expected payoff "
                         f"{(1-fav_price)/fav_price*100:.1f}%")
            candidates.append(Candidate(score, m, side, reasoning, fp))

        candidates.sort(key=lambda c: c.score, reverse=True)
        return candidates


# =============================================================================
# 5. SENTIMENT DIVERGENCE
# =============================================================================

class SentimentDivergenceStrategy(Strategy):
    name = "sentiment_divergence"
    version = "v1"
    description = ("Mismatch between price action and conviction. Either price "
                   "stable but volume climbing (impending repricing) or price "
                   "moved without volume (likely reversal).")
    default_params = {
        "entry_band":          [0.10, 0.60],
        "min_days_to_resolve": 7,
        "min_liquidity":       1000,
        # Type A: low price move but high volume = pressure building
        "stable_price_threshold":   2.0,    # |move_1h| <= 2%
        "high_volume_ratio":        8.0,    # vol >= 8x liquidity
        # Type B: big price move but low volume = unsustainable
        "big_move_threshold":       8.0,    # |move_1h| >= 8%
        "low_volume_ratio":         2.0,    # vol <= 2x liquidity
    }

    async def score_markets(self, snap, top_traders=None) -> list[Candidate]:
        candidates = []
        now_dt = datetime.now(tz=timezone.utc)
        p = self.params

        for m in snap.markets:
            cheaper_price = min(m.yes_price, m.no_price)
            if not (p["entry_band"][0] <= cheaper_price <= p["entry_band"][1]):
                continue
            if m.end_dt is None:
                continue
            days = (m.end_dt - now_dt).total_seconds() / 86400
            if days < p["min_days_to_resolve"]:
                continue
            if m.liquidity < p["min_liquidity"]:
                continue

            vol_ratio = m.volume_24h / max(m.liquidity, 1)
            move_abs = abs(m.move_pct_1h)
            score = 0.0
            breakdown = {}
            divergence_type = None

            # Type A: pressure building (low move, high volume)
            if move_abs <= p["stable_price_threshold"] and vol_ratio >= p["high_volume_ratio"]:
                score = 35 + min((vol_ratio - p["high_volume_ratio"]) * 2, 15)
                breakdown["pressure_building"] = round(score, 1)
                divergence_type = "pressure_building"
                # Side: cheaper side gets the bet (more upside on repricing)
                side = "YES" if m.yes_price <= m.no_price else "NO"

            # Type B: unsustainable move (big move, low volume) → fade it
            elif move_abs >= p["big_move_threshold"] and vol_ratio <= p["low_volume_ratio"]:
                score = 30 + min(move_abs - p["big_move_threshold"], 15)
                breakdown["unsustainable_move"] = round(score, 1)
                divergence_type = "fade_move"
                # Fade: bet AGAINST the side that moved up
                side = "NO" if m.move_pct_1h > 0 else "YES"

            else:
                continue

            extra = {"divergence_type": divergence_type}
            fp = self._make_fingerprint(m, side, score, breakdown, extra_state=extra)
            reasoning = (f"SentimentDivergence({divergence_type}): {side} @ "
                         f"{(m.yes_price if side == 'YES' else m.no_price):.3f}")
            candidates.append(Candidate(score, m, side, reasoning, fp))

        candidates.sort(key=lambda c: c.score, reverse=True)
        return candidates


# =============================================================================
# Registry
# =============================================================================

STRATEGY_CLASSES = {
    "volume_breakout":      VolumeBreakoutStrategy,
    "whale_follow":         WhaleFollowStrategy,
    "contrarian_longtail":  ContrarianLongTailStrategy,
    "time_decay_sniper":    TimeDecaySniperStrategy,
    "sentiment_divergence": SentimentDivergenceStrategy,
}


def list_strategy_names() -> list[str]:
    return list(STRATEGY_CLASSES.keys())


def get_strategy(name: str, params: dict | None = None) -> Strategy | None:
    cls = STRATEGY_CLASSES.get(name)
    if not cls:
        return None
    return cls(params=params)
