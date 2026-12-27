# SPDX-License-Identifier: Apache-2.0
"""Read the cost-aware profile and re-measure its retrieval costs."""

# Standard
from urllib.parse import urlsplit

# Third Party
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, field_validator

# First Party
from lmcache.v1.multiprocess.cost_aware_refresh import (
    ProfileRefresher,
    RefreshUnavailable,
)

router = APIRouter()


class RefreshRequest(BaseModel):
    """Request body for ``POST /cost-aware/profile/refresh``."""

    model_config = ConfigDict(extra="forbid")

    vllm_url: str = "http://127.0.0.1:8000"

    @field_validator("vllm_url")
    @classmethod
    def _loopback(cls, value: str) -> str:
        # The measurement resets caches, so it only drives the local engine.
        url = urlsplit(value)
        if url.scheme != "http" or url.hostname not in ("127.0.0.1", "localhost"):
            raise ValueError("vllm_url must be an http loopback URL")
        return value


def _refresher(request: Request) -> ProfileRefresher:
    refresher = getattr(request.app.state, "cost_aware_refresher", None)
    if refresher is None:
        raise HTTPException(503, "Cost-aware profile management is unavailable")
    return refresher


@router.get("/cost-aware/profile")
def get_profile(request: Request) -> dict[str, object]:
    """Describe the profile in use and the last refresh.

    Responses:
        200: profile status, costs and refresh state. 503: cost-aware reuse is
            off or the HTTP API is not on loopback.
    """
    return _refresher(request).view()


@router.post("/cost-aware/profile/refresh", status_code=202)
def refresh_profile(request: Request, body: RefreshRequest) -> dict[str, object]:
    """Re-measure retrieval costs in the background and swap the profile in.

    Resets the vLLM prefix cache and clears L1 while it runs. vLLM needs
    ``VLLM_SERVER_DEV_MODE=1``.

    Responses:
        202: started; poll ``GET /cost-aware/profile``. 409: a reason code, such
            as ``already_running`` or ``profile_expired``. 503: unavailable.
    """
    refresher = _refresher(request)
    try:
        refresher.start(body.vllm_url)
    except RefreshUnavailable as error:
        raise HTTPException(409, str(error)) from error
    return refresher.view()
