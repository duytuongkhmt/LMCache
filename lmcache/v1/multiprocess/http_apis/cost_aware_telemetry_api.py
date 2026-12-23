# SPDX-License-Identifier: Apache-2.0
"""Internal HTTP replay for MP cost-aware telemetry."""

# Standard
from typing import Annotated

# Third Party
from fastapi import APIRouter, HTTPException, Query, Request

# First Party
from lmcache.v1.mp_observability.subscribers.metrics.cost_aware import (
    CostAwareSubscriber,
    TelemetryPage,
)

router = APIRouter()


@router.get("/telemetry/cost-aware/events")
def get_events(
    request: Request,
    cursor: Annotated[str, Query(max_length=64)] = "",
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> TelemetryPage:
    """Return a batch of matching MP events and its continuation cursor."""
    subscriber: CostAwareSubscriber | None = getattr(
        request.app.state, "cost_aware_subscriber", None
    )
    if subscriber is None:
        raise HTTPException(503, "Cost-aware telemetry is unavailable")
    try:
        return subscriber.read(cursor, limit)
    except ValueError as error:
        raise HTTPException(400, "Invalid telemetry cursor") from error
