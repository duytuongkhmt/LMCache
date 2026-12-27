# SPDX-License-Identifier: Apache-2.0
# Standard
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

# Third Party
import pytest

# First Party
from lmcache.v1.distributed.cost_aware.decision import Action, decide
from lmcache.v1.distributed.cost_aware.estimator import (
    Candidate,
    EstimateStatus,
    RetrievalCalibration,
    RetrievalKey,
    estimate_cost,
)
from lmcache.v1.distributed.cost_aware.profile import ProfileLoadResult, load_profile

# Local
from .test_cost_aware_profile import profile_file as profile_file
from .test_cost_aware_profile_cli import profile_inputs as profile_inputs

NOW = datetime(2026, 2, 1, tzinfo=timezone.utc)
EXPIRY = datetime(2099, 1, 1, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    "tier,l2_ms,gpu_ms,overlap_ms,incremental_ms,action",
    [
        ("l1", 0.0, 0.5, 0.0, 0.5, Action.LOAD),
        ("l2", 1.5, 0.5, 0.0, 2.0, Action.RECOMPUTE),
        ("mixed", 1.0, 1.0, 0.5, 1.5, Action.RECOMPUTE),
    ],
)
def test_profile_to_decision(
    profile_file: tuple[Path, str],
    tier: str,
    l2_ms: float,
    gpu_ms: float,
    overlap_ms: float,
    incremental_ms: float,
    action: Action,
) -> None:
    path, fingerprint = profile_file
    prefill = load_profile(path, fingerprint=fingerprint, now_utc=NOW)
    key = RetrievalKey(
        tier=tier,
        transfer_path="test-transfer",
        l2_adapters=() if tier == "l1" else ("test-adapter",),
        layout="test-layout",
        load_class="single",
        l2_byte_bucket=0 if tier == "l1" else 1024,
        restore_byte_bucket=2048,
    )
    candidate = Candidate(64, 0, 32, 32, fingerprint, key)
    retrieval = RetrievalCalibration(
        key, "fixture-profile", "fixture", EXPIRY, l2_ms, gpu_ms, overlap_ms
    )
    estimate = estimate_cost(
        candidate, prefill, retrieval, now_utc=NOW, allow_fixture=True
    )
    assert estimate.avoided_prefill_ms == 2
    assert estimate.incremental_retrieval_ms == incremental_ms
    recompute, remaining = estimate.recompute_prefill_ms, estimate.remaining_prefill_ms
    assert recompute is not None and remaining is not None
    assert recompute - remaining == estimate.avoided_prefill_ms
    assert (estimate.l2_ready_ms, estimate.gpu_ready_ms) == (l2_ms, gpu_ms)
    assert estimate.net_benefit_ms == 2 - incremental_ms
    result = decide(estimate)
    assert result.action is action
    assert result.estimate.profile_id == "fixture-profile"
    assert result.safety_margin_ms == 1.0


@pytest.fixture
def inputs(
    profile_file: tuple[Path, str],
) -> tuple[Candidate, ProfileLoadResult, RetrievalCalibration]:
    """Load a prefill fixture and pair it with a labeled calibration."""
    path, fingerprint = profile_file
    profile = load_profile(path, fingerprint=fingerprint, now_utc=NOW)
    key = RetrievalKey(
        "mixed", "test-transfer", ("test-adapter",), "test-layout", "single", 1024, 2048
    )
    return (
        Candidate(96, 16, 32, 32, fingerprint, key),
        profile,
        RetrievalCalibration(key, "fixture-profile", "fixture", EXPIRY, 2.0, 3.0, 1.0),
    )


def test_existing_apc_is_already_accounted_for(
    inputs: tuple[Candidate, ProfileLoadResult, RetrievalCalibration],
) -> None:
    result = estimate_cost(*inputs, now_utc=NOW, allow_fixture=True)
    assert result.status is EstimateStatus.AVAILABLE
    assert result.avoided_prefill_ms == 1
    assert result.incremental_retrieval_ms == 4
    assert result.net_benefit_ms == -3


@pytest.mark.parametrize(
    "prompt,apc,hit,effective,reason",
    [
        (0, 0, 32, 32, "estimate_invalid"),
        (64, -1, 32, 32, "estimate_invalid"),
        (64, 64, 64, 63, "estimate_invalid"),
        (64, 32, 32, 32, "estimate_invalid"),
        (64, 16, 32, 48, "estimate_invalid"),
        (64, 0, 65, 63, "estimate_invalid"),
        (64, 0, 64, 64, "estimate_invalid"),
        (64, 0, 64, 63, "missing_signal"),
        (160, 0, 32, 32, "missing_signal"),
    ],
)
def test_prefix_and_interpolation_coverage(
    inputs: tuple[Candidate, ProfileLoadResult, RetrievalCalibration],
    prompt: int,
    apc: int,
    hit: int,
    effective: int,
    reason: str,
) -> None:
    candidate, profile, retrieval = inputs
    candidate = replace(
        candidate,
        prompt_tokens=prompt,
        apc_tokens=apc,
        hit_end_tokens=hit,
        effective_cached_tokens=effective,
    )
    result = estimate_cost(
        candidate, profile, retrieval, now_utc=NOW, allow_fixture=True
    )
    assert result.status is EstimateStatus.FALLBACK
    assert result.reason == reason
    assert result.net_benefit_ms is None


