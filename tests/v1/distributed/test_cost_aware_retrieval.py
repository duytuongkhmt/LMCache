# SPDX-License-Identifier: Apache-2.0
"""Profiles that carry retrieval calibration and near-full cached prefixes."""

# Standard
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import subprocess
import sys

# Third Party
import pytest

# First Party
from lmcache.v1.distributed.cost_aware.decision import Action
from lmcache.v1.distributed.cost_aware.estimator import Candidate, RetrievalKey
from lmcache.v1.distributed.cost_aware.integration import CostAwareRuntime
from lmcache.v1.distributed.cost_aware.profile import (
    load_profile,
    model_identity,
    runtime_fingerprint,
)

ROOT = Path(__file__).resolve().parents[3]
MIB = 1 << 20
LAYOUT = "fixture-layout"
START = datetime.now(timezone.utc) - timedelta(minutes=5)
FINISH = START + timedelta(minutes=1)
RUNTIME = {
    "model": "org/model",
    "vllm_version": "0.29.0",
    "external_kv_transfer": False,
    "apc_enabled": True,
    "block_size": 16,
}
# (computed, cached) grid; prefill costs 5 ms plus 0.1 ms per computed token.
TRAIN = [(16, 0), (16, 512), (16, 1024), (528, 0), (528, 512), (1040, 0)]
HOLDOUT = [(176, 160), (176, 672), (352, 336), (688, 160)]


def _prefill(computed: int) -> float:
    return 5 + computed / 10


def _capture(tmp_path: Path) -> tuple[Path, Path]:
    (tmp_path / "evidence.sse").write_text("", encoding="utf-8")
    shared = {
        "schema_version": 1,
        "data_kind": "measured",
        "run_id": "run",
        "runtime": RUNTIME,
        "fingerprint": runtime_fingerprint(RUNTIME),
        "started_at_utc": START.isoformat(),
        "finished_at_utc": FINISH.isoformat(),
        "grid": "computed_cached",
        "capture_complete": True,
        "train_cells": [(n + a, a) for n, a in TRAIN],
        "holdout_cells": [(n + a, a) for n, a in HOLDOUT],
    }
    paths = []
    for phase, cells in (("train", TRAIN), ("holdout", HOLDOUT)):
        samples = [
            {
                "request_id": f"{phase}-{n}-{a}",
                "observed_at_utc": START.isoformat(),
                "phase": phase,
                "status": "accepted",
                "target_prompt_tokens": n + a,
                "target_cached_prefix_tokens": a,
                "prompt_tokens": n + a,
                "cached_prefix_tokens": a,
                "computed_tokens": n,
                "prefill_ms": _prefill(n),
                "client_ttft_ms": _prefill(n),
                "evidence": "evidence.sse",
            }
            for n, a in cells
        ]
        path = tmp_path / f"{phase}.json"
        path.write_text(json.dumps({**shared, "samples": samples}), encoding="utf-8")
        paths.append(path)
    return paths[0], paths[1]


def _retrieval_sample(
    tier: str, phase: str, l2_mib: int, restore_mib: int, extra_ms: float = 0
) -> dict:
    return {
        "phase": phase,
        "status": "accepted",
        "tier": tier,
        "transfer_path": "lmcache_driven",
        "adapter": "none" if tier == "l1" else "resp:0",
        "layout": LAYOUT,
        "load_class": "isolated_same_cell_bursts",
        "l2_bytes": l2_mib * MIB,
        "restore_bytes": restore_mib * MIB,
        "staging_ms": float(l2_mib),
        "retrieval_ms": 2.0 + l2_mib + restore_mib / 2 + extra_ms,
    }


def _retrieval(tmp_path: Path, extra_ms: float = 0, model: str = "org/model") -> Path:
    samples = [
        *(_retrieval_sample("l1", "train", 0, m) for m in (4, 40)),
        *(_retrieval_sample("l2", "train", m, m) for m in (4, 40)),
        _retrieval_sample("l1", "holdout", 0, 20, extra_ms),
        _retrieval_sample("l2", "holdout", 20, 20, extra_ms),
        _retrieval_sample("mixed", "holdout", 10, 20, extra_ms),
    ]
    path = tmp_path / "retrieval.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "data_kind": "measured",
                "runtime": {"model": model, "vllm_version": "0.29.0"},
                "started_at_utc": START.isoformat(),
                "finished_at_utc": FINISH.isoformat(),
                "capture_complete": True,
                "samples": samples,
            }
        ),
        encoding="utf-8",
    )
    return path


def _build(tmp_path: Path, retrieval: Path | None) -> subprocess.CompletedProcess:
    raw, holdout = _capture(tmp_path)
    command = [
        sys.executable,
        str(ROOT / "scripts/cost-aware/build_cost_profile.py"),
        *("--raw", str(raw), "--holdout", str(holdout)),
        *("--valid-until-utc", "2099-01-01T00:00:00Z"),
        *("--output-dir", str(tmp_path / "out")),
    ]
    if retrieval is not None:
        command += ["--retrieval", str(retrieval)]
    return subprocess.run(
        command, cwd=ROOT, capture_output=True, text=True, timeout=30, check=False
    )


@pytest.fixture(scope="module")
def calibrated(tmp_path_factory: pytest.TempPathFactory) -> str:
    """Build one profile with retrieval costs for the read-only cases."""
    root = tmp_path_factory.mktemp("calibrated")
    built = _build(root, _retrieval(root))
    assert built.returncode == 0, built.stderr
    return str(root / "out/profile.json")


