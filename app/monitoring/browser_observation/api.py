"""Authenticated localhost HTTP endpoint for the Chrome extension."""

from __future__ import annotations

import hmac
import ipaddress

from fastapi import APIRouter, Header, HTTPException, Request, status

from app.monitoring.browser_observation.config import BrowserObservationConfig
from app.monitoring.browser_observation.models import BrowserTabSnapshot
from app.monitoring.browser_observation.observer import BrowserObserver


def authorize_extension_request(
    request: Request,
    authorization: str | None,
    config: BrowserObservationConfig,
) -> None:
    """Reject requests that do not come from this authorized loopback client."""

    client_host = request.client.host if request.client is not None else ""
    try:
        is_loopback = ipaddress.ip_address(client_host).is_loopback
    except ValueError:
        is_loopback = False
    if not is_loopback:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Loopback clients only.")
    if not config.is_configured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Browser observation is not configured.",
        )
    if request.headers.get("origin") != config.allowed_origin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Unauthorized extension origin.")
    scheme, _, supplied_token = (authorization or "").partition(" ")
    if scheme.casefold() != "bearer" or not hmac.compare_digest(
        supplied_token, config.auth_token
    ):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid extension token.")


def create_browser_router(
    observer: BrowserObserver,
    config: BrowserObservationConfig,
) -> APIRouter:
    router = APIRouter(prefix="/api/browser-observation", tags=["browser-observation"])

    @router.post("/events", status_code=status.HTTP_202_ACCEPTED)
    def receive_browser_snapshot(
        snapshot: BrowserTabSnapshot,
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> dict[str, object]:
        authorize_extension_request(request, authorization, config)

        events = observer.handle_snapshot(snapshot)
        return {"accepted": True, "events_generated": len(events)}

    return router


__all__ = ["authorize_extension_request", "create_browser_router"]
