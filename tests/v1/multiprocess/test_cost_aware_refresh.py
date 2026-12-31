# SPDX-License-Identifier: Apache-2.0
"""Refreshing retrieval costs replaces the profile only when it validates."""

# Standard
from datetime import datetime, timedelta, timezone
from pathlib import Path
import hashlib
import json

# Third Party
from fastapi.testclient import TestClient
import pytest

# First Party
from lmcache.v1.distributed.cost_aware.integration import CostAwareRuntime
from lmcache.v1.multiprocess import cost_aware_refresh
from lmcache.v1.multiprocess.cost_aware_refresh import (
    ProfileRefresher,
    RefreshUnavailable,
)
from lmcache.v1.multiprocess.http_server import app

NOW = datetime.now(timezone.utc)


def _retrieval(scale: float) -> dict:
    samples = []
    for tier in ("l1", "l2"):
        for phase, size in (("train", 4), ("train", 40), ("holdout", 20)):
            samples.append(
                {
                    "phase": phase,
                    "status": "accepted",
                    "tier": tier,
                    "transfer_path": "lmcache_driven",
                    "adapter": "none" if tier == "l1" else "resp:0",
                    "layout": "layout",
                    "load_class": "single",
                    "hit_tokens": size * 16,
                    "l2_bytes": 0 if tier == "l1" else size,
                    "restore_bytes": size,
                    "staging_ms": 0.0 if tier == "l1" else size * scale,
                    "retrieval_ms": size + (0 if tier == "l1" else size * scale),
                }
            )
    return {
        "schema_version": 1,
        "data_kind": "measured",
        "runtime": {"model": "org/model", "vllm_version": "0.29.0"},
        "capture_complete": True,
        "finished_at_utc": NOW.isoformat(),
        "seeds": [{"salt": "seed", "tokens": 64}],
        "samples": samples,
    }


class Harness:
    """A refresher over a real profile, with the measurement step faked."""

    def __init__(
        self,
        root: Path,
        monkeypatch: pytest.MonkeyPatch,
        profile: Path,
    ) -> None:
        self.path = profile
        self.runtime = CostAwareRuntime.from_path(str(profile), 1.0)
        self.original = self.runtime
        self.seen_during_measurement: list[str | None] = []
        self.cleaned: list[dict] = []
        self.scale = 5.0
        self.fail: str | None = None
        self.refresher = ProfileRefresher(
            str(profile),
            1.0,
            "http://127.0.0.1:8080",
            lambda: self.runtime,
            self._set,
            lambda seeds, runtime: self.cleaned.extend(seeds),
        )
        real_step = self.refresher._step

        def step(script: str, *args: str) -> None:
            if script == "profile_retrieval.py":
                self.seen_during_measurement.append(self.runtime.prefill.reason)
                output = Path(args[args.index("--output") + 1])
                output.write_text(json.dumps(_retrieval(self.scale)), encoding="utf-8")
                if self.fail:
                    raise RuntimeError(self.fail)
                return
            real_step(script, *args)

        monkeypatch.setattr(self.refresher, "_step", step)

    def _set(self, runtime: CostAwareRuntime) -> None:
        self.runtime = runtime

    def run(self) -> dict:
        self.refresher.start("http://127.0.0.1:8000")
        self.refresher.join(60)
        return self.refresher.view()


@pytest.fixture
def harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Harness:
    """Build a real profile with the production script, then wrap it."""
    # First Party
    from lmcache.v1.distributed.cost_aware.profile import runtime_fingerprint

    runtime = {
        "model": "org/model",
        "vllm_version": "0.29.0",
        "external_kv_transfer": False,
        "apc_enabled": True,
        "block_size": 16,
        "tensor_parallel_size": 1,
        "pipeline_parallel_size": 1,
    }
    start = NOW - timedelta(minutes=5)
    (tmp_path / "evidence.sse").write_text("", encoding="utf-8")
    cells = {
        "raw": ("train", [(1, 0), (513, 512), (513, 0), (1025, 512)]),
        "holdout": ("holdout", [(176, 160), (700, 336)]),
    }
    shared = {
        "schema_version": 1,
        "data_kind": "measured",
        "run_id": "run",
        "runtime": runtime,
        "fingerprint": runtime_fingerprint(runtime),
        "started_at_utc": start.isoformat(),
        "finished_at_utc": (NOW - timedelta(minutes=4)).isoformat(),
        "grid": "computed_cached",
        "capture_complete": True,
        "train_cells": cells["raw"][1],
        "holdout_cells": cells["holdout"][1],
    }
    for name, (phase, points) in cells.items():
        samples = [
            {
                "request_id": f"{phase}-{p}-{a}",
                "observed_at_utc": start.isoformat(),
                "phase": phase,
                "status": "accepted",
                "target_prompt_tokens": p,
                "target_cached_prefix_tokens": a,
                "prompt_tokens": p,
                "cached_prefix_tokens": a,
                "computed_tokens": p - a,
                "prefill_ms": 5 + (p - a) / 10,
                "client_ttft_ms": 5 + (p - a) / 10,
                "evidence": "evidence.sse",
            }
            for p, a in points
        ]
        (tmp_path / f"{name}.json").write_text(
            json.dumps({**shared, "samples": samples}), encoding="utf-8"
        )
    (tmp_path / "retrieval.json").write_text(
        json.dumps(_retrieval(1.0)), encoding="utf-8"
    )
    builder = ProfileRefresher(None, 1.0, "", lambda: None, lambda _: None, print)
    builder._step(
        "build_cost_profile.py",
        *("--raw", str(tmp_path / "raw.json")),
        *("--holdout", str(tmp_path / "holdout.json")),
        *("--retrieval", str(tmp_path / "retrieval.json")),
        *("--valid-until-utc", (NOW + timedelta(days=1)).isoformat()),
        *("--output-dir", str(tmp_path / "profile")),
    )
    return Harness(tmp_path, monkeypatch, tmp_path / "profile/profile.json")


