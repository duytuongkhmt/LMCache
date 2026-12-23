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
    MAX_HOLDOUT_RELATIVE_ERROR,
    PREFILL_SCOPE,
    PREFILL_SOURCE,
    SCHEMA_VERSION,
    Cell,
    finite_cost,
    interpolation_regions,
    parse_utc,
    runtime_fingerprint,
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


def _write_json(path: Path, content: dict) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(content, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    temporary.replace(path)


def _build(raw: Path, holdout: Path, valid_until: str, output: Path) -> int:
    raw_bytes = raw.read_bytes()
    holdout_bytes = holdout.read_bytes()
    train, validation = json.loads(raw_bytes), json.loads(holdout_bytes)
    runtime = train["runtime"]
    if (
        any(train[k] != validation[k] for k in RUN_FIELDS)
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
    for region in interpolation_regions(set(cells)):
        for point in sorted(held):
            p, a = point
            if not (
                region.prompts[0] < p < region.prompts[1]
                and region.prefixes[0] < a < region.prefixes[1]
            ):
                continue
            actual = median(held[point])
            predicted = region.interpolate(cells, p, a)
            error = abs(predicted - actual) / actual if actual else abs(predicted)
            row = {
                "prompt_tokens": region.prompts,
                "cached_prefix_tokens": region.prefixes,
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
            "enforce_eligible": False,
            "enforce_reason": "missing_retrieval_coverage",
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
            "retrieval": [],
            "enforce_eligible": False,
        },
    )
    return 0


def main() -> int:
    """Build the profile and return an exit status for the validation result."""
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, required=True)
    parser.add_argument("--holdout", type=Path, required=True)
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
            return _build(args.raw, args.holdout, args.valid_until_utc, args.output_dir)
        finally:
            lock_path.unlink()
    except (OSError, KeyError, TypeError, ValueError, OverflowError) as exc:
        print(f"Profile build failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
