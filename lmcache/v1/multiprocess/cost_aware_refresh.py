# SPDX-License-Identifier: Apache-2.0
"""Re-measure retrieval costs on the running server and swap the profile in.

Retrieval costs follow the network and storage, so they drift between runs.
Prefill costs depend on the GPU and model only, so a refresh reuses the prefill
capture named in the current profile. The profile keeps the expiry of that
capture; measuring prefill again needs ``scripts/cost-aware/calibrate.sh``.
"""

# Standard
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading

# First Party
from lmcache.v1.common.logging import init_logger
from lmcache.v1.distributed.cost_aware.integration import CostAwareRuntime
from lmcache.v1.distributed.cost_aware.profile import (
    ENGINE_SCOPE,
    STAGING_SCOPE,
    ProfileLoadResult,
    load_profile,
    parse_utc,
)

logger = init_logger(__name__)

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts" / "cost-aware"
STEP_TIMEOUT_SECONDS = 900
PREVIOUS_NAME = "profile.previous.json"


class RefreshUnavailable(Exception):
    """A refresh cannot start; the message is a stable reason code."""


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _inputs(profile: dict) -> dict[str, Path]:
    """Return the capture files of a profile, or raise RefreshUnavailable."""
    paths = {}
    for name in ("raw", "holdout", "retrieval"):
        source = profile["manifest"]["inputs"].get(name)
        if source is None or not Path(source["path"]).is_file():
            raise RefreshUnavailable("capture_missing")
        paths[name] = Path(source["path"])
        if name != "retrieval":
            digest = hashlib.sha256(paths[name].read_bytes()).hexdigest()
            if digest != source["sha256"]:
                raise RefreshUnavailable("capture_changed")
    return paths


def _curve(profile: dict) -> list[dict[str, object]]:
    """Summarize measured retrieval costs by prefix length."""
    source = profile["manifest"]["inputs"].get("retrieval")
    tokens: dict[int, int] = {}
    if source is not None and Path(source["path"]).is_file():
        for sample in _load(Path(source["path"]))["samples"]:
            tokens[sample["restore_bytes"]] = sample["hit_tokens"]
    points: dict[int, dict[str, object]] = {}
    names = {
        ("l1", ENGINE_SCOPE): "l1Ms",
        ("l2", ENGINE_SCOPE): "l2EngineMs",
        ("l2", STAGING_SCOPE): "l2StagingMs",
    }
    for row in profile["retrieval"]:
        name = names.get((row["tier"], row["scope"]))
        if name is not None:
            size = row["byte_bucket"]
            point = points.setdefault(size, {"bytes": size, "tokens": tokens.get(size)})
            point[name] = row["elapsed_ms"]
    return [points[size] for size in sorted(points)]


def _add_avoided_prefill(
    path: Path, profile: dict, points: list[dict[str, object]]
) -> None:
    """Add the prefill time that loading each prefix saves, as decisions see it.

    The prompt is one token longer than the prefix, because vLLM always computes
    the last token. Lengths outside the measured grid get None.
    """
    manifest = profile["manifest"]
    # An expired profile is still worth showing, so read it as of its capture.
    snapshot = load_profile(
        path,
        fingerprint=manifest["fingerprint"],
        now_utc=parse_utc(manifest["finished_at_utc"]),
    ).snapshot
    for point in points:
        tokens = point["tokens"]
        point["avoidedPrefillMs"] = None
        if snapshot is None or not isinstance(tokens, int):
            continue
        recompute = snapshot.prefill(tokens + 1, 0).elapsed_ms
        remainder = snapshot.prefill(tokens + 1, tokens).elapsed_ms
        if recompute is not None and remainder is not None:
            point["avoidedPrefillMs"] = recompute - remainder


def _prefill_cells(profile: dict) -> list[dict[str, object]]:
    """List the measured prefill times, uncached prompts first."""
    rows = sorted(
        profile["prefill"],
        key=lambda row: (row["cached_prefix_tokens"], row["prompt_tokens"]),
    )
    return [
        {
            "promptTokens": row["prompt_tokens"],
            "cachedTokens": row["cached_prefix_tokens"],
            "ms": row["elapsed_ms"],
        }
        for row in rows
    ]


