"""Niche scoring algorithm for the Market Intelligence Engine.

Computes three scores (0-100 each):
  * **demand_score** -- derived from search volume, BSR distribution, and trend
  * **supply_score** -- derived from title count, review barriers, and quality gaps
  * **opportunity_score** -- the composite score:  demand * (1 - supply_difficulty)

Higher opportunity_score means the niche is more attractive.
"""

from __future__ import annotations

import math
import os
import statistics
from dataclasses import dataclass, field

DEMAND_MIDPOINT = int(os.environ.get("MI_DEMAND_MIDPOINT", "5000"))
COMPETITION_MIDPOINT = int(os.environ.get("MI_COMPETITION_MIDPOINT", "50000"))
OPPORTUNITY_MIDPOINT = int(os.environ.get("MI_OPPORTUNITY_MIDPOINT", "500"))


@dataclass
class NicheMetrics:
    """Raw metrics collected for a niche / category."""

    # Demand signals. ``None`` means "not measured" (PA-API, for one, has no
    # search volume, trend or review counts); an unmeasured signal is left
    # out of the score and its weight shared by the measured ones, instead of
    # standing in as an invented "neutral" value.
    avg_monthly_search_volume: float | None = 0
    bsr_values: list[int] = field(default_factory=list)
    trend_slope: float | None = 0  # positive = growing, negative = declining

    # Supply signals
    total_competing_titles: int = 0
    avg_review_count: float | None = 0
    avg_rating: float | None = 0  # 0 / None = no ratings measured
    top_10_avg_reviews: float | None = 0  # avg reviews of top-10 competitors

    # Optional revenue hints
    avg_price: float = 0


@dataclass
class NicheScores:
    demand_score: float = 0
    supply_score: float = 0  # lower = less competition = better for author
    opportunity_score: float = 0
    recommendation: str = ""


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _clamp(value: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, value))


def _weighted(components: list[tuple[float, float]]) -> float | None:
    """Weighted mean of the (score, weight) pairs given, or None if there are none."""
    total = sum(w for _, w in components)
    if not components or total <= 0:
        return None
    return sum(score * w for score, w in components) / total


def measured_signals(m: NicheMetrics) -> tuple[list[str], list[str]]:
    """Names of the signals that were measured / missing for these metrics."""
    signals = {
        "search_volume": m.avg_monthly_search_volume is not None,
        "bsr": bool(m.bsr_values),
        "trend": m.trend_slope is not None,
        "title_count": True,
        "review_counts": m.top_10_avg_reviews is not None,
        "ratings": bool(m.avg_rating),
    }
    return [k for k, v in signals.items() if v], [k for k, v in signals.items() if not v]


def _sigmoid_scale(x: float, midpoint: float, steepness: float = 1.0) -> float:
    """Return a 0-100 value using a sigmoid centred at *midpoint*."""
    try:
        return 100.0 / (1.0 + math.exp(-steepness * (x - midpoint)))
    except OverflowError:
        return 0.0 if x < midpoint else 100.0


# ---------------------------------------------------------------------------
# Public scoring function
# ---------------------------------------------------------------------------


def calculate_niche_scores(metrics: NicheMetrics) -> NicheScores:
    """Compute demand, supply, and opportunity scores from raw niche metrics."""

    demand = _compute_demand(metrics)
    supply = _compute_supply(metrics)
    opportunity = _compute_opportunity(demand, supply)
    recommendation = _generate_recommendation(demand, supply, opportunity)

    return NicheScores(
        demand_score=round(demand, 2),
        supply_score=round(supply, 2),
        opportunity_score=round(opportunity, 2),
        recommendation=recommendation,
    )


# ---------------------------------------------------------------------------
# Demand score (0-100)  -- higher = more demand
# ---------------------------------------------------------------------------


def _compute_demand(m: NicheMetrics) -> float:
    """Search volume 40 %, BSR 40 %, trend 20 % -- over the measured signals only."""
    components: list[tuple[float, float]] = []

    # 1. Search volume: sigmoid centred at 5000 monthly searches
    if m.avg_monthly_search_volume is not None:
        components.append(
            (_sigmoid_scale(m.avg_monthly_search_volume, midpoint=DEMAND_MIDPOINT, steepness=0.0006), 0.40)
        )

    # 2. BSR: lower median BSR => more demand (median 50k maps to ~50)
    if m.bsr_values:
        median_bsr = statistics.median(m.bsr_values)
        components.append((100 - _sigmoid_scale(median_bsr, midpoint=COMPETITION_MIDPOINT, steepness=0.00004), 0.40))

    # 3. Trend: slope of +0.1 => ~65; -0.1 => ~35
    if m.trend_slope is not None:
        components.append((_clamp(50 + m.trend_slope * 150), 0.20))

    demand = _weighted(components)
    # No demand signal at all: the midpoint, and measured_signals() says so.
    return _clamp(demand if demand is not None else 50.0)


# ---------------------------------------------------------------------------
# Supply score (0-100) -- higher = MORE competition (harder to enter)
# ---------------------------------------------------------------------------


def _compute_supply(m: NicheMetrics) -> float:
    """Title count 35 %, review barrier 40 %, quality saturation 25 % -- measured signals only."""
    components: list[tuple[float, float]] = [
        (_sigmoid_scale(m.total_competing_titles, midpoint=OPPORTUNITY_MIDPOINT, steepness=0.006), 0.35)
    ]
    # High average reviews in top-10 means hard to break in
    if m.top_10_avg_reviews is not None:
        components.append((_sigmoid_scale(m.top_10_avg_reviews, midpoint=200, steepness=0.015), 0.40))
    # Higher avg rating in the category -> less quality gap
    if m.avg_rating:
        components.append((_clamp((m.avg_rating / 5.0) * 100), 0.25))
    supply = _weighted(components)
    return _clamp(supply if supply is not None else 50.0)


# ---------------------------------------------------------------------------
# Opportunity score
# ---------------------------------------------------------------------------


def _compute_opportunity(demand: float, supply: float) -> float:
    """opportunity = demand * (1 - supply_difficulty / 100)"""
    supply_difficulty = supply / 100.0
    opp = demand * (1 - supply_difficulty * 0.7)  # 0.7 dampening factor
    return _clamp(opp)


# ---------------------------------------------------------------------------
# Recommendation text
# ---------------------------------------------------------------------------


def _generate_recommendation(demand: float, supply: float, opportunity: float) -> str:
    if opportunity >= 75:
        return (
            "Excellent opportunity. High demand with manageable competition. " "Strongly consider entering this niche."
        )
    if opportunity >= 55:
        return (
            "Good opportunity. Solid demand exists but competition is moderate. "
            "Differentiate with quality content and strong positioning."
        )
    if opportunity >= 35:
        return (
            "Moderate opportunity. Demand is present but competition is notable. "
            "Success requires a strong unique angle and marketing effort."
        )
    return (
        "Challenging niche. Either demand is low or competition is very high. "
        "Consider refining your niche or exploring adjacent categories."
    )
