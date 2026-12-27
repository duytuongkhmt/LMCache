# SPDX-License-Identifier: Apache-2.0
"""Cost-aware serving inputs and evaluator lifecycle."""

# Standard
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import json

# First Party
from lmcache.v1.common.logging import init_logger
from lmcache.v1.distributed.cost_aware.decision import Decision, decide
from lmcache.v1.distributed.cost_aware.estimator import (
    Candidate,
    CostEstimate,
    EstimateStatus,
    RetrievalCalibration,
    RetrievalKey,
    estimate_cost,
)
from lmcache.v1.distributed.cost_aware.profile import (
    NO_ADAPTER,
    ProfileLoadResult,
    ProfileSnapshot,
    RetrievalPath,
    load_profile,
    model_identity,
)

logger = init_logger(__name__)


@dataclass(frozen=True)
class CostAwareLookupContext:
    """Scheduler lookup facts carried via the internal prefetch spec."""

    external_request_id: str
    model_name: str
    lookup_started_ns: int
    prompt_tokens: int
    apc_tokens: int | None
    start_token: int
    end_token: int
    chunk_size: int
    first_prefill_verified: bool


def calibration_from_profile(
    snapshot: ProfileSnapshot,
) -> Callable[[RetrievalKey], RetrievalCalibration | None]:
    """Return a lookup of the snapshot's measured retrieval costs by candidate."""

    def calibration_for(key: RetrievalKey) -> RetrievalCalibration | None:
        path = RetrievalPath(
            tier=key.tier,
            transfer_path=key.transfer_path,
            adapter=",".join(key.l2_adapters) or NO_ADAPTER,
            layout=key.layout,
            load_class=key.load_class,
        )
        costs = snapshot.retrieval.lookup(
            path, key.l2_byte_bucket, key.restore_byte_bucket
        )
        if costs is None:
            return None
        l2_ready_ms, gpu_ready_ms = costs
        return RetrievalCalibration(
            key=key,
            prefill_profile_id=snapshot.profile_id,
            data_kind=snapshot.data_kind,
            valid_until_utc=snapshot.valid_until_utc,
            l2_ready_ms=l2_ready_ms,
            gpu_ready_ms=gpu_ready_ms,
            # The engine stage is measured from the end of staging.
            overlap_ms=0.0,
        )

    return calibration_for


@dataclass(frozen=True)
class CostAwareRuntime:
    """A process-local profile and its calibrated retrieval source.

    `model` restricts decisions to the profiled model; None accepts any model.
    """

    prefill: ProfileLoadResult
    safety_margin_ms: float = 1.0
    calibration_for: Callable[[RetrievalKey], RetrievalCalibration | None] | None = None
    allow_fixture: bool = False
    model: str | None = None

    @classmethod
    def from_path(cls, path: str | None, safety_margin_ms: float) -> "CostAwareRuntime":
        """Read the prefill artifact at startup and retain the validation result.

        The fingerprint validates the artifact internally. Decisions apply only
        to the profiled model, and need retrieval calibration in the profile.
        """
        result = ProfileLoadResult(None, "missing_signal")
        if path is not None:
            try:
                manifest = json.loads(Path(path).read_text(encoding="utf-8"))[
                    "manifest"
                ]
                result = load_profile(path, fingerprint=manifest["fingerprint"])
            except (OSError, KeyError, TypeError, ValueError):
                logger.exception("Cannot read Cost-Aware prefill manifest")
                result = ProfileLoadResult(None, "profile_incompatible")
        snapshot = result.snapshot
        logger.info(
            "Cost-Aware startup profile=%s status=%s model=%s retrieval=%s",
            snapshot.profile_id if snapshot else None,
            result.reason or "loaded",
            snapshot.model if snapshot else None,
            "calibrated"
            if snapshot and snapshot.enforce_eligible
            else "unavailable, every hit falls back to the default plan",
        )
        if snapshot is None:
            return cls(result, safety_margin_ms)
        return cls(
            result,
            safety_margin_ms,
            calibration_for=calibration_from_profile(snapshot),
            model=snapshot.model,
        )

    def supports_model(self, model_name: str) -> bool:
        """Return whether the loaded costs were measured on `model_name`."""
        return self.model is None or model_identity(model_name) == self.model

    def evaluate(self, candidate: Candidate | None) -> Decision:
        """Decide from compatible calibration specific to the full candidate."""
        calibration = None
        try:
            if candidate is not None and self.calibration_for is not None:
                calibration = self.calibration_for(candidate.retrieval_key)
            estimate = estimate_cost(
                candidate,
                self.prefill,
                calibration,
                now_utc=datetime.now(timezone.utc),
                allow_fixture=self.allow_fixture,
            )
        except Exception:
            # This boundary protects the untouched baseline from evaluator errors.
            logger.exception("Cost-Aware evaluator failed before lock diff")
            return self.fallback("estimator_error")
        return decide(estimate, safety_margin_ms=self.safety_margin_ms)

    def fallback(self, reason: str) -> Decision:
        """Return the same fallback disposition for unsupported lookup inputs."""
        return decide(
            CostEstimate(EstimateStatus.FALLBACK, reason),
            safety_margin_ms=self.safety_margin_ms,
        )