@pytest.mark.parametrize(
    "issue,reason",
    [
        ("missing", "missing_signal"),
        ("bucket", "missing_signal"),
        ("expired", "profile_expired"),
        ("profile_id", "profile_incompatible"),
        ("overlap_too_large", "estimate_invalid"),
        ("overlap_negative", "estimate_invalid"),
        ("overlap_nan", "estimate_invalid"),
        ("gpu_infinity", "estimate_invalid"),
        ("l2_negative", "estimate_invalid"),
        ("l1_has_l2_span", "estimate_invalid"),
    ],
)
def test_retrieval_calibration_failures(
    inputs: tuple[Candidate, ProfileLoadResult, RetrievalCalibration],
    issue: str,
    reason: str,
) -> None:
    candidate, profile, calibration = inputs
    calibrations = {
        "bucket": replace(
            calibration, key=replace(calibration.key, restore_byte_bucket=4096)
        ),
        "expired": replace(calibration, valid_until_utc=NOW),
        "profile_id": replace(calibration, prefill_profile_id="different"),
        "overlap_too_large": replace(calibration, overlap_ms=2.1),
        "overlap_negative": replace(calibration, overlap_ms=-0.1),
        "overlap_nan": replace(calibration, overlap_ms=float("nan")),
        "gpu_infinity": replace(calibration, gpu_ready_ms=float("inf")),
        "l2_negative": replace(calibration, l2_ready_ms=-1.0),
        "missing": None,
    }
    if issue == "l1_has_l2_span":
        key = replace(calibration.key, tier="l1", l2_adapters=(), l2_byte_bucket=0)
        candidate = replace(candidate, retrieval_key=key)
        calibration = replace(calibration, key=key, overlap_ms=0)
    retrieval = calibrations.get(issue, calibration)
    result = estimate_cost(
        candidate, profile, retrieval, now_utc=NOW, allow_fixture=True
    )
    assert result.status is EstimateStatus.FALLBACK
    assert result.reason == reason
    assert result.incremental_retrieval_ms is None


def test_profile_freshness_and_fixture_gate(
    inputs: tuple[Candidate, ProfileLoadResult, RetrievalCalibration],
) -> None:
    candidate, profile, retrieval = inputs
    assert (
        estimate_cost(
            candidate, profile, retrieval, now_utc=EXPIRY, allow_fixture=True
        ).reason
        == "profile_expired"
    )
    mismatch = replace(candidate, prefill_fingerprint="different")
    assert (
        estimate_cost(
            mismatch, profile, retrieval, now_utc=NOW, allow_fixture=True
        ).reason
        == "profile_incompatible"
    )
    assert estimate_cost(candidate, profile, retrieval, now_utc=NOW).reason == (
        "profile_incompatible"
    )
    snapshot = profile.snapshot
    assert snapshot is not None
    assert snapshot.enforce_eligible is False
    assert snapshot.valid_until_utc == EXPIRY


def test_phase2_profile_and_load_failures(
    inputs: tuple[Candidate, ProfileLoadResult, RetrievalCalibration],
    profile_file: tuple[Path, str],
    tmp_path: Path,
) -> None:
    candidate, profile, _ = inputs
    path, fingerprint = profile_file
    for bad_path, bad_fingerprint, now, reason in (
        (tmp_path / "absent.json", fingerprint, NOW, "profile_incompatible"),
        (path, "different", NOW, "profile_incompatible"),
        (path, fingerprint, EXPIRY, "profile_expired"),
    ):
        unavailable = load_profile(bad_path, fingerprint=bad_fingerprint, now_utc=now)
        assert (
            estimate_cost(
                candidate, unavailable, None, now_utc=now, allow_fixture=True
            ).reason
            == reason
        )
    result = estimate_cost(candidate, profile, None, now_utc=NOW, allow_fixture=True)
    assert result.reason == "missing_signal"
    assert result.incremental_retrieval_ms is None


def test_natural_miss_needs_no_profile() -> None:
    result = estimate_cost(
        None, ProfileLoadResult(None, "profile_incompatible"), None, now_utc=NOW
    )
    assert result.status is EstimateStatus.MISS
    assert decide(result).action is Action.MISS
