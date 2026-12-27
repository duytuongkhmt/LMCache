# SPDX-License-Identifier: Apache-2.0
"""Measure what an external KV hit costs a running vLLM and LMCache MP pair.

Each sample pairs two requests with the same prompt length and cached prefix:

1. an external hit, served by LMCache after vLLM's prefix cache is reset;
2. a prefix-cache hit on the blocks the first request just loaded.

Their TTFT difference is the full price of the external path as the client sees
it, including the engine-side wait that MP telemetry cannot observe. The time
from lookup to plan is removed because it is already spent when LMCache decides.

Run it on dedicated servers: it resets the vLLM prefix cache and clears L1.
"""

# Standard
from argparse import ArgumentParser, Namespace
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen
from uuid import uuid4
import json
import sys
import time

SCHEMA_VERSION = 1
TIERS = ("l1", "l2", "mixed")
EVENTS = "/telemetry/cost-aware/events"
SUFFIX_TOKENS = 32


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _call(url: str, body: dict | None = None, post: bool = False) -> dict:
    data = json.dumps(body or {}).encode() if post else None
    request = Request(url, data, {"Content-Type": "application/json"})
    with urlopen(request, timeout=60) as response:
        content = response.read()
    return json.loads(content) if content else {}


class Collector:
    """Drive one vLLM server and read its LMCache MP telemetry."""

    def __init__(self, args: Namespace) -> None:
        self._vllm = args.vllm_url.rstrip("/")
        self._mp = args.mp_url.rstrip("/")
        card = _call(self._vllm + "/v1/models")["data"][0]
        self._served_model = card["id"]
        self.runtime = {
            "model": card["root"],
            "vllm_version": _call(self._vllm + "/version")["version"].partition("+")[0],
        }
        self.chunk = _call(self._mp + "/status")["chunk_size"]
        self._cursor = ""
        self._drain()

    def _drain(self) -> list[dict]:
        events: list[dict] = []
        while True:
            page = _call(f"{self._mp}{EVENTS}?limit=500&cursor={self._cursor}")
            self._cursor = page["nextCursor"]
            events += page["events"]
            if len(page["events"]) < 500:
                return events

    def complete(self, prompt: list[int], salt: str) -> tuple[str, int, float]:
        """Return (response ID, cached tokens, client TTFT in ms)."""
        body = {
            "model": self._served_model,
            "prompt": prompt,
            "cache_salt": salt,
            "temperature": 0,
            "max_tokens": 1,
            "ignore_eos": True,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        request = Request(
            self._vllm + "/v1/completions",
            json.dumps(body).encode(),
            {"Content-Type": "application/json"},
        )
        ttft, final = None, None
        start = time.perf_counter_ns()
        with urlopen(request, timeout=120) as response:
            for line in response:
                if not line.startswith(b"data: {"):
                    continue
                now = time.perf_counter_ns()
                frame = json.loads(line[6:])
                if frame.get("error"):
                    raise ValueError(f"vLLM error: {frame['error']}")
                if frame["choices"] and ttft is None:
                    ttft = (now - start) / 1e6
                if frame.get("usage"):
                    final = frame
        if ttft is None or final is None:
            raise ValueError("vLLM stream ended without a token or usage")
        usage = final["usage"]
        details = usage.get("prompt_tokens_details") or {}
        if usage["prompt_tokens"] != len(prompt):
            raise ValueError("vLLM changed the prompt length")
        return final["id"], details.get("cached_tokens") or 0, ttft

    def settle(self, min_objects: int = 0) -> int:
        """Wait until stores reach every tier and no lock is held."""
        deadline = time.monotonic() + 30
        while True:
            storage = _call(self._mp + "/status")["storage_manager"]
            l1 = storage["l1_manager"]
            busy = l1["write_locked_count"] or l1["read_locked_count"]
            for controller in storage["store_controllers"].values():
                busy = busy or any(
                    controller[k]
                    for k in (
                        "pending_keys_count",
                        "in_flight_task_count",
                        "queued_keys_count",
                    )
                )
            count = l1["total_object_count"]
            if not busy and count >= min_objects:
                return count
            if time.monotonic() > deadline:
                raise ValueError("LMCache did not finish storing the seed prompt")
            time.sleep(0.02)

    def reset_engine(self) -> None:
        """Empty vLLM's prefix cache so the next hit has to be external."""
        deadline = time.monotonic() + 30
        # vLLM refuses while it still holds blocks for a store that just ended.
        while not _call(self._vllm + "/reset_prefix_cache", post=True)["success"]:
            if time.monotonic() > deadline:
                raise ValueError("vLLM did not release its prefix cache")
            time.sleep(0.05)

    def clear_l1(self) -> None:
        """Drop L1 so the next hit has to come from L2."""
        _call(self._mp + "/cache/clear", {"tier": "l1"}, post=True)

    def attempt(self, response_id: str) -> dict[str, dict]:
        """Return the events of the single lookup attempt behind a response."""
        found: dict[str, dict] = {}
        lookup = None
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            for event in self._drain():
                payload = event["payload"]
                if event["type"] == "cost_aware.decision" and payload[
                    "externalRequestId"
                ].startswith(response_id):
                    lookup = payload["lookupAttemptId"]
                if lookup is not None and payload.get("lookupAttemptId") == lookup:
                    found[event["type"]] = payload
            if {
                "cost_aware.decision",
                "cost_aware.settled",
                "mp.retrieve.end",
            } <= found.keys():
                return found
            time.sleep(0.02)
        raise ValueError(f"missing telemetry for {response_id}: {sorted(found)}")


def _sample(
    collector: Collector, tier: str, hit: int, salt: str, phase: str, index: int
) -> dict:
    prefix = [42] * hit
    if tier != "l1":
        collector.clear_l1()
    if tier == "mixed":
        # Reload half of the prefix, so L1 holds it and L2 alone has the rest.
        half = hit // collector.chunk // 2 * collector.chunk
        collector.reset_engine()
        collector.complete(prefix[:half] + [45], salt)
        collector.settle()
    collector.reset_engine()
    suffix = 100 + 2 * index
    response, cached, external_ttft = collector.complete(
        prefix + [suffix] * SUFFIX_TOKENS, salt
    )
    events = collector.attempt(response)
    collector.settle()
    _, apc_cached, apc_ttft = collector.complete(
        prefix + [suffix + 1] * SUFFIX_TOKENS, salt
    )
    decision = events["cost_aware.decision"]
    settled = events["cost_aware.settled"]
    restored = events["mp.retrieve.end"]
    lookup_ms = (decision["planReadyNs"] - decision["lookupStartedNs"]) / 1e6
    staging_ms = 0.0
    if "l1ReadyNs" in settled:
        staging_ms = (settled["l1ReadyNs"] - decision["planReadyNs"]) / 1e6
    errors = []
    if cached != hit or apc_cached != hit:
        errors.append(f"cached_tokens:{cached}/{apc_cached}")
    if decision["action"] not in ("fallback", "load") or restored["startToken"] != 0:
        errors.append("not_a_full_external_load")
    if decision["tier"] != tier or restored["restoredTokens"] != hit:
        errors.append(f"tier:{decision['tier']}")
    if (tier == "l1") != ("l1ReadyNs" not in settled):
        errors.append("staging")
    return {
        "phase": phase,
        "status": "rejected" if errors else "accepted",
        "rejection_reason": ",".join(errors),
        "observed_at_utc": _utc(),
        "request_id": response,
        "tier": decision["tier"] or tier,
        "transfer_path": decision["transferPath"] or "unknown",
        "adapter": decision["l2Adapters"] or "none",
        "layout": decision["layout"] or "unknown",
        "load_class": decision["loadClass"] or "unknown",
        "hit_tokens": hit,
        "l2_bytes": decision["candidateL2Bytes"],
        "restore_bytes": decision["candidateRestoreBytes"],
        "external_ttft_ms": external_ttft,
        "apc_ttft_ms": apc_ttft,
        "lookup_to_plan_ms": lookup_ms,
        "staging_ms": staging_ms,
        "retrieval_ms": external_ttft - apc_ttft - lookup_ms,
        "mp_transfer_ms": (restored["mpCompletionNs"] - restored["submitNs"]) / 1e6
        if restored["mpCompletionNs"] is not None
        else None,
    }


def _plan(args: Namespace, chunk: int) -> list[tuple[str, str, int]]:
    """Return (tier, phase, hit tokens): the grid, and a holdout in each gap."""
    grid = sorted({int(value) for value in args.hit_tokens.split(",")})
    tiers = args.tiers.split(",")
    if len(grid) < 2 or grid[0] < chunk or any(hit % chunk for hit in grid):
        raise ValueError(f"--hit-tokens needs two or more multiples of {chunk}")
    if not set(tiers) <= set(TIERS) or ("mixed" in tiers and "l2" not in tiers):
        raise ValueError(f"--tiers must be from {TIERS}; mixed also needs l2")
    middles = [
        (low + high) // (2 * chunk) * chunk
        for low, high in zip(grid, grid[1:], strict=False)
    ]
    holdouts = sorted(set(middles) - set(grid))
    if not holdouts:
        raise ValueError("--hit-tokens is too dense to hold a point out")
    plan = []
    for tier in tiers:
        if tier != "mixed":
            plan += [(tier, "train", hit) for hit in grid]
        # A mixed hit stages half of the prefix, which must stay in range.
        plan += [
            (tier, "holdout", hit)
            for hit in holdouts
            if tier != "mixed" or hit // chunk // 2 * chunk >= grid[0]
        ]
    return plan


def _collect(args: Namespace) -> int:
    collector = Collector(args)
    plan = _plan(args, collector.chunk)
    run = {
        "schema_version": SCHEMA_VERSION,
        "data_kind": "measured",
        "runtime": {**collector.runtime, "chunk_size": collector.chunk},
        "started_at_utc": _utc(),
        "iterations": args.iterations,
    }
    samples: list[dict] = []
    # Lets the caller find and remove the cache objects this run stored.
    seeds: list[dict] = []
    try:
        salts: dict[int, str] = {}
        for tier, phase, hit in plan:
            # One seed per prefix length: every tier reuses it through L2.
            if hit not in salts or tier == "l1":
                salts[hit] = uuid4().hex
                seeds.append({"salt": salts[hit], "tokens": hit})
                before = collector.settle()
                collector.complete([42] * hit + [43], salts[hit])
                collector.settle(before + hit // collector.chunk)
            for index in range(args.warmup + args.iterations):
                name = "warmup" if index < args.warmup else phase
                samples.append(_sample(collector, tier, hit, salts[hit], name, index))
            kept = [s for s in samples[-args.iterations :] if s["status"] == "accepted"]
            costs = sorted(s["retrieval_ms"] for s in kept)
            middle = f"{costs[len(costs) // 2]:.1f} ms" if costs else "no valid sample"
            print(f"{tier:5} {phase:7} hit={hit:5} {middle}", flush=True)
        run["capture_complete"] = True
    finally:
        run.setdefault("capture_complete", False)
        run["finished_at_utc"] = _utc()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(
                {**run, "seeds": seeds, "samples": samples}, indent=2, allow_nan=False
            )
            + "\n",
            encoding="utf-8",
        )
    rejected = [s for s in samples if s["status"] == "rejected"]
    if rejected:
        reasons = sorted({s["rejection_reason"] for s in rejected})
        print(f"{len(rejected)} samples rejected: {reasons}", file=sys.stderr)
    return 0


def main() -> int:
    """Capture retrieval samples for build_cost_profile.py --retrieval."""
    parser = ArgumentParser(
        description=__doc__.split("\n", 1)[0] if __doc__ else None,
        epilog="Dedicated servers only: this resets vLLM's cache and clears L1. "
        "vLLM needs VLLM_SERVER_DEV_MODE=1; LMCache needs --cost-aware-kv-reuse.",
    )
    parser.add_argument("--vllm-url", default="http://127.0.0.1:8000")
    parser.add_argument("--mp-url", default="http://127.0.0.1:8080")
    parser.add_argument("--hit-tokens", default="64,512,1024,2048")
    parser.add_argument("--tiers", default="l1,l2,mixed")
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--iterations", type=int, default=8)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.warmup < 0 or args.iterations < 1:
            raise ValueError("warmup must be nonnegative and iterations positive")
        return _collect(args)
    except (OSError, ValueError, KeyError) as exc:
        print(f"Retrieval capture failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
