# SPDX-License-Identifier: Apache-2.0
# Standard
import math

# Third Party
import pytest

# First Party
from lmcache.v1.distributed.cost_aware.decision import Action, decide
from lmcache.v1.distributed.cost_aware.estimator import CostEstimate, EstimateStatus


@pytest.mark.parametrize(
    "gain,action,reason",
    [
        (
            math.nextafter(1.0, -math.inf),
            Action.RECOMPUTE,
            "benefit_at_or_below_margin",
        ),
        (1.0, Action.RECOMPUTE, "benefit_at_or_below_margin"),
        (math.nextafter(1.0, math.inf), Action.LOAD, "benefit_above_margin"),
    ],
)
def test_margin_boundary(gain: float, action: Action, reason: str) -> None:
    estimate = CostEstimate(
        EstimateStatus.AVAILABLE,
        avoided_prefill_ms=gain,
        incremental_retrieval_ms=0.0,
        net_benefit_ms=gain,
    )
    result = decide(estimate)
    assert result.action is action
    assert result.reason == reason
    assert result == decide(estimate, safety_margin_ms=1.0)
    assert decide(estimate, safety_margin_ms=0).action is Action.LOAD


@pytest.mark.parametrize(
    "margin", [-1.0, float("nan"), float("inf"), float("-inf"), True]
)
def test_invalid_margin(margin: float) -> None:
    estimate = CostEstimate(
        EstimateStatus.AVAILABLE,
        avoided_prefill_ms=3.0,
        incremental_retrieval_ms=1.0,
        net_benefit_ms=2.0,
    )
    result = decide(estimate, safety_margin_ms=margin)
    assert result.action is Action.FALLBACK
    assert result.safety_margin_ms is None


@pytest.mark.parametrize(
    "avoided,retrieval,net",
    [
        (float("nan"), 1.0, 2.0),
        (3.0, -1.0, 2.0),
        (3.0, None, 2.0),
        (3.0, 1.0, float("inf")),
        (3.0, 1.0, 99.0),
    ],
)
def test_invalid_estimate(avoided: float, retrieval: float | None, net: float) -> None:
    estimate = CostEstimate(
        EstimateStatus.AVAILABLE,
        avoided_prefill_ms=avoided,
        incremental_retrieval_ms=retrieval,
        net_benefit_ms=net,
    )
    result = decide(estimate)
    assert result.action is Action.FALLBACK
    assert result.reason == "estimate_invalid"


def test_fallback_preserves_reason() -> None:
    result = decide(CostEstimate(EstimateStatus.FALLBACK, "profile_expired"))
    assert result.action is Action.FALLBACK
    assert result.reason == "profile_expired"