@pytest.fixture(scope="module")
def prefill_only(tmp_path_factory: pytest.TempPathFactory) -> str:
    """Build one profile without retrieval costs for the read-only cases."""
    root = tmp_path_factory.mktemp("prefill")
    built = _build(root, None)
    assert built.returncode == 0, built.stderr
    return str(root / "out/profile.json")


def _candidate(
    fingerprint: str, tier: str = "l1", l2: int = 0, restore: int = 20, prompt: int = 0
) -> Candidate:
    prompt = prompt or 1040
    key = RetrievalKey(
        tier=tier,
        transfer_path="lmcache_driven",
        l2_adapters=() if tier == "l1" else ("resp:0",),
        layout=LAYOUT,
        load_class="isolated_same_cell_bursts",
        l2_byte_bucket=l2 * MIB,
        restore_byte_bucket=restore * MIB,
    )
    return Candidate(prompt, 0, 1024, 1024, fingerprint, key)


@pytest.mark.parametrize(
    "tier,l2,expected_ms", [("l1", 0, 12), ("l2", 20, 32), ("mixed", 10, 22)]
)
def test_calibrated_profile_chooses_by_cost(
    calibrated: str, tier: str, l2: int, expected_ms: float
) -> None:
    """A built profile drives LOAD, and RECOMPUTE once the margin is larger."""
    runtime = CostAwareRuntime.from_path(calibrated, 1.0)
    snapshot = runtime.prefill.snapshot
    assert snapshot is not None and snapshot.enforce_eligible is True
    candidate = _candidate(snapshot.fingerprint, tier, l2)
    decision = runtime.evaluate(candidate)
    assert decision.action is Action.LOAD
    assert decision.estimate.avoided_prefill_ms == pytest.approx(102.4)
    assert decision.estimate.incremental_retrieval_ms == pytest.approx(expected_ms)
    assert (
        CostAwareRuntime.from_path(calibrated, 1000.0).evaluate(candidate).action
        is Action.RECOMPUTE
    )


@pytest.mark.parametrize("change", ["layout", "adapter", "too_small", "too_large"])
def test_uncalibrated_candidate_falls_back(calibrated: str, change: str) -> None:
    """Paths and sizes outside the measured range never get an estimate."""
    runtime = CostAwareRuntime.from_path(calibrated, 1.0)
    assert runtime.prefill.snapshot is not None
    fingerprint = runtime.prefill.snapshot.fingerprint
    candidate = _candidate(fingerprint, "l2", 20)
    key = candidate.retrieval_key
    if change in ("too_small", "too_large"):
        size = 1 if change == "too_small" else 41
        candidate = _candidate(fingerprint, "l1", 0, size)
    else:
        fields = {**vars(key)}
        fields.update(
            {"layout": "other"} if change == "layout" else {"l2_adapters": ("fs:0",)}
        )
        candidate = Candidate(1040, 0, 1024, 1024, fingerprint, RetrievalKey(**fields))
    decision = runtime.evaluate(candidate)
    assert (decision.action, decision.reason) == (Action.FALLBACK, "missing_signal")


def test_near_full_prefix_is_covered(prefill_only: str) -> None:
    """A long cached prefix with a short uncached tail stays inside the grid."""
    result = load_profile(prefill_only, fingerprint=runtime_fingerprint(RUNTIME))
    assert result.snapshot is not None
    assert result.snapshot.enforce_eligible is False
    for computed, cached in ((16, 800), (40, 960), (300, 700)):
        lookup = result.snapshot.prefill(computed + cached, cached)
        assert lookup.elapsed_ms == pytest.approx(_prefill(computed))
    assert result.snapshot.prefill(1100, 0).reason == "missing_signal"
    assert result.snapshot.prefill(810, 800).reason == "missing_signal"


def test_retrieval_holdout_must_validate(tmp_path: Path) -> None:
    """A capture whose holdout contradicts the curve yields no profile."""
    built = _build(tmp_path, _retrieval(tmp_path, extra_ms=500))
    assert built.returncode == 2, built.stderr
    assert not (tmp_path / "out/profile.json").exists()


def test_retrieval_of_another_model_is_rejected(tmp_path: Path) -> None:
    """Prefill and retrieval costs must describe the same model."""
    assert _build(tmp_path, _retrieval(tmp_path, model="org/other")).returncode == 1


def test_tampered_retrieval_is_incompatible(calibrated: str, tmp_path: Path) -> None:
    """The loader recomputes the holdout check instead of trusting the file."""
    data = json.loads(Path(calibrated).read_text(encoding="utf-8"))
    for row in data["retrieval"]:
        row["elapsed_ms"] *= 100
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    result = load_profile(path, fingerprint=runtime_fingerprint(RUNTIME))
    assert result.reason == "profile_incompatible"


@pytest.mark.parametrize(
    "served,supported",
    [
        ("org/model", True),
        ("/home/u/.cache/huggingface/hub/models--org--model/snapshots/abc", True),
        ("org/other", False),
    ],
)
def test_runtime_is_bound_to_the_profiled_model(
    prefill_only: str, served: str, supported: bool
) -> None:
    """Costs measured on one model never drive decisions for another."""
    runtime = CostAwareRuntime.from_path(prefill_only, 1.0)
    assert runtime.supports_model(served) is supported


def test_model_identity_keeps_plain_paths() -> None:
    """Only Hugging Face snapshot paths are folded to their repository ID."""
    assert model_identity("/models/custom") == "/models/custom"
