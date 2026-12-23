# SPDX-License-Identifier: Apache-2.0
# Standard
from pathlib import Path
import hashlib
import json
import os
import subprocess
import sys

# Third Party
import pytest


@pytest.fixture
def profile_inputs(tmp_path: Path) -> tuple[Path, Path, str]:
    """Write a labeled test fixture with one independently checked rectangle."""
    runtime = {
        "model": "fixture-model",
        "model_revision": "fixture-revision",
        "vllm_version": "0.29.0",
        "runner": "v1",
        "external_kv_transfer": False,
        "apc_enabled": True,
        "block_size": 16,
        "chunk_size": 64,
        "concurrency": 1,
    }
    fingerprint = hashlib.sha256(
        json.dumps(runtime, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    shared = {
        "schema_version": 1,
        "data_kind": "fixture",
        "run_id": "test-run",
        "runtime": runtime,
        "fingerprint": fingerprint,
        "started_at_utc": "2026-01-01T00:00:00Z",
        "finished_at_utc": "2026-01-01T00:01:00Z",
        "train_cells": [[64, 0], [64, 32], [128, 0], [128, 32]],
        "holdout_cells": [[96, 16]],
    }

    def sample(index: int, p: int, a: int, elapsed: float, phase: str) -> dict:
        return {
            "request_id": f"fixture-{index}",
            "observed_at_utc": "2026-01-01T00:00:30Z",
            "phase": phase,
            "status": "accepted",
            "target_prompt_tokens": p,
            "target_cached_prefix_tokens": a,
            "prompt_tokens": p,
            "cached_prefix_tokens": a,
            "computed_tokens": p - a,
            "prefill_ms": elapsed,
            "client_ttft_ms": elapsed + 10,
            "evidence": "test-fixture",
        }

    raw = tmp_path / "raw.json"
    raw.write_text(
        json.dumps(
            {
                **shared,
                "samples": [
                    sample(1, 64, 0, 6, "train"),
                    sample(2, 64, 32, 4, "train"),
                    sample(3, 128, 0, 12, "train"),
                    sample(4, 128, 32, 10, "train"),
                ],
            }
        ),
        encoding="utf-8",
    )
    holdout = tmp_path / "holdout.json"
    holdout.write_text(
        json.dumps({**shared, "samples": [sample(5, 96, 16, 8, "holdout")]}),
        encoding="utf-8",
    )
    return raw, holdout, fingerprint


def build_profile(
    raw: Path, holdout: Path, output: Path
) -> subprocess.CompletedProcess:
    """Invoke the offline CLI through its public entrypoint."""
    root = Path(__file__).resolve().parents[3]
    return subprocess.run(
        [
            sys.executable,
            str(root / "scripts/cost-aware/build_cost_profile.py"),
            "--raw",
            str(raw),
            "--holdout",
            str(holdout),
            "--valid-until-utc",
            "2099-01-01T00:00:00Z",
            "--output-dir",
            str(output),
        ],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_build_profile_cli(
    profile_inputs: tuple[Path, Path, str], tmp_path: Path
) -> None:
    raw, holdout, fingerprint = profile_inputs
    result = build_profile(raw, holdout, tmp_path / "output")
    assert result.returncode == 0, result.stderr
    profile = json.loads((tmp_path / "output/profile.json").read_text(encoding="utf-8"))
    assert profile["manifest"]["schema_version"] == 1
    assert profile["manifest"]["fingerprint"] == fingerprint
    assert profile["manifest"]["data_kind"] == "fixture"
    assert (
        profile["manifest"]["inputs"]["raw"]["sha256"]
        == hashlib.sha256(raw.read_bytes()).hexdigest()
    )
    assert profile["prefill"][0]["elapsed_ms"] == 6
    assert profile["prefill"][0]["count"] == 1
    assert profile["retrieval"] == []
    assert profile["enforce_eligible"] is False


@pytest.mark.parametrize("drop_holdout", [False, True])
def test_missing_coverage_cli(
    profile_inputs: tuple[Path, Path, str], tmp_path: Path, drop_holdout: bool
) -> None:
    raw, holdout, _ = profile_inputs
    source = holdout if drop_holdout else raw
    data = json.loads(source.read_text(encoding="utf-8"))
    data["samples"].pop()
    source.write_text(json.dumps(data), encoding="utf-8")
    output = tmp_path / "output"
    result = build_profile(raw, holdout, output)
    assert result.returncode == 2, result.stderr
    assert not (output / "profile.json").exists()
    validation = json.loads((output / "validation.json").read_text(encoding="utf-8"))
    assert validation["status"] == "insufficient_coverage"


@pytest.mark.integration
def test_prefill_profile_on_vllm(tmp_path: Path) -> None:
    """Run the collector and builder against an explicitly provisioned GPU model."""
    model = os.getenv("LMCACHE_TEST_PREFILL_MODEL")
    revision = os.getenv("LMCACHE_TEST_PREFILL_REVISION")
    if not model or not revision:
        pytest.skip("set LMCACHE_TEST_PREFILL_MODEL and LMCACHE_TEST_PREFILL_REVISION")
        return
    root = Path(__file__).resolve().parents[3]
    output = tmp_path / "capture"
    result = subprocess.run(
        [
            sys.executable,
            str(root / "scripts/cost-aware/profile_prefill.py"),
            "--model",
            model,
            "--revision",
            revision,
            "--prompt-lengths",
            "256,512",
            "--apc-ratios",
            "0,0.25,0.5",
            "--warmup",
            "3",
            "--iterations",
            "8",
            "--concurrency",
            "2",
            "--output-dir",
            str(output),
        ],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    raw = output / "raw.json"
    holdout = output / "holdout.json"
    data = json.loads(raw.read_text(encoding="utf-8"))
    assert data["data_kind"] == "measured"
    assert data["runtime"]["external_kv_transfer"] is False
    assert data["runtime"]["concurrency"] == 2
    assert (output / "raw.csv").is_file()
    accepted = [s for s in data["samples"] if s["status"] == "accepted"]
    assert {(s["prompt_tokens"], s["cached_prefix_tokens"]) for s in accepted} >= {
        (256, 0),
        (256, 64),
        (512, 0),
        (512, 128),
    }
    assert all(
        s["computed_tokens"] + s["cached_prefix_tokens"] == s["prompt_tokens"]
        for s in accepted
    )
    assert all(s["client_ttft_ms"] > 0 and s["prefill_ms"] > 0 for s in accepted)
    built = build_profile(raw, holdout, tmp_path / "profile")
    assert built.returncode == 0, built.stderr
