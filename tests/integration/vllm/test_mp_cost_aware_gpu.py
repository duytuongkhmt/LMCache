# SPDX-License-Identifier: Apache-2.0
"""Opt-in vLLM canary exercising test-only Cost-Aware decisions and GPU APC."""

# Standard
from collections.abc import Callable
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError
from urllib.request import Request, urlopen
import json
import os
import subprocess
import sys
import time

# Third Party
from prometheus_client.parser import text_string_to_metric_families
import pytest

# First Party
from lmcache.cli.main import main
from lmcache.v1.common.custom_types import IPCCacheServerKey
from lmcache.v1.distributed.cost_aware.estimator import (
    RetrievalCalibration,
    RetrievalKey,
)
from lmcache.v1.distributed.cost_aware.integration import CostAwareRuntime
from lmcache.v1.distributed.cost_aware.profile import load_profile
from lmcache.v1.multiprocess import server as mp_server
from lmcache.v1.multiprocess.engine_context import MPCacheServerContext
from lmcache.v1.multiprocess.engine_module import ModuleBuildContext
from lmcache.v1.multiprocess.modules.lookup import LookupModule
from tests.v1.distributed.test_cost_aware_profile import profile_file as profile_file
from tests.v1.distributed.test_cost_aware_profile_cli import (
    profile_inputs as profile_inputs,
)


def serve_fixture_mp(path: str, fingerprint: str) -> None:
    """Start the unmodified MP CLI with a process-local test evaluator."""
    prefill = load_profile(path, fingerprint=fingerprint)
    assert prefill.snapshot is not None
    profile_id = prefill.snapshot.profile_id

    def calibrate(key: RetrievalKey) -> RetrievalCalibration:
        return RetrievalCalibration(
            key,
            profile_id,
            "fixture",
            datetime(2099, 1, 1, tzinfo=timezone.utc),
            0,
            9,
            0,
        )

    runtime = CostAwareRuntime(prefill, calibration_for=calibrate, allow_fixture=True)

    def build_context(**kwargs) -> MPCacheServerContext:
        return MPCacheServerContext(**{**kwargs, "cost_aware": runtime})

    def verify(key: IPCCacheServerKey) -> bool:
        return key.cache_salt == "recompute" and key.num_tokens == 64

    def lookup_module(build: ModuleBuildContext) -> LookupModule:
        return LookupModule(
            build.engine_context, cost_aware_enabled=True, verify_first_prefill=verify
        )

    with (
        patch.object(mp_server, "MPCacheServerContext", build_context),
        patch.object(LookupModule, "create", side_effect=lookup_module),
    ):
        main()


def _get(url: str) -> str:
    with urlopen(url, timeout=5) as response:
        return response.read().decode()


def _ready(process: subprocess.Popen, endpoint: str, log: Path) -> None:
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline and process.poll() is None:
        try:
            _get(endpoint)
            return
        except URLError:
            time.sleep(0.3)
    pytest.fail(f"server never became ready at {endpoint}: {log.read_text()[-5000:]}")


def _terminate(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=12)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def _metric(scrape: str, name: str, source: str | None = None) -> float:
    return sum(
        s.value
        for family in text_string_to_metric_families(scrape)
        for s in family.samples
        if s.name == name and (source is None or s.labels.get("source") == source)
    )


