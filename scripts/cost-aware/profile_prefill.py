# SPDX-License-Identifier: Apache-2.0
"""Measure GPU APC prefill using an isolated vLLM 0.29.0 server."""

# Standard
from argparse import ArgumentParser, Namespace
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from threading import Barrier
from urllib.error import URLError
from urllib.request import Request, urlopen
from uuid import uuid4
import csv
import hashlib
import importlib.metadata
import json
import math
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time

# Third Party
from prometheus_client.parser import text_string_to_metric_families

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

# First Party
from lmcache.v1.distributed.cost_aware.profile import (  # noqa: E402
    GRID_COMPUTED_CACHED,
    SCHEMA_VERSION,
    Cell,
    finite_cost,
    interpolation_regions,
    runtime_fingerprint,
    triangle_regions,
)

BLOCK_SIZE = 16
SERVED_MODEL = "prefill-profile"
PREFILL = "vllm:request_prefill_time_seconds"
COMPUTED = "vllm:request_prefill_kv_computed_tokens"
SOURCE = "vllm:prompt_tokens_by_source_total"


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _save_json(path: Path, data: dict) -> None:
    path.write_text(
        json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )


def _computed_grid(args: Namespace) -> tuple[set[Cell], set[Cell]]:
    """Cross computed and cached token counts within the context window.

    The holdout sits near each triangle's centroid, with its cached prefix
    aligned to a block.
    """
    computed = {int(value) for value in args.computed_tokens.split(",")}
    cached = {int(value) for value in args.cached_tokens.split(",")}
    if min(computed) < 1 or min(cached) < 0 or any(a % BLOCK_SIZE for a in cached):
        raise ValueError("cached tokens must align to a block; computed must be >= 1")
    train = {
        (n + a, a) for n in computed for a in cached if n + a <= args.max_prompt_tokens
    }
    holdout = set()
    for region in triangle_regions(train):
        a = sum(a for _, a in region.corners) // (3 * BLOCK_SIZE) * BLOCK_SIZE
        n = sum(p - a_ for p, a_ in region.corners) // 3
        if not region.strictly_contains(n + a, a):
            raise ValueError(f"grid too fine for a holdout in {region.corners}")
        holdout.add((n + a, a))
    if not holdout:
        raise ValueError("grid needs at least two computed and two cached sizes")
    return train, holdout


