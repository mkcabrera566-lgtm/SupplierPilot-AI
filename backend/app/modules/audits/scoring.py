"""Deterministic Python audit risk scoring engine (ADR-007).

LLMs are strictly forbidden from fabricating overall audit scores or risk tiers.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

RiskTier = Literal["low", "medium", "high", "critical"]


@dataclass(frozen=True)
class ScoreInputItem:
    verdict: str  # pass | fail | partial | needs_review
    severity: str  # critical | major | minor | observation
    weight: Decimal


@dataclass(frozen=True)
class DeterministicRiskScore:
    overall_score: Decimal
    risk_tier: RiskTier
    breakdown: dict


_VERDICT_FACTORS = {
    "pass": Decimal("1.0"),
    "partial": Decimal("0.5"),
    "needs_review": Decimal("0.5"),
    "fail": Decimal("0.0"),
}


def compute_deterministic_risk_score(items: list[ScoreInputItem]) -> DeterministicRiskScore:
    """Compute reproducible weighted compliance score (0.00-100.00) and risk tier."""
    if not items:
        return DeterministicRiskScore(
            overall_score=Decimal("0.00"),
            risk_tier="high",
            breakdown={"total_items": 0, "rule": "empty_checklist_defaults_high"},
        )

    total_weight = Decimal(0)
    earned_weight = Decimal(0)
    critical_fails = 0
    major_fails = 0
    needs_review_count = 0

    for it in items:
        w = max(Decimal("0.01"), Decimal(str(it.weight or Decimal(10))))
        total_weight += w
        factor = _VERDICT_FACTORS.get(it.verdict, Decimal("0.5"))
        earned_weight += w * factor

        if it.verdict == "fail" and it.severity == "critical":
            critical_fails += 1
        elif it.verdict == "fail" and it.severity == "major":
            major_fails += 1
        elif it.verdict == "needs_review":
            needs_review_count += 1

    raw_score = (earned_weight / total_weight) * Decimal(100)
    score = raw_score.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    if critical_fails > 0 or score < Decimal("50.00"):
        tier: RiskTier = "critical"
    elif major_fails >= 2 or score < Decimal("70.00"):
        tier = "high"
    elif major_fails == 1 or needs_review_count > 0 or score < Decimal("85.00"):
        tier = "medium"
    else:
        tier = "low"

    return DeterministicRiskScore(
        overall_score=score,
        risk_tier=tier,
        breakdown={
            "rules_version": "rules-v1",
            "total_items": len(items),
            "critical_fails": critical_fails,
            "major_fails": major_fails,
            "needs_review_count": needs_review_count,
            "weighted_score": str(score),
        },
    )
