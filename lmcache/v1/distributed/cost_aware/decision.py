# SPDX-License-Identifier: Apache-2.0
"""Compare validated offline costs against the safety margin."""

# Standard
from dataclasses import dataclass
from enum import Enum

# First Party
from lmcache.v1.distributed.cost_aware.estimator import CostEstimate, EstimateStatus
from lmcache.v1.distributed.cost_aware.profile import finite_cost


class Action(Enum):
    """The economic decision or its non-economic disposition."""

    LOAD = "load"
    RECOMPUTE = "recompute"
    FALLBACK = "fallback"
    MISS = "miss"


@dataclass(frozen=True)
class Decision:
    """Action, reason, valid margin in ms, and its source estimate."""

    action: Action
    reason: str
    safety_margin_ms: float | None
    estimate: CostEstimate


def decide(estimate: CostEstimate, *, safety_margin_ms: float = 1.0) -> Decision:
    """Choose Load only when the net benefit strictly exceeds the margin.

    Invalid data or margin yields fallback. A confirmed miss is separate from
    an economic Recompute. This function does not apply the action.
    """
    if not finite_cost(safety_margin_ms):
        return Decision(Action.FALLBACK, "estimate_invalid", None, estimate)
    if estimate.status is EstimateStatus.MISS:
        return Decision(
            Action.MISS, "no_external_candidate", safety_margin_ms, estimate
        )
    if estimate.status is EstimateStatus.FALLBACK:
        return Decision(
            Action.FALLBACK,
            estimate.reason or "estimate_invalid",
            safety_margin_ms,
            estimate,
        )

    avoided = estimate.avoided_prefill_ms
    retrieval = estimate.incremental_retrieval_ms
    net = estimate.net_benefit_ms
    if (
        avoided is None
        or isinstance(avoided, bool)
        or not finite_cost(abs(avoided))
        or retrieval is None
        or not finite_cost(retrieval)
        or net is None
        or isinstance(net, bool)
        or not finite_cost(abs(net))
        or net != avoided - retrieval
    ):
        return Decision(Action.FALLBACK, "estimate_invalid", safety_margin_ms, estimate)
    if net > safety_margin_ms:
        return Decision(Action.LOAD, "benefit_above_margin", safety_margin_ms, estimate)
    return Decision(
        Action.RECOMPUTE, "benefit_at_or_below_margin", safety_margin_ms, estimate
    )
