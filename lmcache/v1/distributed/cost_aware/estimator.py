# SPDX-License-Identifier: Apache-2.0
"""Estimate costs after baseline plan readiness without touching serving state."""

# Standard
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
import logging

# First Party
from lmcache.v1.distributed.cost_aware.profile import (
    ProfileLoadResult,
    finite_cost,
    valid_cell,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RetrievalKey:
    """The calibrated path and byte buckets for a complete retrieval candidate."""

    tier: str
    transfer_path: str
    l2_adapters: tuple[str, ...]
    layout: str
    load_class: str
    l2_byte_bucket: int
    restore_byte_bucket: int


@dataclass(frozen=True)
class Candidate:
    """A confirmed external prefix after APC accounting and final-token replay."""

    prompt_tokens: int
    apc_tokens: int
    hit_end_tokens: int
    effective_cached_tokens: int
    prefill_fingerprint: str
    retrieval_key: RetrievalKey


@dataclass(frozen=True)
class RetrievalCalibration:
    """Two calibrated post-plan spans and their measured intersection in ms."""

    key: RetrievalKey
    prefill_profile_id: str
    data_kind: str
    valid_until_utc: datetime
    l2_ready_ms: float
    gpu_ready_ms: float
    overlap_ms: float


class EstimateStatus(Enum):
    """Availability of economic inputs for an attempt."""

    AVAILABLE = "available"
    FALLBACK = "fallback"
    MISS = "miss"


@dataclass(frozen=True)
class CostEstimate:
    """An estimate in ms, or missing costs with a reason."""

    status: EstimateStatus
    reason: str | None = None
    profile_id: str | None = None
    profile_age_ms: float | None = None
    avoided_prefill_ms: float | None = None
    incremental_retrieval_ms: float | None = None
    net_benefit_ms: float | None = None
    l2_ready_ms: float | None = None
    gpu_ready_ms: float | None = None
    overlap_ms: float | None = None
    recompute_prefill_ms: float | None = None
    remaining_prefill_ms: float | None = None


def _valid_candidate(candidate: Candidate) -> bool:
    prompt, apc = candidate.prompt_tokens, candidate.apc_tokens
    hit_end, effective = candidate.hit_end_tokens, candidate.effective_cached_tokens
    return (
        valid_cell(prompt, apc)
        and valid_cell(prompt, effective)
        and type(hit_end) is int
        and apc < hit_end <= prompt
        and effective == min(hit_end, prompt - 1)
    )


def _valid_retrieval_key(key: RetrievalKey) -> bool:
    if (
        not key.transfer_path
        or not key.layout
        or not key.load_class
        or type(key.l2_byte_bucket) is not int
        or type(key.restore_byte_bucket) is not int
        or key.restore_byte_bucket <= 0
    ):
        return False
    if key.tier == "l1":
        return not key.l2_adapters and key.l2_byte_bucket == 0
    return (
        key.tier in ("l2", "mixed")
        and key.l2_byte_bucket > 0
        and bool(key.l2_adapters)
        and all(key.l2_adapters)
        and len(set(key.l2_adapters)) == len(key.l2_adapters)
    )


def _incremental_retrieval(retrieval: RetrievalCalibration) -> float | None:
    l2, gpu, overlap = (
        retrieval.l2_ready_ms,
        retrieval.gpu_ready_ms,
        retrieval.overlap_ms,
    )
    if not all(finite_cost(cost) for cost in (l2, gpu, overlap)):
        return None
    if overlap > min(l2, gpu) or (retrieval.key.tier == "l1" and l2 != 0):
        return None
    # Subtract the intersection first so a finite union cannot overflow in the sum.
    total = max(l2, gpu) + (min(l2, gpu) - overlap)
    return total if finite_cost(total) else None


def estimate_cost(
    candidate: Candidate | None,
    prefill: ProfileLoadResult,
    retrieval: RetrievalCalibration | None,
    *,
    now_utc: datetime,
    allow_fixture: bool = False,
) -> CostEstimate:
    """Estimate avoided prefill and incremental critical-path retrieval in ms.

    A missing candidate indicates a confirmed natural miss. A hit requires a
    compatible, currently valid prefill snapshot and retrieval calibration.
    The two retrieval spans already include their respective waits.
    `now_utc` is an aware UTC time. `allow_fixture` is for test callers.
    """
    if candidate is None:
        return CostEstimate(EstimateStatus.MISS, "no_external_candidate")
    utc_offset = timezone.utc.utcoffset(None)
    if now_utc.utcoffset() != utc_offset or not _valid_candidate(candidate):
        return CostEstimate(EstimateStatus.FALLBACK, "estimate_invalid")
    if not _valid_retrieval_key(candidate.retrieval_key):
        return CostEstimate(EstimateStatus.FALLBACK, "estimate_invalid")

    snapshot = prefill.snapshot
    if snapshot is None:
        return CostEstimate(
            EstimateStatus.FALLBACK, prefill.reason or "profile_incompatible"
        )
    profile_id = snapshot.profile_id
    if (
        candidate.prefill_fingerprint != snapshot.fingerprint
        or now_utc < snapshot.collected_at_utc
        or (snapshot.data_kind == "fixture" and not allow_fixture)
    ):
        return CostEstimate(EstimateStatus.FALLBACK, "profile_incompatible", profile_id)
    if now_utc >= snapshot.valid_until_utc:
        return CostEstimate(EstimateStatus.FALLBACK, "profile_expired", profile_id)

    try:
        recompute = snapshot.prefill(
            candidate.prompt_tokens, candidate.apc_tokens
        ).elapsed_ms
        load = snapshot.prefill(
            candidate.prompt_tokens, candidate.effective_cached_tokens
        ).elapsed_ms
    except OverflowError:
        logger.exception("Prefill profile interpolation overflowed")
        return CostEstimate(EstimateStatus.FALLBACK, "estimate_invalid", profile_id)
    if recompute is None or load is None:
        return CostEstimate(EstimateStatus.FALLBACK, "missing_signal", profile_id)

    profile_age_ms = (now_utc - snapshot.collected_at_utc).total_seconds() * 1000
    avoided = recompute - load
    if retrieval is None or retrieval.key != candidate.retrieval_key:
        return CostEstimate(
            EstimateStatus.FALLBACK,
            "missing_signal",
            profile_id,
            profile_age_ms,
            avoided_prefill_ms=avoided,
        )
    if (
        retrieval.prefill_profile_id != profile_id
        or retrieval.data_kind not in ("fixture", "measured")
        or (retrieval.data_kind == "fixture" and not allow_fixture)
        or retrieval.valid_until_utc.utcoffset() != utc_offset
    ):
        return CostEstimate(EstimateStatus.FALLBACK, "profile_incompatible", profile_id)
    if now_utc >= retrieval.valid_until_utc:
        return CostEstimate(EstimateStatus.FALLBACK, "profile_expired", profile_id)
    incremental = _incremental_retrieval(retrieval)
    if incremental is None:
        return CostEstimate(EstimateStatus.FALLBACK, "estimate_invalid", profile_id)
    net = avoided - incremental
    if not finite_cost(abs(net)):
        return CostEstimate(EstimateStatus.FALLBACK, "estimate_invalid", profile_id)
    return CostEstimate(
        status=EstimateStatus.AVAILABLE,
        profile_id=profile_id,
        profile_age_ms=profile_age_ms,
        avoided_prefill_ms=avoided,
        incremental_retrieval_ms=incremental,
        net_benefit_ms=net,
        l2_ready_ms=retrieval.l2_ready_ms,
        gpu_ready_ms=retrieval.gpu_ready_ms,
        overlap_ms=retrieval.overlap_ms,
        recompute_prefill_ms=recompute,
        remaining_prefill_ms=load,
    )