def _staging(view: dict, field: str = "retrieval") -> list[float]:
    return [point["l2StagingMs"] for point in view[field]]


def test_refresh_swaps_costs_and_keeps_expiry(harness: Harness) -> None:
    """New costs reach the live runtime and disk; the prefill expiry stays."""
    before = harness.refresher.view()
    after = harness.run()
    assert after["refresh"]["state"] == "succeeded", after["refresh"]
    assert _staging(before) == [4, 40]
    assert _staging(after) == [20, 200]
    assert _staging(after, "previousRetrieval") == [4, 40]
    assert after["validUntil"] == before["validUntil"]
    assert after["retrieval"][0]["tokens"] == 64
    snapshot = harness.runtime.prefill.snapshot
    assert snapshot is not None and snapshot.profile_id == after["profileId"]
    assert after["profileId"] != before["profileId"]
    # Hits must load while measuring, whatever the old profile would choose.
    assert harness.seen_during_measurement == ["missing_signal"]
    assert harness.cleaned == [{"salt": "seed", "tokens": 64}]


def test_failed_refresh_keeps_the_old_profile(harness: Harness) -> None:
    """A failed measurement restores the runtime, keeps the file and cleans up."""
    digest = hashlib.sha256(harness.path.read_bytes()).hexdigest()
    harness.fail = "vLLM refused"
    view = harness.run()
    assert view["refresh"]["state"] == "failed"
    assert view["refresh"]["error"] == "vLLM refused"
    assert harness.runtime is harness.original
    assert hashlib.sha256(harness.path.read_bytes()).hexdigest() == digest
    assert harness.cleaned


def test_refresh_requires_the_original_prefill_capture(harness: Harness) -> None:
    """An edited or missing prefill capture blocks the refresh with a reason."""
    raw = harness.path.parents[1] / "raw.json"
    raw.write_text(raw.read_text(encoding="utf-8") + " ", encoding="utf-8")
    assert harness.refresher.view()["blockedReason"] == "capture_changed"
    with pytest.raises(RefreshUnavailable, match="capture_changed"):
        harness.refresher.start("http://127.0.0.1:8000")
    raw.unlink()
    assert harness.refresher.view()["blockedReason"] == "capture_missing"


def test_view_reports_prefill_costs(harness: Harness) -> None:
    """The view lists measured prefill and what each loaded prefix saves."""
    view = harness.refresher.view()
    cells = [(c["promptTokens"], c["cachedTokens"], c["ms"]) for c in view["prefill"]]
    assert cells == [
        (1, 0, pytest.approx(5.1)),
        (513, 0, pytest.approx(56.3)),
        (513, 512, pytest.approx(5.1)),
        (1025, 512, pytest.approx(56.3)),
    ]
    # Prefill takes 5 + tokens/10 ms here, so 64 tokens save 6.4 ms. A 641-token
    # prompt with nothing cached lies outside the measured grid.
    assert [(p["tokens"], p["avoidedPrefillMs"]) for p in view["retrieval"]] == [
        (64, pytest.approx(6.4)),
        (640, None),
    ]


def test_view_without_profile() -> None:
    """A server started without a profile reports why it cannot refresh."""
    refresher = ProfileRefresher(None, 1.0, "", lambda: None, lambda _: None, print)
    view = refresher.view()
    assert (view["refreshable"], view["blockedReason"]) == (False, "no_profile")


def test_http_routes(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """The API reports state, starts one job and only drives a loopback vLLM."""
    client = TestClient(app)
    monkeypatch.setattr(app.state, "cost_aware_refresher", None, raising=False)
    assert client.get("/cost-aware/profile").status_code == 503
    app.state.cost_aware_refresher = harness.refresher
    url = "/cost-aware/profile/refresh"
    for bad in ("http://10.0.0.1:8000", "file:///etc/passwd", "http://127.0.0.1@evil"):
        assert client.post(url, json={"vllm_url": bad}).status_code == 422
    assert client.post(url, json={}).status_code == 202
    harness.refresher.join(60)
    assert client.get("/cost-aware/profile").json()["refresh"]["state"] == "succeeded"
    monkeypatch.setattr(harness.refresher, "_job", {"state": "running"})
    busy = client.post(url, json={})
    assert (busy.status_code, busy.json()["detail"]) == (409, "already_running")


def test_scripts_are_present() -> None:
    """The refresh runs the repository's measurement scripts."""
    for name in ("profile_retrieval.py", "build_cost_profile.py"):
        assert (cost_aware_refresh.SCRIPTS / name).is_file()
