# SPDX-License-Identifier: Apache-2.0
# Standard
from dataclasses import FrozenInstanceError
from datetime import datetime, timezone
from pathlib import Path
import json

# Third Party
import pytest

# First Party
from lmcache.v1.distributed.cost_aware.profile import load_profile

# Local
from .test_cost_aware_profile_cli import profile_inputs as profile_inputs


@pytest.fixture
def profile_file(
    profile_inputs: tuple[Path, Path, str], tmp_path: Path
) -> tuple[Path, str]:
    raw, _, fingerprint = profile_inputs
    data = json.loads(raw.read_text(encoding="utf-8"))
    sample_stats = {"count": 1, "stdev_ms": 0}
    path = tmp_path / "profile.json"
    path.write_text(
        json.dumps(
            {
                "manifest": {
                    "schema_version": 1,
                    "profile_id": "fixture-profile",
                    "fingerprint": fingerprint,
                    "data_kind": "fixture",
                    "run_id": "test-run",
                    "runtime": data["runtime"],
                    "started_at_utc": data["started_at_utc"],
                    "finished_at_utc": data["finished_at_utc"],
                    "valid_until_utc": "2099-01-01T00:00:00Z",
                    "aggregation": "median",
                    "inputs": {
                        "raw": {"path": "raw.json", "sha256": "1" * 64},
                        "holdout": {"path": "holdout.json", "sha256": "2" * 64},
                    },
                },
                "prefill": [
                    {
                        **sample_stats,
                        "prompt_tokens": row["prompt_tokens"],
                        "cached_prefix_tokens": row["cached_prefix_tokens"],
                        "elapsed_ms": row["prefill_ms"],
                        "p50_ms": row["prefill_ms"],
                        "p95_ms": row["prefill_ms"],
                        "p99_ms": row["prefill_ms"],
                        "source": "vllm_sse_verified_by_histogram",
                        "scope": "first_scheduled_to_first_output_token",
                    }
                    for row in data["samples"]
                ],
                "interpolation": [
                    {
                        "prompt_tokens": [64, 128],
                        "cached_prefix_tokens": [0, 32],
                        "holdout": [96, 16],
                        "holdout_count": 1,
                        "holdout_elapsed_ms": 8,
                        "max_relative_error": 0.5,
                        "relative_error": 0,
                    }
                ],
                "retrieval": [],
                "enforce_eligible": False,
            }
        ),
        encoding="utf-8",
    )
    return path, fingerprint


def test_snapshot_lookup_and_immutability(profile_file: tuple[Path, str]) -> None:
    path, fingerprint = profile_file
    result = load_profile(path, fingerprint=fingerprint)
    assert result.reason is None
    snapshot = result.snapshot
    assert snapshot is not None
    assert snapshot.enforce_eligible is False
    assert snapshot.prefill(64, 0).elapsed_ms == 6
    assert snapshot.prefill(96, 16).elapsed_ms == 8
    assert snapshot.prefill(160, 16).reason == "missing_signal"
    assert snapshot.prefill(96, 48).reason == "missing_signal"
    with pytest.raises((FrozenInstanceError, AttributeError)):
        snapshot.enforce_eligible = True  # type: ignore[misc]
    path.unlink()
    assert snapshot.prefill(64, 0).elapsed_ms == 6


def test_incompatible_fingerprint_and_expiry(profile_file: tuple[Path, str]) -> None:
    path, fingerprint = profile_file
    assert load_profile(path, fingerprint="different").reason == "profile_incompatible"
    expired = load_profile(
        path, fingerprint=fingerprint, now_utc=datetime(2099, 1, 1, tzinfo=timezone.utc)
    )
    assert expired.snapshot is None
    assert expired.reason == "profile_expired"


@pytest.mark.parametrize("change", ["schema", "negative", "nonfinite", "missing"])
def test_invalid_profile(profile_file: tuple[Path, str], change: str) -> None:
    path, fingerprint = profile_file
    data = json.loads(path.read_text(encoding="utf-8"))
    if change == "schema":
        data["manifest"]["schema_version"] = 2
    elif change == "missing":
        data["prefill"].pop()
    else:
        data["prefill"][0]["elapsed_ms"] = -1 if change == "negative" else float("nan")
    path.write_text(json.dumps(data), encoding="utf-8")
    result = load_profile(path, fingerprint=fingerprint)
    assert result.snapshot is None
    assert result.reason == "profile_incompatible"
