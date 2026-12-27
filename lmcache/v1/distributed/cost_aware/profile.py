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
GRID_COMPUTED_CACHED = "computed_cached"
STAGING_SCOPE = "plan_ready_to_l1_ready"
ENGINE_SCOPE = "l1_ready_to_first_token_over_apc"
NO_ADAPTER = "none"
Cell = tuple[int, int]
_SNAPSHOT_PATH = re.compile(r"models--(.+?)--(.+)/snapshots/[^/]+/?$")


def model_identity(model: str) -> str:
    """Return the repository ID for a Hugging Face snapshot path, else `model`."""
    match = _SNAPSHOT_PATH.search(model.replace("\\", "/"))
    return "/".join(match.groups()) if match else model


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

    def strictly_contains(self, prompt: int, cached: int) -> bool:
        """Return whether the coordinate lies inside, away from every edge."""
        p0, p1 = self.prompts
        a0, a1 = self.prefixes
        return p0 < prompt < p1 and a0 < cached < a1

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
class TriangleRegion:
    """Three measured cells joined by a plane.

    Rectangles in (prompt, cached) cannot reach prompts whose cached prefix is
    nearly complete. Triangles over a (computed, cached) grid can, and an affine
    plane is the same in either coordinate system.
    """

    corners: tuple[Cell, Cell, Cell]

    def _weights(self, prompt: int, cached: int) -> tuple[float, float, float]:
        (p0, a0), (p1, a1), (p2, a2) = self.corners
        area = (p1 - p0) * (a2 - a0) - (p2 - p0) * (a1 - a0)
        u = ((prompt - p0) * (a2 - a0) - (p2 - p0) * (cached - a0)) / area
        v = ((p1 - p0) * (cached - a0) - (prompt - p0) * (a1 - a0)) / area
        return 1 - u - v, u, v

    def contains(self, prompt: int, cached: int) -> bool:
        """Return whether the coordinate lies inside or on the triangle."""
        return min(self._weights(prompt, cached)) >= -1e-9

    def strictly_contains(self, prompt: int, cached: int) -> bool:
        """Return whether the coordinate lies inside, away from every edge."""
        return min(self._weights(prompt, cached)) > 1e-9

    def interpolate(
        self, cells: Mapping[Cell, float], prompt: int, cached: int
    ) -> float:
        """Interpolate a coordinate already checked to be inside the region."""
        weights = self._weights(prompt, cached)
        return max(
            0.0,
            math.fsum(
                w * cells[corner]
                for w, corner in zip(weights, self.corners, strict=True)
            ),
        )


def triangle_regions(cells: set[Cell]) -> tuple[TriangleRegion, ...]:
    """Split a (computed, cached) grid of (prompt, cached) cells into triangles.

    A grid square whose far corner exceeds the context window still contributes
    the triangle formed by its three measured corners.
    """
    computed = sorted({p - a for p, a in cells})
    cached = sorted({a for _, a in cells})
    regions = []
    for n0, n1 in zip(computed, computed[1:], strict=False):
        for a0, a1 in zip(cached, cached[1:], strict=False):
            near, right = (n0 + a0, a0), (n1 + a0, a0)
            up, far = (n0 + a1, a1), (n1 + a1, a1)
            if {near, right, up} <= cells:
                regions.append(TriangleRegion((near, right, up)))
            if {right, up, far} <= cells:
                regions.append(TriangleRegion((right, up, far)))
    return tuple(regions)


@dataclass(frozen=True)
class RetrievalPath:
    """The identity a retrieval measurement is valid for."""

    tier: str
    transfer_path: str
    adapter: str
    layout: str
    load_class: str


@dataclass(frozen=True)
class RetrievalCosts:
    """Measured stage costs in ms by logical bytes, interpolated in range only."""

    stages: Mapping[tuple[RetrievalPath, str], tuple[tuple[int, float], ...]]

    def lookup(
        self, path: RetrievalPath, l2_bytes: int, restore_bytes: int
    ) -> tuple[float, float] | None:
        """Return (staging, engine-ready) costs, or None outside coverage."""
        staging = (
            self._stage(path, STAGING_SCOPE, l2_bytes) if path.tier != "l1" else 0.0
        )
        engine = self._stage(path, ENGINE_SCOPE, restore_bytes)
        return None if staging is None or engine is None else (staging, engine)

    def _stage(self, path: RetrievalPath, scope: str, size: int) -> float | None:
        points = self.stages.get((path, scope), ())
        for (b0, c0), (b1, c1) in zip(points, points[1:], strict=False):
            if b0 <= size <= b1:
                return c0 + (c1 - c0) * (size - b0) / (b1 - b0)
        return None


