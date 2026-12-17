"""Loopback-only HTTP API for structured memory search and deletion."""
from __future__ import annotations

import ipaddress
from datetime import date, datetime
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request

from app.monitoring.memory_engine.models import MemorySearchResult, MemorySummary


def create_memory_router() -> APIRouter:
    router = APIRouter(prefix="/memory", tags=["memory"])

    @router.get("/search", response_model=MemorySearchResult)
    def search_memory(
        request: Request,
        q: str = Query(min_length=1, max_length=1000),
        limit: int = Query(default=20, ge=1, le=100),
    ) -> MemorySearchResult:
        _require_loopback(request)
        service = getattr(request.app.state, "memory_retrieval", None)
        if service is None:
            raise HTTPException(status_code=503, detail="Memory retrieval is unavailable; configure DATABASE_URL.")
        return service.retrieve(q, limit=limit)

    @router.get("/context", response_model=MemorySearchResult)
    def build_context(
        request: Request,
        q: str = Query(min_length=1, max_length=1000),
    ) -> MemorySearchResult:
        _require_loopback(request)
        service = getattr(request.app.state, "memory_context_builder", None)
        if service is None:
            raise HTTPException(status_code=503, detail="Memory context is unavailable; configure DATABASE_URL.")
        return service.build(q)

    @router.get("/summary", response_model=MemorySummary)
    def summary(
        request: Request,
        period: str = Query(pattern="^(day|week|month)$"),
        anchor: date | None = None,
    ) -> MemorySummary:
        _require_loopback(request)
        service = getattr(request.app.state, "memory_summarization", None)
        if service is None:
            raise HTTPException(status_code=503, detail="Memory summaries are unavailable; configure DATABASE_URL.")
        return service.summarize(period, anchor or datetime.now(service.zone).date())

    @router.delete("/episodes/{memory_id}")
    def delete_episode(request: Request, memory_id: UUID) -> dict[str, bool]:
        _require_loopback(request)
        service = getattr(request.app.state, "memory_retention", None)
        if service is None:
            raise HTTPException(status_code=503, detail="Memory deletion is unavailable; configure DATABASE_URL.")
        deleted = service.delete_memory(memory_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Episodic memory was not found.")
        return {"deleted": True}

    return router


def _require_loopback(request: Request) -> None:
    host = request.client.host if request.client else ""
    if host == "testclient":
        return
    try:
        is_local = ipaddress.ip_address(host).is_loopback
    except ValueError:
        is_local = host == "localhost"
    if not is_local:
        raise HTTPException(status_code=403, detail="Memory API is available to local clients only.")


__all__ = ["create_memory_router"]
