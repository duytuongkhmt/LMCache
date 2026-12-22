# SPDX-License-Identifier: Apache-2.0
"""Exercise the unmodified LMCache MP baseline and save per-case evidence."""

from __future__ import annotations

# Standard
from argparse import ArgumentParser, Namespace
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any
import json
import os
import subprocess
import time
import uuid


REVISION = "e5872b6ce24b557d1356374b824cf71afd2e8a61"
CONNECTOR = "lmcache.integration.vllm.lmcache_mp_connector"
MODEL = "Qwen/Qwen2.5-0.5B-Instruct"
L1_HITS = "lmcache_mp_lookup_hit_l1_tokens_total"
L2_HITS = "lmcache_mp_lookup_hit_l2_tokens_total"
REQUESTED = "lmcache_mp_lookup_requested_tokens_total"
EXTERNAL_HITS = "vllm:external_prefix_cache_hits_total"
APC_HITS = "vllm:prefix_cache_hits_total"
RESTORES = "lmcache_mp_num_finished_retrieves_total"
CHUNKS_LOADED = "lmcache_mp_num_chunks_loaded_total"
PHASE_CASES = {
    "baseline": ("ST-001",),
    "l1": ("ST-002", "ST-003", "ST-004", "ST-006", "ST-008", "ST-009",
           "ST-010", "ST-011"),
    "l2": ("ST-005",),
    "apc": ("ST-007",),
    "report": ("ST-012",),
}


def require(condition: bool, message: str) -> None:
    """Fail a smoke assertion even when Python runs with optimizations."""
    if not condition:
        raise AssertionError(message)


def save(path: Path, value: Any) -> None:
    """Persist a JSON evidence record."""
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load(path: Path) -> Any:
    """Load a JSON evidence record."""
    return json.loads(path.read_text(encoding="utf-8"))


def counters(body: str) -> dict[str, float]:
    """Sum Prometheus samples with the same name across label sets."""
    # Third Party
    from prometheus_client.parser import text_string_to_metric_families

    values: dict[str, float] = {}
    for family in text_string_to_metric_families(body):
        for sample in family.samples:
            values[sample.name] = values.get(sample.name, 0) + sample.value
    return values


