# SPDX-License-Identifier: Apache-2.0
"""Aggregate validated prefill measurements into a versioned offline profile."""

# Standard
from argparse import ArgumentParser
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import median, quantiles, stdev
import hashlib
import json
import os
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

# First Party
from lmcache.v1.distributed.cost_aware.profile import (  # noqa: E402
    ENGINE_SCOPE,
    GRID_COMPUTED_CACHED,
    MAX_HOLDOUT_RELATIVE_ERROR,
    PREFILL_SCOPE,
    PREFILL_SOURCE,
    SCHEMA_VERSION,
    STAGING_SCOPE,
    Cell,
    RetrievalPath,
    TriangleRegion,
    finite_cost,
    holdout_error,
    interpolation_regions,
    model_identity,
    parse_utc,
    retrieval_costs,
    retrieval_path,
    runtime_fingerprint,
    triangle_regions,
    valid_cell,
)

RUN_FIELDS = (
    "schema_version",
    "data_kind",
    "run_id",
    "runtime",
    "fingerprint",
    "started_at_utc",
    "finished_at_utc",
    "train_cells",
    "holdout_cells",
)


def _cells(values: list) -> set[Cell]:
    cells = set()
    for p, a in values:
        if not valid_cell(p, a) or (p, a) in cells:
            raise ValueError("invalid or duplicate target cell")
        cells.add((p, a))
    return cells


def _samples(
    dataset: dict, phase: str, expected: set[Cell], ids: set[str], root: Path
) -> dict[Cell, list[float]]:
    grouped: dict[Cell, list[float]] = defaultdict(list)
    start = parse_utc(dataset["started_at_utc"])
    finish = parse_utc(dataset["finished_at_utc"])
    for row in dataset["samples"]:
        request_id = row["request_id"]
        if not isinstance(request_id, str) or not request_id or request_id in ids:
            raise ValueError("missing or duplicate request ID across capture datasets")
        ids.add(request_id)
        if not start <= parse_utc(row["observed_at_utc"]) <= finish:
            raise ValueError("sample timestamp outside capture interval")
        if phase == "train" and row["phase"] == "warmup":
            continue
        if row["phase"] != phase or row["status"] not in ("accepted", "rejected"):
            raise ValueError("invalid sample phase or status")
        cell = (row["target_prompt_tokens"], row["target_cached_prefix_tokens"])
        if not valid_cell(*cell) or cell not in expected:
            raise ValueError("sample cell outside the declared grid")
        if row["status"] == "rejected":
            continue
        p, a = row["prompt_tokens"], row["cached_prefix_tokens"]
        elapsed = row["prefill_ms"]
        evidence = row["evidence"]
        if (
            not valid_cell(p, a)
            or (p, a) != cell
            or type(row["computed_tokens"]) is not int
            or row["computed_tokens"] != p - a
            or not finite_cost(elapsed)
            or not finite_cost(row["client_ttft_ms"])
            or not isinstance(evidence, str)
            or not evidence
        ):
            raise ValueError("invalid prefill sample")
        if dataset["data_kind"] == "measured":
            evidence_path = (root / evidence).resolve()
            if not evidence_path.is_relative_to(root) or not evidence_path.is_file():
                raise ValueError("measured sample is missing its SSE evidence")
        grouped[cell].append(elapsed)
    return grouped


def _summarize(cell: Cell, values: list[float]) -> dict:
    percentiles = (
        quantiles(values, n=100, method="inclusive")
        if len(values) > 1
        else (values * 99)
    )
    return {
        "prompt_tokens": cell[0],
        "cached_prefix_tokens": cell[1],
        "elapsed_ms": median(values),
        "count": len(values),
        "stdev_ms": stdev(values) if len(values) > 1 else 0,
        "p50_ms": percentiles[49],
        "p95_ms": percentiles[94],
        "p99_ms": percentiles[98],
        "source": PREFILL_SOURCE,
        "scope": PREFILL_SCOPE,
    }


def _path_fields(path: RetrievalPath) -> dict:
    return {
        "tier": path.tier,
        "transfer_path": path.transfer_path,
        "adapter": path.adapter,
        "layout": path.layout,
        "load_class": path.load_class,
    }