@pytest.mark.integration
@pytest.mark.cuda
def test_greedy_recompute_with_gpu_apc(
    tmp_path: Path,
    free_tcp_port_factory: Callable[[], int],
    profile_file: tuple[Path, str],
) -> None:
    model = os.getenv("LMCACHE_TEST_PREFILL_MODEL")
    if not model:
        pytest.skip("set LMCACHE_TEST_PREFILL_MODEL to the local vLLM model snapshot")
        return
    path, fingerprint = profile_file
    mp_port, http_port, vllm_port = [free_tcp_port_factory() for _ in range(3)]
    mp_url, vllm_url = f"http://127.0.0.1:{http_port}", f"http://127.0.0.1:{vllm_port}"
    env = {
        **os.environ,
        "VLLM_SERVER_DEV_MODE": "1",
        "VLLM_USE_V2_MODEL_RUNNER": "0",
        "VLLM_NO_USAGE_STATS": "1",
        "HF_HUB_OFFLINE": "1",
        "LMCACHE_LOG_LEVEL": "DEBUG",
    }
    connector = json.dumps(
        {
            "kv_connector": "LMCacheMPConnector",
            "kv_connector_module_path": "lmcache.integration.vllm.lmcache_mp_connector",
            "kv_role": "kv_both",
            "kv_connector_extra_config": {
                "lmcache.mp.host": "127.0.0.1",
                "lmcache.mp.port": mp_port,
                "lmcache.mp.eager_prefetch": False,
                "lmcache.mp.save_unfull_chunk": False,
                "lmcache.mp.save_decode_cache": False,
            },
        }
    )
    with ExitStack() as resources:
        mp_log = tmp_path / "mp.log"
        vllm_log = tmp_path / "vllm.log"
        command = (
            "import sys; "
            "from tests.integration.vllm.test_mp_cost_aware_gpu "
            "import serve_fixture_mp; "
            "path, fingerprint = sys.argv[1:3]; "
            "sys.argv = [sys.argv[0], 'server', *sys.argv[3:]]; "
            "serve_fixture_mp(path, fingerprint)"
        )
        mp = subprocess.Popen(
            [
                sys.executable,
                "-c",
                command,
                str(path),
                fingerprint,
                "--host",
                "127.0.0.1",
                "--port",
                str(mp_port),
                "--http-host",
                "127.0.0.1",
                "--http-port",
                str(http_port),
                "--chunk-size",
                "16",
                "--l1-size-gb",
                "0.25",
                "--transport",
                "grpc",
                "--eviction-policy",
                "LRU",
                "--cost-aware-kv-reuse",
            ],
            stdout=resources.enter_context(mp_log.open("wb")),
            stderr=subprocess.STDOUT,
            env=env,
        )
        resources.callback(_terminate, mp)
        _ready(mp, mp_url + "/healthcheck", mp_log)
        vllm = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "from vllm.entrypoints.cli.main import main; main()",
                "serve",
                model,
                "--served-model-name",
                "cost-aware-test",
                "--host",
                "127.0.0.1",
                "--port",
                str(vllm_port),
                "--dtype",
                "float16",
                "--block-size",
                "16",
                "--prefix-match-unit",
                "16",
                "--max-model-len",
                "512",
                "--max-num-seqs",
                "4",
                "--kv-cache-memory-bytes",
                "268435456",
                "--gpu-memory-utilization",
                "0.65",
                "--enforce-eager",
                "--enable-prefix-caching",
                "--enable-prompt-tokens-details",
                "--kv-transfer-config",
                connector,
            ],
            stdout=resources.enter_context(vllm_log.open("wb")),
            stderr=subprocess.STDOUT,
            env=env,
        )
        resources.callback(_terminate, vllm)
        _ready(vllm, vllm_url + "/version", vllm_log)

        def completion(prompt: list[int], salt: str, stage: str) -> list[int]:
            request = Request(
                vllm_url + "/v1/completions",
                json.dumps(
                    {
                        "model": "cost-aware-test",
                        "prompt": prompt,
                        "cache_salt": salt,
                        "temperature": 0,
                        "max_tokens": 1,
                        "stream": True,
                        "stream_options": {"include_usage": True},
                        "return_token_ids": True,
                    }
                ).encode(),
                {"Content-Type": "application/json"},
            )
            with urlopen(request, timeout=45) as response:
                body = response.read().decode()
            (tmp_path / f"{stage}.sse").write_text(body, encoding="utf-8")
            assert "data: [DONE]" in body
            return [
                token
                for line in body.splitlines()
                if line.startswith("data: {")
                for choice in json.loads(line[6:])["choices"]
                for token in choice.get("token_ids", [])
            ]

        def reset_apc() -> None:
            with urlopen(
                Request(vllm_url + "/reset_prefix_cache", method="POST"), timeout=5
            ):
                pass

        def wait_for_store(count: float) -> None:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if (
                    _metric(
                        _get(mp_url + "/metrics"),
                        "lmcache_mp_num_finished_stores_total",
                    )
                    > count
                ):
                    return
                time.sleep(0.1)
            pytest.fail("seed did not reach L1")

        prompt = [42] * 32 + [44] * 32
        cold = completion(prompt, "cold", "cold")
        for salt in ("control", "recompute"):
            count = _metric(
                _get(mp_url + "/metrics"), "lmcache_mp_num_finished_stores_total"
            )
            completion([42] * 32 + [43], salt, f"seed-{salt}")
            wait_for_store(count)
        reset_apc()
        assert completion(prompt, "control", "load") == cold
        reset_apc()
        completion([42] * 16 + [45], "recompute", "apc-seed")
        before, mp_before = _get(vllm_url + "/metrics"), _get(mp_url + "/metrics")
        assert completion(prompt, "recompute", "recompute") == cold
        after, mp_after = _get(vllm_url + "/metrics"), _get(mp_url + "/metrics")
        for name, body in (
            ("vllm-before", before),
            ("vllm-after", after),
            ("mp-before", mp_before),
            ("mp-after", mp_after),
        ):
            (tmp_path / f"{name}.prom").write_text(body, encoding="utf-8")
        tokens = "vllm:prompt_tokens_by_source_total"
        assert (
            _metric(after, tokens, "local_cache_hit")
            - _metric(before, tokens, "local_cache_hit")
            == 16
        )
        assert _metric(after, tokens, "external_kv_transfer") == _metric(
            before, tokens, "external_kv_transfer"
        )
        assert _metric(before, tokens, "external_kv_transfer") >= 32
        retrieves = "lmcache_mp_num_finished_retrieves_total"
        assert _metric(mp_after, retrieves) == _metric(mp_before, retrieves) >= 1
        assert (
            "action=recompute reason=benefit_at_or_below_margin" in mp_log.read_text()
        )
        telemetry_url = mp_url + "/telemetry/cost-aware/events"
        deadline = time.monotonic() + 5
        while True:
            page = json.loads(_get(telemetry_url))
            events = page["events"]
            if any(
                event["type"] == "cost_aware.decision"
                and event["payload"]["action"] == "recompute"
                for event in events
            ):
                break
            assert time.monotonic() < deadline, page
            time.sleep(0.05)
        (tmp_path / "telemetry.json").write_text(
            json.dumps(page, indent=2), encoding="utf-8"
        )
        decisions = {
            event["payload"]["lookupAttemptId"]: event["payload"]
            for event in events
            if event["type"] == "cost_aware.decision"
        }
        assert any(
            event["payload"]["mpCompletionNs"] > event["payload"]["submitNs"]
            and decisions[event["payload"]["lookupAttemptId"]]["selectedTokens"] == 32
            and event["payload"]["engineReady"] == "UNVERIFIED"
            for event in events
            if event["type"] == "mp.retrieve.end"
            and event["payload"]["lookupAttemptId"] in decisions
        )
        by_attempt = {
            event["payload"]["lookupAttemptId"]: event["payload"]
            for event in events
            if event["type"] == "cost_aware.settled"
        }
        recomputed = [
            attempt
            for attempt, decision in decisions.items()
            if decision["action"] == "recompute"
        ]
        assert len(recomputed) == 1
        assert by_attempt[recomputed[0]]["payloadLogicalBytes"] == 0
        assert all(
            event["payload"]["lookupAttemptId"] != recomputed[0]
            for event in events
            if event["type"] == "mp.retrieve.end"
        )
        status = json.loads(_get(mp_url + "/status"))
        (tmp_path / "status.json").write_text(
            json.dumps(status, indent=2), encoding="utf-8"
        )
        assert status["storage_manager"]["l1_manager"]["read_locked_count"] == 0
