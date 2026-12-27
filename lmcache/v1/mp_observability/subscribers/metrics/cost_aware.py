# SPDX-License-Identifier: Apache-2.0
"""Bounded MP cost-aware event history and aggregate metrics."""

# Standard
from collections import deque
from itertools import islice
from threading import Lock
from typing import TypedDict
from uuid import UUID, uuid4

# Third Party
from opentelemetry import metrics

# First Party
from lmcache.v1.mp_observability.event import Event, EventType
from lmcache.v1.mp_observability.event_bus import (
    EventBus,
    EventCallback,
    EventSubscriber,
)

_FIELDS = {
    EventType.COST_AWARE_DECISION: (
        "prefetchRequestId",
        "externalRequestId",
        "startToken",
        "endToken",
        "lookupStartedNs",
        "planReadyNs",
        "probeStartedNs",
        "decisionNs",
        "action",
        "reason",
        "marginMs",
        "profileId",
        "avoidedPrefillMs",
        "incrementalRetrievalMs",
        "recomputePrefillMs",
        "remainingPrefillMs",
        "stagingMs",
        "engineLoadMs",
        "foundTokens",
        "selectedTokens",
        "tier",
        "l2Adapters",
        "candidateL2Bytes",
        "candidateRestoreBytes",
        "layout",
        "transferPath",
        "loadClass",
    ),
    EventType.COST_AWARE_SETTLED: (
        "prefetchRequestId",
        "outcome",
        "payloadLogicalBytes",
        "stagingStartedNs",
        "l1ReadyNs",
    ),
    EventType.COST_AWARE_PUBLICATION: (
        "prefetchRequestId",
        "publishedTokens",
        "boundaryToken",
        "l2Tokens",
    ),
}


class TelemetryEvent(TypedDict):
    """Versioned event returned by the internal MP endpoint."""

    schemaVersion: int
    mpRunId: str
    sequence: int
    timestamp: float
    type: str
    payload: dict[str, str | float | int | None]


class TelemetryPage(TypedDict):
    """Replay bounded by the requested limit."""

    schemaVersion: int
    mpRunId: str
    events: list[TelemetryEvent]
    nextCursor: str
    gap: bool
    droppedCount: int