class SmokeRun:
    """Run isolated, sequential smoke cases against the selected runtime phase."""

    def __init__(self, args: Namespace) -> None:
        """Bind configured endpoints, the artifact directory and the token geometry."""
        self.args = args
        self.root = args.output
        self.phase = args.phase
        self.directory = self.root / args.phase
        self.directory.mkdir(parents=True, exist_ok=False)
        self.chunk = args.chunk
        self.fixture: dict[str, Any] = {}
        self.object_groups = 0

    def get(self, base: str, path: str) -> Any:
        """Fetch a JSON endpoint or the Prometheus text exposition."""
        # Third Party
        import httpx

        response = httpx.get(
            base.rstrip("/") + path, timeout=self.args.timeout, trust_env=False
        )
        response.raise_for_status()
        return response.text if path == "/metrics" else response.json()

    def status(self) -> dict[str, Any]:
        """Read the MP server's status, including the single L1 manager."""
        return self.get(self.args.mp_http_url, "/status")

    def wait(self, predicate: Callable[[], bool], timeout: float, label: str) -> None:
        """Poll an observable postcondition within the allotted time."""
        end = time.monotonic() + timeout
        while True:
            if predicate():
                return
            require(time.monotonic() < end, f"timed out waiting for {label}")
            time.sleep(0.15)

    def settled(self, *, empty: bool = False) -> None:
        """Wait for store, prefetch and read-lock work on the dedicated server."""
        def idle() -> bool:
            report = self.status()
            storage = report["storage_manager"]
            l1 = storage["l1_manager"]
            store = storage["store_controller"]
            prefetch = storage["prefetch_controller"]
            return (
                not report["active_prefetch_jobs"]
                and not report["active_sessions"]
                and not prefetch["in_flight_request_count"]
                and not prefetch["submission_queue_size"]
                and not prefetch["pending_queue_size"]
                and not prefetch["high_priority_queue_size"]
                and not l1["read_locked_count"]
                and not l1["staging_object_count"]
                and not any(store[key] for key in (
                    "pending_keys_count", "in_flight_task_count",
                    "queued_keys_count", "deferred_l1_deletion_count",
                ))
                and (not empty or l1["total_object_count"] == 0)
            )

        self.wait(idle, self.args.timeout, "MP quiescence")

    def l1_objects(self) -> int:
        """Count resident objects using the single-L1 status contract."""
        return self.status()["storage_manager"]["l1_manager"]["total_object_count"]

    def snapshot(self, name: str, *, mp: bool = True) -> dict[str, float]:
        """Save raw scrapes and return sums for exact metric names."""
        sources = {"vllm": self.args.vllm_url}
        if mp:
            sources["mp"] = self.args.mp_http_url
        values = {}
        for source, url in sources.items():
            body = self.get(url, "/metrics")
            (self.directory / f"{name}-{source}.prom").write_text(body, encoding="utf-8")
            values.update(counters(body))
        return values

    def provenance(self) -> None:
        """Require startup manifests and cross-check public server identities."""
        modes = {"baseline": ("baseline",), "l1": ("mp-l1", "l1"),
                 "l2": ("mp-l2", "l2"), "apc": ("mp-l1", "apc")}
        manifests = [load(self.root / f"provenance-{mode}.json")
                     for mode in modes[self.phase]]
        if self.phase != "baseline":
            manifests.insert(0, load(self.root / "provenance-baseline.json"))
        for item in manifests:
            require(not item["errors"] and item["revision"] == REVISION,
                    "invalid startup provenance")
            require(item["packages"]["connector_module"] == CONNECTOR,
                    "startup selected the wrong connector")
            require(item["packages"]["vllm_version"].partition("+")[0] == "0.29.0",
                    "unexpected startup vLLM version")
        for item in manifests[1:]:
            for key in ("python", "revision", "runner_env", "packages"):
                # The CUDA probe reports the package/config evidence in both manifests.
                require(item[key] == manifests[0][key], f"server/engine differ in {key}")
        version = self.get(self.args.vllm_url, "/version")
        require(version["version"].partition("+")[0] == "0.29.0", f"unexpected {version}")
        models = self.get(self.args.vllm_url, "/v1/models")["data"]
        require(self.args.model in {item["id"] for item in models}, "model is not served")
        evidence = {"vllm_version": version, "models": models, "startup": manifests}
        if self.phase != "baseline":
            commit = self.get(self.args.mp_http_url, "/commit_id")
            if commit:
                require(REVISION.startswith(commit.removeprefix("g")), "MP commit mismatch")
            evidence["mp_reported_commit"] = commit
            evidence["mp_version"] = self.get(self.args.mp_http_url, "/lmc_version")
        save(self.directory / "identity.json", evidence)

    def completion(self, prompt: str, salt: str, name: str) -> list[int]:
        """Stream greedy output and save token IDs, timings and raw response chunks."""
        # Third Party
        import httpx

        token_ids = self.fixture["prompts"][prompt]
        payload = {
            "model": self.args.model, "prompt": token_ids, "cache_salt": salt,
            "request_id": uuid.uuid4().hex, "temperature": 0, "seed": 42,
            "max_tokens": 4, "ignore_eos": True, "add_special_tokens": False,
            "stream": True, "stream_options": {"include_usage": True},
            "return_token_ids": True,
        }
        start = time.monotonic()
        first = None
        output: list[int] = []
        chunks = []
        done = False
        with httpx.stream("POST", self.args.vllm_url.rstrip("/") + "/v1/completions",
                          json=payload, trust_env=False, timeout=self.args.timeout) as response:
            if response.is_error:
                (self.directory / f"{name}-http-error.txt").write_bytes(response.read())
            response.raise_for_status()
            for line in response.iter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    done = True
                    break
                event = json.loads(data)
                chunks.append(event)
                for choice in event.get("choices", []):
                    ids = choice.get("token_ids") or []
                    if ids and first is None:
                        first = time.monotonic()
                    output.extend(ids)
        elapsed = (time.monotonic() - start) * 1000
        save(self.directory / f"{name}.json", {
            "request": payload, "response": chunks, "token_ids": output,
            "ttft_ms": None if first is None else (first - start) * 1000,
            "e2e_ms": elapsed, "done": done,
        })
        require(done and len(output) == 4 and not any("error" in c for c in chunks),
                "completion did not produce four token IDs and a successful SSE terminator")
        usages = [chunk["usage"] for chunk in chunks if chunk.get("usage")]
        require(bool(usages) and usages[-1]["prompt_tokens"] == len(token_ids),
                "server prompt token count differs from the exact fixture")
        if self.phase != "baseline":
            expected = self.fixture["outputs"][prompt]
            require(output == expected, f"greedy token mismatch for {prompt}: {output}")
        return output

    def baseline(self) -> str:
        """Record exact prompt fixtures and their cache-free greedy outputs."""
        # Third Party
        from transformers import AutoTokenizer

        tokenizer = AutoTokenizer.from_pretrained(self.args.model)
        text = "The cache retains blocks of attention state. A test compares exact tokens. "
        pool = tokenizer.encode(text * (self.chunk + 1), add_special_tokens=False)
        base = pool[: 2 * self.chunk + 1]
        replacement = next(token for token in pool if token != base[self.chunk])
        partial = list(base)
        partial[self.chunk] = replacement
        self.fixture = {
            "model": self.args.model, "chunk": self.chunk, "salt": uuid.uuid4().hex,
            "prompts": {"warm": base, "full": base[:-1], "partial": partial,
                        "prime": base[: self.chunk + 1]},
            "outputs": {},
        }
        self.snapshot("before", mp=False)
        for prompt in self.fixture["prompts"]:
            self.fixture["outputs"][prompt] = self.completion(
                prompt, self.fixture["salt"] + "-baseline", prompt
            )
        self.snapshot("after", mp=False)
        save(self.root / "fixture.json", self.fixture)
        return "Four greedy reference completions recorded without a connector."

    def registration(self) -> str:
        """Assert one worker context and confirm its registered cache geometry."""
        report = self.status()
        save(self.directory / "registration.json", report)
        require(report["is_healthy"], "MP reports unhealthy")
        require(report["chunk_size"] == self.chunk, "unexpected server chunk size")
        require(len(report["registered_gpu_ids"]) == 1, "expected exactly one GPU registration")
        contexts = list(report["cache_context_meta"].values())
        require(len(contexts) == 1 and contexts[0]["world_size"] == 1,
                "expected exactly one cache context and one rank")
        groups = contexts[0]["kv_cache_layout"]["kernel_groups"]
        require(bool(groups), "no registered KV groups")
        require(all(group["tokens_per_block"] == 16 and not group["is_mla"]
                    and group["dtype"] == "torch.float16" for group in groups),
                "unexpected registered KV geometry")
        self.object_groups = len({group["object_group_idx"] for group in groups})
        adapters = report["storage_manager"]["num_l2_adapters"]
        require(adapters == (1 if self.phase == "l2" else 0), "unexpected L2 adapter count")
        return "Healthy MP server with one GPU registration and nonempty KV group metadata."

    def hit(self, name: str, prompt: str, salt: str, l1: int, l2: int, apc: int = 0,
            *, external: int | None = None) -> str:
        """Check one isolated request's cache-source counters and output."""
        before = self.snapshot(f"{name}-before")
        self.completion(prompt, salt, name)
        requested = len(self.fixture["prompts"][prompt]) // self.chunk * self.chunk - apc
        expected = {
            L1_HITS: l1,
            L2_HITS: l2,
            APC_HITS: apc,
            REQUESTED: requested,
            RESTORES: int(l1 + l2 > 0),
            CHUNKS_LOADED: (l1 + l2) // self.chunk * self.object_groups,
        }
        if external is not None:
            expected[EXTERNAL_HITS] = external
        return self.verify_deltas(name, before, expected)

    def verify_deltas(
        self, name: str, before: dict[str, float], expected: dict[str, int]
    ) -> str:
        """Require expected metric changes and save the final quiescent status."""
        self.settled()
        # The event bus processes transfer completion separately from the RPC.
        deadline = time.monotonic() + min(5, self.args.timeout)
        while True:
            after = self.snapshot(f"{name}-after")
            delta = {key: after.get(key, 0) - before.get(key, 0) for key in expected}
            if delta == expected or time.monotonic() >= deadline:
                break
            time.sleep(0.15)
        computed = "vllm:request_prefill_kv_computed_tokens_sum"
        save(self.directory / f"{name}-deltas.json", {
            "observed": delta, "expected": expected,
            "prefill_accounted_computed_tokens": (
                after[computed] - before.get(computed, 0) if computed in after else None
            ),
        })
        save(self.directory / f"{name}-status.json", self.status())
        require(delta == expected, f"unexpected hit attribution: {delta}, expected {expected}")
        return f"Greedy token IDs matched baseline. Source deltas: {delta}."

    def direct_lookup(self, name: str, prompt: str, salt: str, action: str,
                      *, start: int = 0) -> int | None:
        """Drive real MP RPCs on warmed keys and record deterministic lock ownership cases."""
        # First Party
        from lmcache.v1.client.transport.grpc_impl.client import GrpcMultiprocessClient
        from lmcache.v1.common.custom_types import IPCCacheServerKey
        from lmcache.v1.common.engine_dtype import KV_DTYPE_TAG_NAME, kv_dtype_tag_code

        self.settled()
        original = self.status()
        model_name = next(iter(original["cache_context_meta"].values()))["model_name"]
        tokens = self.fixture["prompts"][prompt]
        end = len(tokens) // self.chunk * self.chunk
        options = {KV_DTYPE_TAG_NAME: kv_dtype_tag_code("float16")}
        if start:
            options["lmcache.hint.engine_computed_tokens"] = start
        if self.args.kv_revision:
            options["lmcache.tag.revision"] = self.args.kv_revision

        client = GrpcMultiprocessClient(self.args.mp_grpc_url)
        path = self.directory / f"{name}-rpc.json"
        snapshots = {"before": original, "expected_absolute_end": end, "start": start}
        pending: dict[str, tuple[IPCCacheServerKey, bool]] = {}
        result = None

        def record(step: str) -> dict:
            status = self.status()
            snapshots[step] = status
            return status

        def start_lookup() -> IPCCacheServerKey:
            key = IPCCacheServerKey.from_token_ids(
                model_name=model_name, world_size=1, worker_id=None, token_ids=tokens,
                start=start, end=end, request_id=uuid.uuid4().hex,
                cache_salt=salt, request_configs=options,
            )
            pending[key.request_id] = (key, False)
            client.lookup(key, 1).result(timeout=self.args.timeout)
            return key

        def read_locks(report: dict) -> int:
            return report["storage_manager"]["l1_manager"]["read_locked_count"]

        def consume(key: IPCCacheServerKey) -> int:
            nonlocal result
            value = client.query_prefetch_status(key.request_id).result(timeout=self.args.timeout)
            snapshots[f"status-{key.request_id}"] = value
            require(value is not None, "L1-only lookup did not complete inline")
            if value > start:
                pending[key.request_id] = (replace(key, end=value), True)
            require(value == end, f"expected absolute status {end}, got {value}")
            result = value
            return value

        def close_request(key: IPCCacheServerKey, *, free: bool = False) -> None:
            if free:
                client.free_lookup_locks(key, 1).result(timeout=self.args.timeout)
                pending[key.request_id] = (key, False)
            client.end_session(key.request_id).result(timeout=self.args.timeout)
            pending.pop(key.request_id)

        try:
            key = start_lookup()
            snapshots["request_id"] = key.request_id
            lookup = record("lookup_ack")
            require(read_locks(lookup) > 0 and lookup["active_prefetch_jobs"] == 1,
                    "lookup did not hold a matched KV object before status")
            if action == "abort-before":
                close_request(key)
            else:
                consume(key)
                require(record("consumed")["active_prefetch_jobs"] == 0, "job not consumed")
                if action == "abort-after":
                    close_request(key)
                    after = record("after_end_session")
                    require(after["active_prefetch_jobs"] == 0
                            and after["active_sessions"] == original["active_sessions"],
                            "job or session remains after END_SESSION")
                    if read_locks(after):
                        try:
                            self.wait(lambda: read_locks(self.status()) == 0, self.args.read_ttl + 3,
                                      "read-lock TTL recovery")
                        finally:
                            record("after_wait_for_ttl")
                        raise AssertionError("read lock survived END_SESSION after status consumption")
                elif action == "shared":
                    other = start_lookup()
                    snapshots["other_request_id"] = other.request_id
                    consume(other)
                    close_request(key, free=True)
                    require(read_locks(record("after_first_free")) > 0,
                            "first FREE removed the other request's shared locks")
                    close_request(other, free=True)
                else:
                    close_request(key, free=True)
            final = record("final")
            require(read_locks(final) == 0 and final["active_prefetch_jobs"] == 0
                    and final["active_sessions"] == original["active_sessions"],
                    "locks, job or session remain after cleanup")
        finally:
            save(path, snapshots)
            try:
                for key, held in list(pending.values()):
                    close_request(key, free=held)
            finally:
                client.close()
        return result

    def l2_hit(self) -> str:
        """Seed Redis, wait for L1 removal and prove Redis-sourced reuse."""
        self.registration()
        salt = self.fixture["salt"] + "-redis"
        redis = ["redis-cli", "-h", self.args.redis_host, "-p", str(self.args.redis_port)]
        def dbsize() -> int:
            return int(subprocess.check_output([*redis, "DBSIZE"], text=True, timeout=5))

        before = dbsize()
        self.hit("redis-seed", "warm", salt, 0, 0, external=0)
        self.wait(lambda: dbsize() > before, self.args.timeout, "Redis writes")
        self.settled(empty=True)
        save(self.directory / "redis-placement.json", {
            "keys_before": before, "keys_after": dbsize(), "mp_status": self.status(),
        })
        def redis_commands() -> str:
            return subprocess.check_output([*redis, "INFO", "commandstats"], text=True, timeout=5)

        ops_before = redis_commands()
        result = self.hit("redis-hit", "warm", salt, 0, 2 * self.chunk,
                          external=2 * self.chunk)
        ops_after = redis_commands()
        save(self.directory / "redis-commandstats.json", {"before": ops_before, "after": ops_after})

        def get_calls(info: str) -> int:
            for line in info.splitlines():
                if line.startswith("cmdstat_get:calls="):
                    return int(line.removeprefix("cmdstat_get:calls=").split(",", 1)[0])
            return 0

        get_delta = get_calls(ops_after) - get_calls(ops_before)
        require(get_delta == 2 * self.object_groups,
                f"unexpected Redis GET count for two full chunks: {get_delta}")
        self.settled(empty=True)
        save(self.directory / "redis-after.json", self.status())
        return result

    def execute(self) -> dict[str, dict[str, str]]:
        """Run the selected phase and continue independent cases after failures."""
        if self.phase != "baseline":
            self.fixture = load(self.root / "fixture.json")
            require(self.fixture["chunk"] == self.chunk and self.fixture["model"] == self.args.model,
                    "fixture uses a different chunk size or model")
        self.provenance()
        if self.phase == "baseline":
            actions = {"ST-001": self.baseline}
        else:
            salt = self.fixture["salt"]
            span = 2 * self.chunk

            def cold() -> str:
                before = self.l1_objects()
                result = self.hit("cold", "warm", salt + "-warm", 0, 0, external=0)
                self.wait(lambda: self.l1_objects() > before, self.args.timeout, "CPU cache seed")
                self.settled()
                save(self.directory / "cold-after-store.json", self.status())
                return result

            def full() -> str:
                end = self.direct_lookup("full-range", "full", salt + "-warm", "free")
                self.hit("full-hit", "full", salt + "-warm", span, 0, external=span)
                return f"Status={end} equals prompt length. Four greedy output tokens matched."

            def concurrent() -> str:
                self.direct_lookup("shared", "warm", salt + "-warm", "shared")
                before = self.snapshot("concurrent-before")
                with ThreadPoolExecutor(max_workers=2) as pool:
                    futures = [pool.submit(self.completion, "warm", salt + "-warm",
                                           f"concurrent-{index}") for index in (1, 2)]
                    for future in futures:
                        future.result()
                result = self.verify_deltas("concurrent", before, {
                    L1_HITS: 2 * span, L2_HITS: 0, APC_HITS: 0, REQUESTED: 2 * span,
                    EXTERNAL_HITS: 2 * span, RESTORES: 2,
                    CHUNKS_LOADED: 4 * self.object_groups,
                })
                return f"Two overlapping RPC holds verified. {result}"

            def apc() -> str:
                self.wait(lambda: len(self.status()["registered_gpu_ids"]) == 1,
                          self.args.timeout, "a single live GPU registration for the APC engine")
                self.registration()
                self.completion("prime", salt + "-warm", "apc-prime")
                self.settled()
                self.direct_lookup("apc-range", "warm", salt + "-warm", "free",
                                   start=self.chunk)
                return self.hit("apc-overlap", "warm", salt + "-warm", self.chunk, 0,
                                apc=self.chunk, external=self.chunk)

            def abort_before() -> str:
                self.direct_lookup("abort-unconsumed", "warm", salt + "-warm", "abort-before")
                return "END_SESSION cleaned up the lookup while status was still unconsumed."

            def abort_after() -> str:
                end = self.direct_lookup(
                    "abort-consumed", "warm", salt + "-warm", "abort-after"
                )
                return f"END_SESSION cleaned up the consumed lookup with boundary {end}."

            actions = {
                "ST-002": self.registration,
                "ST-003": cold,
                "ST-004": lambda: self.hit("l1-hit", "warm", salt + "-warm", span, 0, external=span),
                "ST-005": self.l2_hit,
                "ST-006": lambda: self.hit("partial", "partial", salt + "-warm",
                                           self.chunk, 0, external=self.chunk),
                "ST-007": apc,
                "ST-008": full,
                "ST-009": abort_before,
                "ST-010": abort_after,
                "ST-011": concurrent,
            }
        results = {}
        for case in PHASE_CASES[self.phase]:
            try:
                results[case] = {"status": "Pass", "actual": actions[case]()}
            except Exception as error:
                results[case] = {"status": "Fail", "actual": f"{type(error).__name__}: {error}"}
            save(self.directory / "results.json", results)
            print(f"{case} {results[case]['status']} {results[case]['actual']}", flush=True)
        return results