def _grid(args: Namespace) -> tuple[set[Cell], set[Cell]]:
    if args.computed_tokens:
        return _computed_grid(args)
    lengths = sorted({int(value) for value in args.prompt_lengths.split(",")})
    ratios = {Decimal(value) for value in args.apc_ratios.split(",")}
    if min(lengths) < 1 or any(
        not ratio.is_finite() or not 0 <= ratio <= 1 for ratio in ratios
    ):
        raise ValueError(
            "prompt lengths must be positive and APC ratios must be in [0, 1]"
        )
    train = {
        (p, min(int(p * ratio), p - 1) // BLOCK_SIZE * BLOCK_SIZE)
        for p in lengths
        for ratio in ratios
    }
    holdout = set()
    for region in interpolation_regions(train):
        p0, p1 = region.prompts
        a0, a1 = region.prefixes
        point = ((p0 + p1) // 2, (a0 + a1) // (2 * BLOCK_SIZE) * BLOCK_SIZE)
        if p0 < point[0] < p1 and a0 < point[1] < a1:
            holdout.add(point)
    if not holdout:
        raise ValueError(
            "grid needs a shared APC interval with an interior block-aligned holdout"
        )
    return train, holdout


def _render_metrics(url: str, path: Path) -> dict[tuple[str, str], float]:
    with urlopen(url + "/metrics", timeout=20) as response:
        content = response.read().decode()
    path.write_text(content, encoding="utf-8")
    metrics = {}
    inventory = {}
    for family in text_string_to_metric_families(content):
        buckets = set()
        for sample in family.samples:
            if sample.labels.get("model_name") != SERVED_MODEL:
                continue
            if sample.name.endswith("_bucket"):
                buckets.add(sample.labels["le"])
            if sample.labels.get("engine") != "0" or sample.name.endswith("_bucket"):
                continue
            metrics[sample.name, sample.labels.get("source", "")] = sample.value
        inventory[family.name] = {
            "type": family.type,
            "bucket_bounds": sorted(buckets, key=float),
        }
    if path.name == "startup.prom":
        _save_json(path.with_name("metric-inventory.json"), inventory)
    return metrics


def _request(
    url: str, path: Path, prompt: list[int], salt: str, barrier: Barrier | None = None
) -> dict:
    body = {
        "model": SERVED_MODEL,
        "prompt": prompt,
        "cache_salt": salt,
        "temperature": 0,
        "max_tokens": 1,
        "stream": True,
        "stream_options": {"include_usage": True},
        "return_token_ids": True,
    }
    request = Request(
        url + "/v1/completions",
        json.dumps(body).encode(),
        {"Content-Type": "application/json"},
    )
    if barrier is not None:
        barrier.wait(timeout=20)
    start_ns = time.perf_counter_ns()
    ttft = None
    ids_match = False
    done = False
    final = None
    with urlopen(request, timeout=60) as response, path.open("wb") as log:
        for line in response:
            received_ns = time.perf_counter_ns()
            log.write(line)
            if line.strip() == b"data: [DONE]":
                done = True
                break
            if not line.startswith(b"data: {"):
                continue
            frame = json.loads(line[6:])
            if frame.get("error"):
                raise ValueError(f"vLLM SSE error: {frame['error']}")
            for choice in frame["choices"]:
                if choice.get("token_ids") and ttft is None:
                    ttft = (received_ns - start_ns) / 1e6
                    ids_match = choice.get("prompt_token_ids") == prompt
            if frame.get("usage") is not None:
                final = frame
    if not done or final is None or ttft is None or not ids_match:
        raise ValueError(f"missing terminal SSE usage, token or prompt IDs in {path}")
    usage = final["usage"]
    return {
        "request_id": final["id"],
        "observed_at_utc": _utc(),
        "prompt_tokens": usage["prompt_tokens"],
        "cached_prefix_tokens": usage["prompt_tokens_details"]["cached_tokens"],
        "prefill_ms": final["metrics"]["time_to_first_token_ms"],
        "queue_ms": final["metrics"].get("queue_time_ms"),
        "client_ttft_ms": ttft,
        "evidence": str(path.relative_to(path.parents[1])),
    }


def _burst(
    url: str, output: Path, cell: Cell, phase: str, concurrency: int, iteration: int
) -> list[dict]:
    prompt, cached = cell
    salts = [uuid4().hex for _ in range(concurrency)]
    stem = f"{phase}-{prompt}-{cached}-{iteration}"
    for index, salt in enumerate(salts):
        if cached:
            seed = _request(
                url,
                output / "evidence" / f"{stem}-{index}-seed.sse",
                [42] * cached + [43],
                salt,
            )
            if seed["prompt_tokens"] != cached + 1 or seed["cached_prefix_tokens"] != 0:
                raise ValueError(
                    "seed request did not observe its expected cold prompt"
                )
    directory = output / "evidence"
    before = _render_metrics(url, directory / f"{stem}-before.prom")
    barrier = Barrier(concurrency)
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        futures = [
            pool.submit(
                _request,
                url,
                directory / f"{stem}-{i}.sse",
                [42] * cached + [44] * (prompt - cached),
                salt,
                barrier,
            )
            for i, salt in enumerate(salts)
        ]
        rows = [future.result() for future in futures]
    after = _render_metrics(url, directory / f"{stem}-after.prom")

    def delta(metric: str, source: str = "") -> float:
        key = (metric, source)
        value = after[key] - before[key]
        if not finite_cost(value):
            raise ValueError(f"invalid cumulative delta for {metric} ({source})")
        return value

    prefill_count = delta(PREFILL + "_count")
    prefill_sum = delta(PREFILL + "_sum") * 1000
    computed_count = delta(COMPUTED + "_count")
    computed = delta(COMPUTED + "_sum")
    preemptions = delta("vllm:num_preemptions_total")
    local_hit = delta(SOURCE, "local_cache_hit")
    local_compute = delta(SOURCE, "local_compute")
    external = delta(SOURCE, "external_kv_transfer")
    errors = []
    if preemptions != 0:
        errors.append("preemption")
    if prefill_count != concurrency or computed_count != concurrency:
        errors.append("histogram_count")
    if external != 0:
        errors.append("external_kv_transfer")
    if (
        computed != concurrency * (prompt - cached)
        or local_compute != computed
        or local_hit != concurrency * cached
        or any(
            row["prompt_tokens"] != prompt or row["cached_prefix_tokens"] != cached
            for row in rows
        )
    ):
        errors.append("token_coverage")
    if not all(finite_cost(row["prefill_ms"]) for row in rows) or not math.isclose(
        prefill_sum, sum(row["prefill_ms"] for row in rows), abs_tol=0.01, rel_tol=1e-6
    ):
        errors.append("prefill_timing")
    for row in rows:
        row.update(
            {
                "phase": phase,
                "status": "rejected" if errors else "accepted",
                "rejection_reason": ",".join(errors),
                "target_prompt_tokens": prompt,
                "target_cached_prefix_tokens": cached,
                "computed_tokens": None if errors else prompt - cached,
                "computed_tokens_source": "SSE complement verified by burst counters",
                "preemptions_in_burst": preemptions,
                "prefill_histogram_delta_ms": prefill_sum,
                "prefill_histogram_delta_count": prefill_count,
                "before_scrape": f"evidence/{stem}-before.prom",
                "after_scrape": f"evidence/{stem}-after.prom",
            }
        )
    return rows


def _collect(args: Namespace, train: set[Cell], holdout: set[Cell]) -> int:
    version = importlib.metadata.version("vllm")
    if version.partition("+")[0] != "0.29.0":
        raise ValueError(f"expected vLLM 0.29.0, found {version}")
    if not re.fullmatch(r"[0-9a-f]{40}", args.revision):
        raise ValueError("--revision must be an immutable 40-character model commit")
    model_path = Path(args.model)
    if model_path.exists() and (
        not model_path.is_dir() or model_path.name != args.revision
    ):
        raise ValueError(
            "for a local model use the snapshot directory named by --revision"
        )
    output = args.output_dir
    output.mkdir(parents=True)
    (output / "evidence").mkdir()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    max_length = max(p for p, _ in train) + 1
    command = [
        sys.executable,
        "-c",
        "from vllm.entrypoints.cli.main import main; main()",
        "serve",
        args.model,
        "--revision",
        args.revision,
        "--served-model-name",
        SERVED_MODEL,
        "--port",
        str(port),
        "--host",
        "127.0.0.1",
        "--dtype",
        "float16",
        *(("--quantization", args.quantization) if args.quantization else ()),
        "--kv-cache-dtype",
        "auto",
        "--tensor-parallel-size",
        "1",
        "--kv-cache-memory-bytes",
        str(args.kv_cache_bytes),
        "--gpu-memory-utilization",
        str(args.gpu_memory_utilization),
        "--block-size",
        str(BLOCK_SIZE),
        "--prefix-match-unit",
        str(BLOCK_SIZE),
        "--max-model-len",
        str(max_length),
        "--max-num-seqs",
        str(args.concurrency),
        "--enforce-eager",
        "--generation-config",
        "vllm",
        "--enable-prefix-caching",
        "--enable-prompt-tokens-details",
        "--enable-per-request-metrics",
    ]
    env = dict(os.environ, VLLM_USE_V2_MODEL_RUNNER="0", VLLM_NO_USAGE_STATS="1")
    env["PATH"] = os.pathsep.join((str(Path(sys.executable).parent), env["PATH"]))
    runtime = {
        "model": args.model,
        "model_revision": args.revision,
        "vllm_version": "0.29.0",
        "vllm_build": version,
        "runner": "v1",
        "engine": "v1",
        "dtype": "float16",
        "kv_dtype": "auto",
        "tensor_parallel_size": 1,
        "pipeline_parallel_size": 1,
        "data_parallel_size": 1,
        "gpu": subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,driver_version",
                "--format=csv,noheader",
            ],
            text=True,
            timeout=15,
        ).splitlines(),
        "cuda_visible_devices": env.get("CUDA_VISIBLE_DEVICES"),
        "lmcache_revision": subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            text=True,
            timeout=15,
        ).strip(),
        "profiler_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "block_size": BLOCK_SIZE,
        "chunk_size": 64,
        "gpu_kv_bytes": args.kv_cache_bytes,
        "quantization": args.quantization,
        "concurrency": args.concurrency,
        "load_class": "isolated_same_cell_bursts",
        "prefill_policy": "chunked_prefill_eager",
        "external_kv_transfer": False,
        "apc_enabled": True,
        "transfer_path": "none",
        "tier": "gpu_apc",
        "adapter": "none",
        "gpu_memory_utilization": args.gpu_memory_utilization,
        "max_model_len": max_length,
    }
    run = {
        "schema_version": SCHEMA_VERSION,
        "data_kind": "measured",
        "run_id": uuid4().hex,
        "runtime": runtime,
        "fingerprint": runtime_fingerprint(runtime),
        "started_at_utc": _utc(),
        **({"grid": GRID_COMPUTED_CACHED} if args.computed_tokens else {}),
        "train_cells": sorted(train),
        "holdout_cells": sorted(holdout),
        "argv": command,
        "warmup": args.warmup,
        "iterations": args.iterations,
    }
    url = f"http://127.0.0.1:{port}"
    raw_rows: list[dict] = []
    holdout_rows: list[dict] = []
    log_path = output / "vllm.log"
    try:
        with (
            log_path.open("wb") as log,
            subprocess.Popen(
                command,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            ) as server,
        ):
            try:
                deadline = time.monotonic() + args.startup_timeout
                while True:
                    if server.poll() is not None or time.monotonic() >= deadline:
                        raise ValueError(f"vLLM startup failed, see {log_path}")
                    try:
                        with urlopen(url + "/version", timeout=2) as reply:
                            identity = json.load(reply)
                        if identity["version"].partition("+")[0] != "0.29.0":
                            raise ValueError(
                                "HTTP endpoint returned an unexpected version"
                            )
                        _save_json(output / "version.json", identity)
                        break
                    except URLError:
                        time.sleep(0.5)
                _render_metrics(url, output / "evidence/startup.prom")
                for phase, count, cells, rows in (
                    ("warmup", args.warmup, train | holdout, raw_rows),
                    ("train", args.iterations, train, raw_rows),
                    ("holdout", args.iterations, holdout, holdout_rows),
                ):
                    for iteration in range(count):
                        for cell in sorted(cells):
                            rows.extend(
                                _burst(
                                    url,
                                    output,
                                    cell,
                                    phase,
                                    args.concurrency,
                                    iteration,
                                )
                            )
                run["capture_complete"] = True
            finally:
                if server.poll() is None:
                    server.terminate()
                    try:
                        server.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        os.killpg(server.pid, signal.SIGKILL)
    finally:
        run.setdefault("capture_complete", False)
        run["finished_at_utc"] = _utc()
        _save_json(output / "raw.json", {**run, "samples": raw_rows})
        _save_json(output / "holdout.json", {**run, "samples": holdout_rows})
        all_rows = raw_rows + holdout_rows
        if all_rows:
            with (output / "raw.csv").open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=list(all_rows[0]))
                writer.writeheader()
                writer.writerows(all_rows)
    if any(row["status"] == "rejected" for row in raw_rows + holdout_rows):
        print(
            "Capture contains rejected bursts. See rejection_reason in raw.csv.",
            file=sys.stderr,
        )
    return 0


