# SPDX-License-Identifier: Apache-2.0
"""Load a read-only offline cost profile."""

# Standard
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import MappingProxyType
import hashlib
import json
import math
import re
import sys

SCHEMA_VERSION = 1
PREFILL_SCOPE = "first_scheduled_to_first_output_token"
PREFILL_SOURCE = "vllm_sse_verified_by_histogram"
MAX_HOLDOUT_RELATIVE_ERROR = 0.5
Cell = tuple[int, int]


def runtime_fingerprint(runtime: Mapping[str, object]) -> str:
    """Return the SHA-256 of the canonical JSON runtime configuration."""
    payload = json.dumps(
        runtime, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def parse_utc(value: str) -> datetime:
    """Parse a timezone-aware UTC ISO timestamp or raise ValueError."""
    if not isinstance(value, str):
        raise ValueError("expected an ISO UTC timestamp")
    parsed = datetime.fromisoformat(
        value[:-1] + "+00:00" if value.endswith("Z") else value
    )
    if parsed.utcoffset() != timezone.utc.utcoffset(None):
        raise ValueError("timestamp must include a UTC offset")
    return parsed


def valid_cell(prompt: object, cached: object) -> bool:
    """Check token coordinates for a prefill with at least one computed token."""
    return type(prompt) is int and type(cached) is int and 0 <= cached < prompt


def finite_cost(value: object) -> bool:
    """Return whether a JSON value represents a finite, nonnegative cost."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and 0 <= value <= sys.float_info.max
    )


@dataclass(frozen=True)
class InterpolationRegion:
    """A rectangle in measured prompt and cached prefix token coordinates."""

    prompts: Cell
    prefixes: Cell

    def contains(self, prompt: int, cached: int) -> bool:
        """Return whether the coordinate lies inside or on the region boundary."""
        p0, p1 = self.prompts
        a0, a1 = self.prefixes
        return p0 <= prompt <= p1 and a0 <= cached <= a1

    def interpolate(
        self, cells: Mapping[Cell, float], prompt: int, cached: int
    ) -> float:
        """Interpolate a coordinate already checked to be inside the region."""
        p0, p1 = self.prompts
        a0, a1 = self.prefixes
        x = (prompt - p0) / (p1 - p0)
        y = (cached - a0) / (a1 - a0)
        return math.fsum(
            (
                (1 - x) * (1 - y) * cells[p0, a0],
                (1 - x) * y * cells[p0, a1],
                x * (1 - y) * cells[p1, a0],
                x * y * cells[p1, a1],
            )
        )


def interpolation_regions(cells: set[Cell]) -> tuple[InterpolationRegion, ...]:
    """Return adjacent rectangles with all four corners in the given cells."""
    by_prompt: dict[int, set[int]] = {}
    for prompt, cached in cells:
        by_prompt.setdefault(prompt, set()).add(cached)
    prompts = sorted(by_prompt)
    regions = []
    for low, high in zip(prompts, prompts[1:], strict=False):
        prefixes = sorted(by_prompt[low] & by_prompt[high])
        for left, right in zip(prefixes, prefixes[1:], strict=False):
            regions.append(InterpolationRegion((low, high), (left, right)))
    return tuple(regions)


@dataclass(frozen=True)
class PrefillLookupResult:
    """A prefill elapsed estimate in milliseconds or a fallback reason."""

    elapsed_ms: float | None
    reason: str | None


@dataclass(frozen=True)
class ProfileSnapshot:
    """An immutable snapshot for a single runtime fingerprint."""

    profile_id: str
    enforce_eligible: bool
    fingerprint: str
    data_kind: str
    collected_at_utc: datetime
    valid_until_utc: datetime
    _cells: Mapping[Cell, float]
    _regions: tuple[InterpolationRegion, ...]

    def prefill(
        self, prompt_tokens: int, cached_prefix_tokens: int
    ) -> PrefillLookupResult:
        """Return a measured or validated interpolated value, or missing_signal."""
        if not valid_cell(prompt_tokens, cached_prefix_tokens):
            return PrefillLookupResult(None, "missing_signal")
        cell = (prompt_tokens, cached_prefix_tokens)
        if cell in self._cells:
            return PrefillLookupResult(self._cells[cell], None)
        for region in self._regions:
            if region.contains(*cell):
                return PrefillLookupResult(region.interpolate(self._cells, *cell), None)
        return PrefillLookupResult(None, "missing_signal")


@dataclass(frozen=True)
class ProfileLoadResult:
    """A profile snapshot or a bounded fallback reason."""

    snapshot: ProfileSnapshot | None
    reason: str | None


def load_profile(
    path: str | Path, *, fingerprint: str, now_utc: datetime | None = None
) -> ProfileLoadResult:
    """Load a compatible, unexpired profile for the supplied runtime fingerprint.

    Missing or malformed files and incompatible configuration return
    `profile_incompatible`. Expiry is exclusive and returns `profile_expired`.
    `now_utc` defaults to the current UTC time.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        manifest = data["manifest"]
        if (
            type(manifest["schema_version"]) is not int
            or manifest["schema_version"] != SCHEMA_VERSION
            or manifest["data_kind"] not in ("fixture", "measured")
            or manifest["fingerprint"] != fingerprint
            or runtime_fingerprint(manifest["runtime"]) != fingerprint
            or manifest["aggregation"] != "median"
            or manifest["runtime"]["external_kv_transfer"] is not False
            or manifest["runtime"]["apc_enabled"] is not True
        ):
            raise ValueError("incompatible manifest")
        for field in ("profile_id", "run_id"):
            if not isinstance(manifest[field], str) or not manifest[field]:
                raise ValueError(f"missing {field}")
        for name in ("raw", "holdout"):
            artifact = manifest["inputs"][name]
            if (
                not isinstance(artifact["path"], str)
                or not artifact["path"]
                or not re.fullmatch(r"[0-9a-f]{64}", artifact["sha256"])
            ):
                raise ValueError("invalid input provenance")
        start = parse_utc(manifest["started_at_utc"])
        finish = parse_utc(manifest["finished_at_utc"])
        expiry = parse_utc(manifest["valid_until_utc"])
        current = now_utc if now_utc is not None else datetime.now(timezone.utc)
        if (
            not start <= finish < expiry
            or current.utcoffset() != timezone.utc.utcoffset(None)
        ):
            raise ValueError("invalid profile validity interval")
        if current >= expiry:
            return ProfileLoadResult(None, "profile_expired")
        if current < finish:
            raise ValueError("profile observations are in the future")
        snapshot = _read_snapshot(data, collected_at=finish, valid_until=expiry)
    except (OSError, KeyError, TypeError, ValueError, OverflowError):
        return ProfileLoadResult(None, "profile_incompatible")
    return ProfileLoadResult(snapshot, None)


def _read_snapshot(
    data: dict, *, collected_at: datetime, valid_until: datetime
) -> ProfileSnapshot:
    cells: dict[Cell, float] = {}
    for row in data["prefill"]:
        p, a = row["prompt_tokens"], row["cached_prefix_tokens"]
        elapsed = row["elapsed_ms"]
        if (
            not valid_cell(p, a)
            or (p, a) in cells
            or not all(
                finite_cost(row[k])
                for k in (
                    "elapsed_ms",
                    "stdev_ms",
                    "p50_ms",
                    "p95_ms",
                    "p99_ms",
                )
            )
            or not elapsed == row["p50_ms"] <= row["p95_ms"] <= row["p99_ms"]
            or type(row["count"]) is not int
            or row["count"] < 1
            or row["scope"] != PREFILL_SCOPE
            or row["source"] != PREFILL_SOURCE
        ):
            raise ValueError("invalid prefill cell")
        cells[p, a] = elapsed
    if not cells or not isinstance(data["interpolation"], list):
        raise ValueError("missing prefill cells or interpolation metadata")
    regions = []
    candidates = interpolation_regions(set(cells))
    for row in data["interpolation"]:
        prompts = tuple(row["prompt_tokens"])
        prefixes = tuple(row["cached_prefix_tokens"])
        region = InterpolationRegion(prompts, prefixes)
        p, a = row["holdout"]
        observed = row["holdout_elapsed_ms"]
        if (
            region not in candidates
            or region in regions
            or not valid_cell(p, a)
            or not (prompts[0] < p < prompts[1] and prefixes[0] < a < prefixes[1])
            or type(row["holdout_count"]) is not int
            or row["holdout_count"] < 1
            or not finite_cost(observed)
            or not finite_cost(row["relative_error"])
            or row["max_relative_error"] != MAX_HOLDOUT_RELATIVE_ERROR
        ):
            raise ValueError("invalid interpolation region")
        expected = region.interpolate(cells, p, a)
        error = abs(expected - observed) / observed if observed else abs(expected)
        if error > MAX_HOLDOUT_RELATIVE_ERROR or not math.isclose(
            error, row["relative_error"]
        ):
            raise ValueError("holdout does not validate the region")
        regions.append(region)
    if not isinstance(data["retrieval"], list) or data["enforce_eligible"] is not False:
        raise ValueError("invalid phase 2 retrieval status")
    for row in data["retrieval"]:
        if (
            not all(
                isinstance(row[k], str) and row[k]
                for k in (
                    "transfer_path",
                    "tier",
                    "adapter",
                    "layout",
                    "load_class",
                    "source",
                    "scope",
                )
            )
            or type(row["byte_bucket"]) is not int
            or row["byte_bucket"] < 1
            or not finite_cost(row["elapsed_ms"])
            or not finite_cost(row["overlap_ms"])
        ):
            raise ValueError("invalid retrieval cell")
    manifest = data["manifest"]
    return ProfileSnapshot(
        profile_id=manifest["profile_id"],
        enforce_eligible=False,
        fingerprint=manifest["fingerprint"],
        data_kind=manifest["data_kind"],
        collected_at_utc=collected_at,
        valid_until_utc=valid_until,
        _cells=MappingProxyType(cells),
        _regions=tuple(regions),
    )