def summarize(root: Path) -> dict[str, dict[str, str]]:
    """Inventory available metric families and aggregate per-case evidence."""
    results = {case: {"status": "Not Run", "actual": "No runtime evidence"}
               for cases in PHASE_CASES.values() for case in cases}
    for phase in ("baseline", "l1", "l2", "apc"):
        report = root / phase / "results.json"
        if report.exists():
            results.update(load(report))
    evidence = {}
    for path in sorted(root.glob("*/*.prom")):
        evidence[str(path.relative_to(root))] = sorted(counters(path.read_text(encoding="utf-8")))
    series = set().union(*evidence.values())
    expected = {"vllm:time_to_first_token_seconds_count", "vllm:e2e_request_latency_seconds_count",
                "vllm:request_prefill_time_seconds_count", L1_HITS, L2_HITS, APC_HITS,
                EXTERNAL_HITS, REQUESTED, RESTORES, CHUNKS_LOADED}
    if all(results[case]["status"] != "Not Run"
           for case in ("ST-001", "ST-004", "ST-005", "ST-007")):
        missing = sorted(expected - series)
        valid = not missing and all(results[case]["status"] == "Pass"
                                    for case in ("ST-001", "ST-004", "ST-005", "ST-007"))
        results["ST-012"] = {
            "status": "Pass" if valid else "Fail",
            "actual": f"Required metric families missing: {missing}. "
                      "Exposure and source checks only. See metric-verification.json.",
        }
    not_run = "Not run"
    verified = "Available and verified"
    unverified = "Available but semantics unverified"
    missing_instrumentation = "Missing instrumentation"
    client_status = verified if results["ST-001"]["status"] == "Pass" else not_run
    source_status = (verified if all(results[case]["status"] == "Pass"
                                     for case in ("ST-004", "ST-005", "ST-007"))
                     else not_run)
    observed = {
        "TTFT (client SSE)": client_status,
        "End-to-End Latency (client SSE)": client_status,
        "Prefill latency (engine elapsed)": (
            unverified if "vllm:request_prefill_time_seconds_count" in series else not_run
        ),
        "KV lookup latency (connector submit to status)": (
            unverified if "vllm:lmcache_mp_lookup_duration_seconds_count" in series else not_run
        ),
        "KV lookup latency (to candidate plan)": missing_instrumentation,
        "KV load latency (request-level L2 staging and load)": missing_instrumentation,
        "KV restore latency (to GPU ready in engine)": missing_instrumentation,
        "Reused tokens (isolated hit source counters)": source_status,
        "Reused tokens (actual per-request, all outcomes)": missing_instrumentation,
        "Recomputed tokens attributed to policy": missing_instrumentation,
        "Cost-Aware Load decisions": missing_instrumentation,
        "Cost-Aware Recompute decisions": missing_instrumentation,
        "Cache hit ratio (published external tier counters)": source_status,
        "Cache hit ratio (actual reuse over non-APC prompt tokens)": missing_instrumentation,
        "Throughput (controlled workload)": not_run,
        "Estimated versus actual cost": "Not applicable",
    }
    save(root / "metric-inventory.json", evidence)
    save(root / "metric-verification.json", observed)
    save(root / "summary.json", results)
    for case, outcome in results.items():
        print(f"{case} {outcome['status']} {outcome['actual']}")
    return results


