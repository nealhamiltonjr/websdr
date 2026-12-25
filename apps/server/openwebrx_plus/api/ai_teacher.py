"""AI-teacher routes (slice-90): status + analyze over the LLM teacher.

Kept in its own module like auth routes. Analyze is a mutation, so
the auth middleware already requires the operator role for it
(listener tokens get 403); status is a GET (listener). Unavailable
teacher configurations surface as honest 503s with the actionable
message from the service.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from ..ai_teacher import AITeacherService, TeacherUnavailable
from ..config import Settings


class TeacherAnalyzeRequest(BaseModel):
    """Body for POST /api/ai/teacher/analyze."""

    text: str = Field(min_length=1, max_length=20_000)
    instruction: str = Field(default="", max_length=500)
    receiver_id: str = ""
    mode: str = ""
    freq_hz: int | None = None
    decoder: str = ""


def register_ai_routes(
    app: FastAPI,
    settings: Settings,
    service: AITeacherService | None = None,
) -> AITeacherService:
    """Attach teacher endpoints; returns the service (tests inject fakes)."""
    teacher = service if service is not None else AITeacherService(settings)
    app.state.ai_teacher = teacher

    @app.get("/api/ai/teacher/status")
    async def teacher_status() -> dict[str, Any]:
        return teacher.status()

    @app.post("/api/ai/teacher/analyze", status_code=201)
    async def teacher_analyze(req: TeacherAnalyzeRequest) -> dict[str, Any]:
        context: dict[str, Any] = {
            "receiver_id": req.receiver_id,
            "mode": req.mode,
            "freq_hz": req.freq_hz,
            "decoder": req.decoder,
        }
        try:
            result = await teacher.analyze(
                text=req.text,
                instruction=req.instruction,
                context=context,
            )
        except TeacherUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return {
            "teacher_text": result.text,
            "model": result.model,
            "latency_ms": result.latency_ms,
            "example_id": result.example_id,
            "recorded": result.recorded,
        }

    return teacher


__all__ = ["TeacherAnalyzeRequest", "register_ai_routes"]
