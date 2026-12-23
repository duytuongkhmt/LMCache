# SPDX-License-Identifier: Apache-2.0
# Third Party
from fastapi.testclient import TestClient
import pytest

# First Party
from lmcache.v1.mp_observability.event import Event, EventType
from lmcache.v1.mp_observability.event_bus import EventBus
from lmcache.v1.mp_observability.subscribers.metrics.cost_aware import (
    CostAwareSubscriber,
)
from lmcache.v1.multiprocess.http_server import app


def test_cost_aware_telemetry_unavailable_without_subscriber() -> None:
    """The registered route reports unavailable when observability is off."""
    response = TestClient(app).get("/telemetry/cost-aware/events")
    assert response.status_code == 503


def test_cost_aware_telemetry_bounded_replay(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replay detects old cursors and excludes input and cache identifiers."""
    bus = EventBus()
    subscriber = CostAwareSubscriber(bus, capacity=2)
    bus.register_subscriber(subscriber)
    monkeypatch.setattr(app.state, "cost_aware_subscriber", subscriber, raising=False)
    client = TestClient(app)
    url = "/telemetry/cost-aware/events"
    initial = client.get(url).json()
    for attempt in range(3):
        bus.publish(
            Event(
                EventType.COST_AWARE_PUBLICATION,
                metadata={
                    "prefetchRequestId": attempt,
                    "publishedTokens": 16,
                    "token_ids": [10, 20],
                    "cache_key": "private",
                },
            )
        )
    bus.stop()
    first = client.get(url, params={"cursor": initial["nextCursor"], "limit": 1}).json()
    assert first["gap"] is True
    assert first["droppedCount"] == 1
    assert [event["sequence"] for event in first["events"]] == [2]
    assert first["events"][0]["payload"] == {
        "prefetchRequestId": 1,
        "lookupAttemptId": "1",
        "publishedTokens": 16,
    }
    next_page = client.get(url, params={"cursor": first["nextCursor"]}).json()
    assert next_page["gap"] is False
    assert [event["sequence"] for event in next_page["events"]] == [3]
    assert client.get(url, params={"cursor": "bad"}).status_code == 400
    other_run = "00000000-0000-0000-0000-000000000000:1"
    assert client.get(url, params={"cursor": other_run}).json()["gap"] is True