def main() -> int:
    """Run the standalone collector and preserve raw artifacts for inspection."""
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--prompt-lengths", default="256,512")
    parser.add_argument("--apc-ratios", default="0,0.25,0.5")
    parser.add_argument(
        "--computed-tokens",
        help="Uncached token counts to cross with --cached-tokens. Replaces "
        "--prompt-lengths/--apc-ratios and covers nearly complete prefixes.",
    )
    parser.add_argument("--cached-tokens", default="0,256,512,1024,2048")
    parser.add_argument("--max-prompt-tokens", type=int, default=4095)
    parser.add_argument("--quantization")
    parser.add_argument("--gpu-memory-utilization", type=float, default=0.65)
    parser.add_argument("--kv-cache-bytes", type=int, default=268435456)
    parser.add_argument("--startup-timeout", type=float, default=120)
    parser.add_argument("--warmup", type=int, default=2)
    parser.add_argument("--iterations", type=int, default=10)
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.warmup < 0 or min(args.iterations, args.concurrency) < 1:
            raise ValueError(
                "warmup must be nonnegative and iterations/concurrency positive"
            )
        if sys.platform != "linux" or not shutil.which("nvidia-smi"):
            raise ValueError("collector requires Linux with an NVIDIA GPU")
        return _collect(args, *_grid(args))
    except (
        OSError,
        ValueError,
        KeyError,
        InvalidOperation,
        subprocess.SubprocessError,
    ) as exc:
        print(f"Prefill capture failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