class CostAwareSubscriber(EventSubscriber):
    """Record allowlisted decision data on the EventBus drain thread."""

    def __init__(self, bus: EventBus, *, capacity: int = 4096) -> None:
        self._bus = bus
        self._run_id = str(uuid4())
        self._events: deque[TelemetryEvent] = deque(maxlen=capacity)
        self._sequence = 0
        self._evicted = 0
        self._lock = Lock()
        meter = metrics.get_meter("lmcache.cost_aware")
        self._attempts = meter.create_counter("lmcache_mp.cost_aware_attempts")
        self._outcomes = meter.create_counter("lmcache_mp.cost_aware_outcomes")
        self._tokens = meter.create_counter("lmcache_mp.cost_aware_prefix_tokens")
        self._dropped = meter.create_counter("lmcache_mp.cost_aware_telemetry_dropped")
        self._lookup = meter.create_histogram(
            "lmcache_mp.cost_aware_lookup_to_plan", unit="s"
        )
        self._probe = meter.create_histogram("lmcache_mp.cost_aware_probe", unit="s")
        self._decision = meter.create_histogram(
            "lmcache_mp.cost_aware_decision_overhead", unit="s"
        )
        self._staging = meter.create_histogram(
            "lmcache_mp.cost_aware_l2_load_to_l1_ready", unit="s"
        )
        self._restore = meter.create_histogram(
            "lmcache_mp.cost_aware_gpu_restore_mp", unit="s"
        )

    def get_subscriptions(self) -> dict[EventType, EventCallback]:
        """Subscribe to the allowlisted cost-aware event types."""
        return {
            **dict.fromkeys(_FIELDS, self._record),
            EventType.MP_RETRIEVE_END: self._record_transfer,
        }

    def read(self, cursor: str, limit: int) -> TelemetryPage:
        """Read up to limit events after a run-scoped cursor.

        An expired or replaced run resumes at the oldest retained event.
        Raises ValueError for malformed cursors.
        """
        run_id, sequence = self._run_id, 0
        if cursor:
            run_id, sep, position = cursor.partition(":")
            if not sep or not position.isascii() or not position.isdecimal():
                raise ValueError("Invalid telemetry cursor")
            UUID(run_id)
            sequence = int(position)
        with self._lock:
            oldest = self._sequence - len(self._events)
            dropped = self._bus.dropped_events_count()
            # The shared bus cannot attribute ingress drops to a specific event.
            gap = bool(dropped) or run_id != self._run_id
            if run_id != self._run_id or not oldest <= sequence <= self._sequence:
                gap = True
                sequence = oldest
            offset = sequence - oldest
            events = list(islice(self._events, offset, offset + limit))
            return {
                "schemaVersion": 1,
                "mpRunId": self._run_id,
                "events": events,
                "nextCursor": f"{self._run_id}:{sequence + len(events)}",
                "gap": gap,
                "droppedCount": self._evicted + dropped,
            }

    def _record(self, event: Event) -> None:
        data = event.metadata
        payload = {
            name: data[name] for name in _FIELDS[event.event_type] if name in data
        }
        payload["lookupAttemptId"] = str(data["prefetchRequestId"])
        if event.event_type is EventType.COST_AWARE_DECISION:
            self._attempts.add(
                1, {"disposition": data["action"], "reason": data["reason"]}
            )
            self._lookup.record((data["planReadyNs"] - data["lookupStartedNs"]) / 1e9)
            if data["probeStartedNs"] is not None:
                self._probe.record((data["planReadyNs"] - data["probeStartedNs"]) / 1e9)
            self._decision.record(data["decisionNs"] / 1e9)
            self._tokens.add(data["foundTokens"], {"stage": "found"})
            self._tokens.add(data["selectedTokens"], {"stage": "selected"})
        elif event.event_type is EventType.COST_AWARE_SETTLED:
            self._outcomes.add(1, {"outcome": data["outcome"]})
            if "l1ReadyNs" in data:
                self._staging.record(
                    (data["l1ReadyNs"] - data["stagingStartedNs"]) / 1e9
                )
        else:
            self._tokens.add(data["publishedTokens"], {"stage": "published"})
        self._append(event, payload)

    def _record_transfer(self, event: Event) -> None:
        data = event.metadata
        if "cost_aware_submit_ns" not in data:
            return
        submit = data["cost_aware_submit_ns"]
        completed = data.get("cost_aware_completed_ns")
        attempt = data.get("cost_aware_attempt")
        if completed is not None and completed >= submit and data["num_tokens"] > 0:
            self._restore.record((completed - submit) / 1e9)
        self._append(
            event,
            {
                "transferKey": data["transfer_key"],
                "startToken": data["start_token"],
                "endToken": data["end_token"],
                "kvRank": data.get("kv_rank"),
                "device": data["device"],
                "logicalBytes": data["total_bytes"],
                "restoredTokens": data["num_tokens"],
                "submitNs": submit,
                "mpCompletionNs": completed,
                "lookupAttemptId": str(attempt) if attempt is not None else None,
                "attribution": "AVAILABLE" if attempt is not None else "UNVERIFIED",
                "engineReady": "UNVERIFIED",
            },
        )

    def _append(
        self, event: Event, payload: dict[str, str | float | int | None]
    ) -> None:
        with self._lock:
            self._sequence += 1
            evicted = len(self._events) == self._events.maxlen
            self._evicted += evicted
            self._events.append(
                {
                    "schemaVersion": 1,
                    "mpRunId": self._run_id,
                    "sequence": self._sequence,
                    "timestamp": event.timestamp,
                    "type": event.event_type.value,
                    "payload": payload,
                }
            )
        if evicted:
            self._dropped.add(1, {"reason": "history_capacity"})
