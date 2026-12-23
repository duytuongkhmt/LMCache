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
from lmcache.v1.distributed.cost_aware.profile import ProfileLoadResult, load_profile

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


@dataclass(frozen=True)
class CostAwareRuntime:
    """A process-local profile and its calibrated retrieval source."""

    prefill: ProfileLoadResult
    safety_margin_ms: float = 1.0
    calibration_for: Callable[[RetrievalKey], RetrievalCalibration | None] | None = None
    allow_fixture: bool = False

    @classmethod
    def from_path(cls, path: str | None, safety_margin_ms: float) -> "CostAwareRuntime":
        """Read the prefill artifact at startup and retain the validation result.

        The fingerprint validates the artifact internally. Serving calibration
        and a verified deployment match are still required before enforcement.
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
        logger.info(
            "Cost-Aware startup profile=%s status=%s. "
            "Retrieval calibration unavailable",
            result.snapshot.profile_id if result.snapshot else None,
            result.reason or "prefill_loaded",
        )
        return cls(result, safety_margin_ms)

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