def _retrieval(data: dict, runtime: dict) -> tuple[list[dict], list[dict], list[dict]]:
    """Return curve rows, passing holdouts and every holdout result.

    Mixed-tier hits run the same stages as L2 hits with fewer staged bytes, so
    they reuse the L2 curve once their own holdout confirms it. A path whose
    holdout fails is left out, and its candidates keep the default plan.
    """
    if (
        data["schema_version"] != SCHEMA_VERSION
        or data["data_kind"] not in ("fixture", "measured")
        or data["capture_complete"] is not True
        or model_identity(data["runtime"]["model"]) != model_identity(runtime["model"])
        or data["runtime"]["vllm_version"] != runtime["vllm_version"]
    ):
        raise ValueError("retrieval capture does not match the prefill run")
    if parse_utc(data["finished_at_utc"]) > datetime.now(timezone.utc):
        raise ValueError("retrieval observations are in the future")
    groups: dict[tuple[RetrievalPath, str, int, int], list[dict]] = defaultdict(list)
    for sample in data["samples"]:
        if sample["status"] != "accepted" or sample["phase"] == "warmup":
            continue
        if not finite_cost(sample["staging_ms"]) or not finite_cost(
            abs(sample["retrieval_ms"])
        ):
            raise ValueError("invalid retrieval sample")
        key = (
            retrieval_path(sample),
            sample["phase"],
            sample["l2_bytes"],
            sample["restore_bytes"],
        )
        groups[key].append(sample)

    rows: list[dict] = []
    for (path, phase, l2_bytes, restore_bytes), samples in sorted(
        groups.items(), key=lambda item: str(item[0])
    ):
        if phase != "train":
            continue
        # TTFT noise can push a small stage below zero; a cost cannot be.
        engine = max(0.0, median(s["retrieval_ms"] - s["staging_ms"] for s in samples))
        stages = [(ENGINE_SCOPE, restore_bytes, engine)]
        if path.tier != "l1":
            staging = median(s["staging_ms"] for s in samples)
            stages.append((STAGING_SCOPE, l2_bytes, staging))
        for scope, size, elapsed in stages:
            rows.append(
                {
                    **_path_fields(path),
                    "scope": scope,
                    "source": "paired_client_ttft_and_mp_telemetry",
                    "byte_bucket": size,
                    "elapsed_ms": elapsed,
                    "overlap_ms": 0.0,
                    "count": len(samples),
                }
            )
    rows += [{**row, "tier": "mixed"} for row in rows if row["tier"] == "l2"]

    costs = retrieval_costs(rows)
    results = []
    for (path, phase, l2_bytes, restore_bytes), samples in groups.items():
        if phase != "holdout":
            continue
        observed = max(0.0, median(s["retrieval_ms"] for s in samples))
        predicted = costs.lookup(path, l2_bytes, restore_bytes)
        error = None if predicted is None else holdout_error(sum(predicted), observed)
        results.append(
            {
                **_path_fields(path),
                "l2_bytes": l2_bytes,
                "restore_bytes": restore_bytes,
                "observed_ms": observed,
                "predicted_ms": None if predicted is None else sum(predicted),
                "relative_error": error,
                "max_relative_error": MAX_HOLDOUT_RELATIVE_ERROR,
                "count": len(samples),
                "passed": error is not None and error <= MAX_HOLDOUT_RELATIVE_ERROR,
            }
        )
    verdicts: dict[RetrievalPath, list[bool]] = defaultdict(list)
    for result in results:
        verdicts[retrieval_path(result)].append(result["passed"])
    approved = {path for path, passed in verdicts.items() if all(passed)}
    return (
        [row for row in rows if retrieval_path(row) in approved],
        [row for row in results if retrieval_path(row) in approved],
        results,
    )