def _measured_at(profile: dict) -> str | None:
    source = profile["manifest"]["inputs"].get("retrieval")
    if source is None or not Path(source["path"]).is_file():
        return None
    return _load(Path(source["path"]))["finished_at_utc"]


def _tiers(profile: dict) -> set[str]:
    return {row["tier"] for row in profile["retrieval"]}


class ProfileRefresher:
    """Own the single refresh job of one MP server.

    Args:
        path: The profile the server was started with, or None.
        safety_margin_ms: Margin carried over to every runtime built here.
        mp_url: Loopback URL of this server's HTTP API.
        get_runtime: Read the runtime in use by the prefetch controller.
        set_runtime: Replace that runtime; takes effect at the next decision.
        cleanup: Remove the measurement's cache objects, given the capture's
            seeds and the profiled runtime configuration.
    """

    def __init__(
        self,
        path: str | None,
        safety_margin_ms: float,
        mp_url: str,
        get_runtime: Callable[[], CostAwareRuntime | None],
        set_runtime: Callable[[CostAwareRuntime], None],
        cleanup: Callable[[list[dict], dict], None],
    ) -> None:
        self._path = Path(path) if path else None
        self._margin = safety_margin_ms
        self._mp_url = mp_url
        self._get_runtime = get_runtime
        self._set_runtime = set_runtime
        self._cleanup = cleanup
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._job: dict[str, object] = {"state": "idle"}

    def _check(self) -> tuple[dict, dict[str, Path]]:
        """Return the current profile and captures if a refresh can start."""
        if self._path is None or not self._path.is_file():
            raise RefreshUnavailable("no_profile")
        if not (SCRIPTS / "profile_retrieval.py").is_file():
            raise RefreshUnavailable("scripts_missing")
        try:
            profile = _load(self._path)
            if parse_utc(profile["manifest"]["valid_until_utc"]) <= datetime.now(
                timezone.utc
            ):
                raise RefreshUnavailable("profile_expired")
            return profile, _inputs(profile)
        except (OSError, KeyError, TypeError, ValueError) as error:
            raise RefreshUnavailable("profile_invalid") from error

    def view(self) -> dict[str, object]:
        """Describe the profile in use, its costs and the last refresh."""
        with self._lock:
            job = dict(self._job)
        blocked = None
        try:
            self._check()
        except RefreshUnavailable as error:
            blocked = str(error)
        result: dict[str, object] = {
            "path": str(self._path) if self._path else None,
            "safetyMarginMs": self._margin,
            "refreshable": blocked is None,
            "blockedReason": blocked,
            "refresh": job,
            "status": "missing_signal",
            "prefill": [],
            "retrieval": [],
            "previousRetrieval": [],
        }
        runtime = self._get_runtime()
        if job["state"] != "running" and runtime is not None:
            snapshot = runtime.prefill.snapshot
            status = runtime.prefill.reason or "loaded"
            if snapshot and snapshot.valid_until_utc <= datetime.now(timezone.utc):
                status = "profile_expired"
            result["status"] = status
        if self._path is None or not self._path.is_file():
            return result
        try:
            profile = _load(self._path)
            manifest = profile["manifest"]
            curve = _curve(profile)
            _add_avoided_prefill(self._path, profile, curve)
            result |= {
                "profileId": manifest["profile_id"],
                "model": manifest["runtime"]["model"],
                "gpu": manifest["runtime"].get("gpu"),
                "validUntil": manifest["valid_until_utc"],
                "prefillMeasuredAt": manifest["finished_at_utc"],
                "retrievalMeasuredAt": _measured_at(profile),
                "maxPromptTokens": max(r["prompt_tokens"] for r in profile["prefill"]),
                "prefill": _prefill_cells(profile),
                "retrieval": curve,
            }
            previous = self._path.with_name(PREVIOUS_NAME)
            if previous.is_file():
                result["previousRetrieval"] = _curve(_load(previous))
        except (OSError, KeyError, TypeError, ValueError):
            logger.exception("Cannot describe the Cost-Aware profile")
        return result

    def start(self, vllm_url: str) -> None:
        """Start a refresh. Raises RefreshUnavailable with a reason code."""
        with self._lock:
            if self._job["state"] == "running":
                raise RefreshUnavailable("already_running")
            profile, inputs = self._check()
            self._job = {
                "state": "running",
                "phase": "measuring",
                "startedAt": _utc(),
            }
            self._thread = threading.Thread(
                target=self._run,
                args=(vllm_url, profile, inputs),
                name="cost-aware-refresh",
                daemon=True,
            )
            self._thread.start()

    def join(self, timeout: float | None = None) -> None:
        """Wait for the current refresh, if any."""
        if self._thread is not None:
            self._thread.join(timeout)

    def _step(self, script: str, *args: str) -> None:
        done = subprocess.run(
            [sys.executable, str(SCRIPTS / script), *args],
            capture_output=True,
            text=True,
            timeout=STEP_TIMEOUT_SECONDS,
            check=False,
        )
        if done.returncode:
            lines = (done.stderr or done.stdout).strip().splitlines()
            raise RuntimeError(lines[-1] if lines else f"{script} failed")

    def _run(self, vllm_url: str, profile: dict, inputs: dict[str, Path]) -> None:
        assert self._path is not None
        previous = self._get_runtime()
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        work = self._path.parent / f"refresh-{stamp}"
        capture = work / "retrieval.json"
        error: str | None = None
        try:
            work.mkdir()
            # Without costs every hit falls back to loading. The old profile
            # could choose RECOMPUTE, and then nothing would be measured.
            self._set_runtime(
                CostAwareRuntime(
                    ProfileLoadResult(None, "missing_signal"), self._margin
                )
            )
            hits = sorted(
                {
                    sample["hit_tokens"]
                    for sample in _load(inputs["retrieval"])["samples"]
                    if sample["phase"] == "train"
                }
            )
            self._step(
                "profile_retrieval.py",
                *("--vllm-url", vllm_url, "--mp-url", self._mp_url),
                *("--hit-tokens", ",".join(map(str, hits))),
                *("--output", str(capture)),
            )
            self._phase("building")
            self._step(
                "build_cost_profile.py",
                *("--raw", str(inputs["raw"]), "--holdout", str(inputs["holdout"])),
                *("--retrieval", str(capture), "--output-dir", str(work)),
                *("--valid-until-utc", profile["manifest"]["valid_until_utc"]),
            )
            built = work / "profile.json"
            runtime = CostAwareRuntime.from_path(str(built), self._margin)
            snapshot = runtime.prefill.snapshot
            if snapshot is None or not snapshot.enforce_eligible:
                raise RuntimeError("the new profile did not validate")
            missing = _tiers(profile) - _tiers(_load(built))
            if missing:
                raise RuntimeError(f"measurements too noisy for {sorted(missing)}")
            shutil.copyfile(self._path, self._path.with_name(PREVIOUS_NAME))
            staged = self._path.with_suffix(".tmp")
            shutil.copyfile(built, staged)
            os.replace(staged, self._path)
            self._set_runtime(runtime)
        except Exception as failure:
            logger.exception("Cost-Aware profile refresh failed")
            error = str(failure) or type(failure).__name__
            if previous is not None:
                self._set_runtime(previous)
        self._phase("cleaning")
        warning = None
        try:
            if capture.is_file():
                measured = _load(capture)
                self._cleanup(measured.get("seeds", []), profile["manifest"]["runtime"])
        except Exception:
            logger.exception("Cannot remove the measurement's cache objects")
            warning = "cleanup_failed"
        with self._lock:
            self._job = {
                "state": "failed" if error else "succeeded",
                "startedAt": self._job["startedAt"],
                "finishedAt": _utc(),
                "error": error,
                "warning": warning,
            }

    def _phase(self, phase: str) -> None:
        with self._lock:
            self._job = {**self._job, "phase": phase}


def measurement_cleanup(
    engine: Any, service: Any
) -> Callable[[list[dict], dict], None]:
    """Return a callback that drops measurement objects from L1 and every L2."""

    def cleanup(seeds: list[dict], runtime: dict) -> None:
        engine.clear()
        world_size = runtime["tensor_parallel_size"] * runtime["pipeline_parallel_size"]
        for seed in seeds:
            keys = service.resolve_keys(
                runtime["model"], world_size, [42] * seed["tokens"], seed["salt"]
            )
            for _, adapter in engine.storage_manager.l2_adapters():
                adapter.delete(keys)

    return cleanup


__all__ = [
    "ProfileRefresher",
    "RefreshUnavailable",
    "measurement_cleanup",
]