def retrieval_costs(rows: list[dict]) -> RetrievalCosts:
    """Build cost curves from profile rows. Raises ValueError when malformed."""
    stages: dict[tuple[RetrievalPath, str], dict[int, float]] = {}
    for row in rows:
        path = retrieval_path(row)
        size, elapsed = row["byte_bucket"], row["elapsed_ms"]
        if (
            row["scope"] not in (STAGING_SCOPE, ENGINE_SCOPE)
            or type(size) is not int
            or size < 1
            or not finite_cost(elapsed)
        ):
            raise ValueError("invalid retrieval cell")
        curve = stages.setdefault((path, row["scope"]), {})
        if size in curve:
            raise ValueError("duplicate retrieval cell")
        curve[size] = elapsed
    return RetrievalCosts(
        MappingProxyType({k: tuple(sorted(v.items())) for k, v in stages.items()})
    )


def retrieval_path(row: Mapping[str, object]) -> RetrievalPath:
    """Read the path identity from a row. Raises ValueError when incomplete."""
    values = [
        row[k] for k in ("tier", "transfer_path", "adapter", "layout", "load_class")
    ]
    if not all(isinstance(value, str) and value for value in values):
        raise ValueError("invalid retrieval path")
    return RetrievalPath(*(str(value) for value in values))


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
    _regions: tuple[InterpolationRegion | TriangleRegion, ...]
    model: str
    retrieval: RetrievalCosts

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
        for name in {"raw", "holdout", *manifest["inputs"]}:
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
    regions: list[InterpolationRegion | TriangleRegion] = []
    candidates = {*interpolation_regions(set(cells)), *triangle_regions(set(cells))}
    for row in data["interpolation"]:
        p, a = row["holdout"]
        region: InterpolationRegion | TriangleRegion
        if "corners" in row:
            c0, c1, c2 = (tuple(corner) for corner in row["corners"])
            region = TriangleRegion((c0, c1, c2))
        else:
            region = InterpolationRegion(
                tuple(row["prompt_tokens"]), tuple(row["cached_prefix_tokens"])
            )
        observed = row["holdout_elapsed_ms"]
        if (
            region not in candidates
            or region in regions
            or not valid_cell(p, a)
            or not region.strictly_contains(p, a)
            or type(row["holdout_count"]) is not int
            or row["holdout_count"] < 1
            or not finite_cost(observed)
            or not finite_cost(row["relative_error"])
            or row["max_relative_error"] != MAX_HOLDOUT_RELATIVE_ERROR
        ):
            raise ValueError("invalid interpolation region")
        expected = region.interpolate(cells, p, a)
        error = holdout_error(expected, observed)
        if error > MAX_HOLDOUT_RELATIVE_ERROR or not math.isclose(
            error, row["relative_error"]
        ):
            raise ValueError("holdout does not validate the region")
        regions.append(region)
    manifest = data["manifest"]
    return ProfileSnapshot(
        profile_id=manifest["profile_id"],
        enforce_eligible=data["enforce_eligible"],
        fingerprint=manifest["fingerprint"],
        data_kind=manifest["data_kind"],
        collected_at_utc=collected_at,
        valid_until_utc=valid_until,
        _cells=MappingProxyType(cells),
        _regions=tuple(regions),
        model=model_identity(manifest["runtime"]["model"]),
        retrieval=_read_retrieval(data),
    )


def _read_retrieval(data: dict) -> RetrievalCosts:
    """Return validated curves, or empty ones when the profile is prefill-only."""
    rows, eligible = data["retrieval"], data["enforce_eligible"]
    if not isinstance(rows, list) or type(eligible) is not bool:
        raise ValueError("invalid retrieval status")
    if not eligible:
        # Rows recorded without engine-ready evidence never drive a decision.
        return retrieval_costs([])
    costs = retrieval_costs(rows)
    validated = set()
    for row in data["retrieval_holdout"]:
        path = retrieval_path(row)
        observed = row["observed_ms"]
        predicted = costs.lookup(path, row["l2_bytes"], row["restore_bytes"])
        if (
            predicted is None
            or not finite_cost(observed)
            or holdout_error(sum(predicted), observed) > MAX_HOLDOUT_RELATIVE_ERROR
        ):
            raise ValueError("holdout does not validate the retrieval curve")
        validated.add(path)
    if not validated or validated != {path for path, _ in costs.stages}:
        raise ValueError("retrieval path without a holdout")
    return costs


def holdout_error(predicted: float, observed: float) -> float:
    """Return the relative error, or the absolute one for a zero observation."""
    error = abs(predicted - observed)
    return error / observed if observed else error