def _write_json(path: Path, content: dict) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(content, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    temporary.replace(path)


def _build(
    raw: Path,
    holdout: Path,
    valid_until: str,
    output: Path,
    retrieval: Path | None = None,
) -> int:
    raw_bytes = raw.read_bytes()
    holdout_bytes = holdout.read_bytes()
    train, validation = json.loads(raw_bytes), json.loads(holdout_bytes)
    runtime = train["runtime"]
    if (
        any(train[k] != validation[k] for k in RUN_FIELDS)
        or train.get("grid") != validation.get("grid")
        or type(train["schema_version"]) is not int
        or train["schema_version"] != SCHEMA_VERSION
        or train["data_kind"] not in ("fixture", "measured")
        or not isinstance(train["run_id"], str)
        or not train["run_id"]
        or runtime["external_kv_transfer"] is not False
        or runtime["apc_enabled"] is not True
        or runtime["vllm_version"] != "0.29.0"
        or runtime_fingerprint(runtime) != train["fingerprint"]
    ):
        raise ValueError("raw and holdout must describe the same APC-only run")
    start = parse_utc(train["started_at_utc"])
    finish = parse_utc(train["finished_at_utc"])
    expiry = parse_utc(valid_until)
    now = datetime.now(timezone.utc)
    if not start <= finish <= now < expiry:
        raise ValueError("invalid capture time or validity end")
    if train["data_kind"] == "measured" and (
        train.get("capture_complete") is not True
        or validation.get("capture_complete") is not True
    ):
        raise ValueError("measured run did not finish")
    expected_train, expected_holdout = (
        _cells(train["train_cells"]),
        _cells(train["holdout_cells"]),
    )
    if expected_train & expected_holdout or not expected_train:
        raise ValueError("train cells must be nonempty and separate from holdout")
    if not runtime["block_size"] or any(
        a % runtime["block_size"] for _, a in expected_train | expected_holdout
    ):
        raise ValueError("APC cells must align to the runtime block size")
    ids: set[str] = set()
    training = _samples(train, "train", expected_train, ids, raw.resolve().parent)
    held = _samples(
        validation, "holdout", expected_holdout, ids, holdout.resolve().parent
    )
    cells = {cell: median(values) for cell, values in training.items()}
    approved = []
    results = []
    regions = (
        triangle_regions(set(cells))
        if train.get("grid") == GRID_COMPUTED_CACHED
        else interpolation_regions(set(cells))
    )
    for region in regions:
        for point in sorted(held):
            p, a = point
            if not region.strictly_contains(p, a):
                continue
            actual = median(held[point])
            predicted = region.interpolate(cells, p, a)
            error = holdout_error(predicted, actual)
            shape = (
                {"corners": region.corners}
                if isinstance(region, TriangleRegion)
                else {
                    "prompt_tokens": region.prompts,
                    "cached_prefix_tokens": region.prefixes,
                }
            )
            row = {
                **shape,
                "holdout": point,
                "holdout_count": len(held[point]),
                "holdout_elapsed_ms": actual,
                "predicted_elapsed_ms": predicted,
                "relative_error": error,
                "max_relative_error": MAX_HOLDOUT_RELATIVE_ERROR,
            }
            results.append(row)
            if error <= MAX_HOLDOUT_RELATIVE_ERROR:
                approved.append(row)
            # The collector designates one interior holdout per region.
            break
    missing_train = sorted(expected_train - training.keys())
    missing_holdout = sorted(expected_holdout - held.keys())
    covered = not missing_train and not missing_holdout and bool(approved)
    rows: list[dict] = []
    checks: list[dict] = []
    retrieval_results: list[dict] = []
    if retrieval is not None:
        retrieval_bytes = retrieval.read_bytes()
        rows, checks, retrieval_results = _retrieval(
            json.loads(retrieval_bytes), runtime
        )
        covered = covered and bool(rows)
    eligible = covered and bool(rows)
    output.mkdir(parents=True, exist_ok=True)
    _write_json(
        output / "validation.json",
        {
            "schema_version": SCHEMA_VERSION,
            "data_kind": train["data_kind"],
            "run_id": train["run_id"],
            "status": "valid" if covered else "insufficient_coverage",
            "missing_train_cells": missing_train,
            "missing_holdout_cells": missing_holdout,
            "holdout_results": results,
            "prefill_cell_count": len(training),
            "validated_region_count": len(approved),
            "retrieval_results": retrieval_results,
            "enforce_eligible": eligible,
            "enforce_reason": None if eligible else "missing_retrieval_coverage",
        },
    )
    if not covered:
        return 2
    inputs = {
        "raw": {
            "path": str(raw.resolve()),
            "sha256": hashlib.sha256(raw_bytes).hexdigest(),
        },
        "holdout": {
            "path": str(holdout.resolve()),
            "sha256": hashlib.sha256(holdout_bytes).hexdigest(),
        },
    }
    if retrieval is not None:
        inputs["retrieval"] = {
            "path": str(retrieval.resolve()),
            "sha256": hashlib.sha256(retrieval_bytes).hexdigest(),
        }
    identity = {
        "schema_version": SCHEMA_VERSION,
        "inputs": inputs,
        "valid_until_utc": expiry.isoformat(),
    }
    _write_json(
        output / "profile.json",
        {
            "manifest": {
                **identity,
                **{
                    k: train[k]
                    for k in RUN_FIELDS
                    if k not in ("train_cells", "holdout_cells")
                },
                "profile_id": runtime_fingerprint(identity),
                "aggregation": "median",
                "duration_unit": "ms",
                "size_unit": "bytes",
            },
            "prefill": [_summarize(cell, training[cell]) for cell in sorted(training)],
            "interpolation": approved,
            "retrieval": rows,
            "retrieval_holdout": checks,
            "enforce_eligible": eligible,
        },
    )
    return 0


def main() -> int:
    """Build the profile and return an exit status for the validation result."""
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, required=True)
    parser.add_argument("--holdout", type=Path, required=True)
    parser.add_argument(
        "--retrieval",
        type=Path,
        help="Capture from profile_retrieval.py. Without it every hit falls back.",
    )
    parser.add_argument("--valid-until-utc", required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        lock_path = args.output_dir / ".build.lock"
        lock = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(lock)
        try:
            if (args.output_dir / "profile.json").exists():
                raise ValueError(
                    "output already contains a profile; choose a new directory"
                )
            return _build(
                args.raw,
                args.holdout,
                args.valid_until_utc,
                args.output_dir,
                args.retrieval,
            )
        finally:
            lock_path.unlink()
    except (OSError, KeyError, TypeError, ValueError, OverflowError) as exc:
        print(f"Profile build failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