def main() -> int:
    """Parse configuration and return an actionable process status."""
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=PHASE_CASES)
    parser.add_argument("--output", type=Path, default=Path(os.getenv("SMOKE_ARTIFACTS", "smoke-artifacts")))
    parser.add_argument("--model", default=os.getenv("SMOKE_MODEL", MODEL))
    parser.add_argument("--chunk", type=int, default=int(os.getenv("SMOKE_CHUNK_SIZE", "64")))
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument("--read-ttl", type=float, default=float(os.getenv("SMOKE_READ_TTL", "30")))
    parser.add_argument("--vllm-url", default=f"http://127.0.0.1:{os.getenv('SMOKE_VLLM_PORT', '8000')}")
    parser.add_argument("--mp-http-url", default=f"http://127.0.0.1:{os.getenv('SMOKE_MP_HTTP_PORT', '8080')}")
    parser.add_argument("--mp-grpc-url", default=f"grpc://127.0.0.1:{os.getenv('SMOKE_MP_PORT', '6555')}")
    parser.add_argument("--redis-host", default=os.getenv("SMOKE_REDIS_HOST", "127.0.0.1"))
    parser.add_argument("--redis-port", type=int, default=int(os.getenv("SMOKE_REDIS_PORT", "16379")))
    parser.add_argument("--kv-revision", help="explicit revision tag for direct RPCs if the engine uses one")
    args = parser.parse_args()
    if args.chunk < 16 or args.chunk % 16 or args.chunk * 2 + 5 > 512:
        parser.error("chunk must be a multiple of 16 fitting the 512-token runner recipe")
    if args.phase == "report":
        if not args.output.is_dir():
            parser.error("no smoke artifact directory")
        results = summarize(args.output)
    else:
        run = SmokeRun(args)
        try:
            results = run.execute()
        except Exception as error:
            results = {case: {"status": "Not Run", "actual": f"Precondition failed: {error}"}
                       for case in PHASE_CASES[args.phase]}
            save(run.directory / "results.json", results)
            print(f"Precondition failed: {error}")
    if any(result["status"] == "Fail" for result in results.values()):
        return 1
    return 2 if any(result["status"] == "Not Run" for result in results.values()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
