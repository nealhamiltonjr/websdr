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
from ..student_model import StudentModel, edit_distance


class StudentCorrectRequest(BaseModel):
    """Body for POST /api/ai/student/correct (slice-117)."""

    text: str = Field(min_length=1, max_length=2000)
    snr_db: float | None = None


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

    # --- Local student corrector (slice-117) ------------------------------
    # Model artifact: <recordings_dir>/student-model.json, produced by
    # scripts/train_student.py. Loaded lazily, cached by mtime.
    import json as _json
    from pathlib import Path as _Path

    _student_path = _Path(settings.recordings_dir) / "student-model.json"
    _student_cache: dict[str, Any] = {"mtime": None, "model": None}

    def _load_student() -> StudentModel:
        try:
            mtime = _student_path.stat().st_mtime
        except OSError:
            raise HTTPException(
                status_code=503,
                detail=(
                    f"student model not found at {_student_path} — train one with "
                    "scripts/train_student.py (see datasets/README.md)"
                ),
            ) from None
        if _student_cache["model"] is None or _student_cache["mtime"] != mtime:
            try:
                data = _json.loads(_student_path.read_text(encoding="utf-8"))
                _student_cache["model"] = StudentModel.from_dict(data)
            except (OSError, ValueError, KeyError) as exc:
                raise HTTPException(
                    status_code=503, detail=f"student model unreadable: {exc}"
                ) from exc
            _student_cache["mtime"] = mtime
        cached = _student_cache["model"]
        assert isinstance(cached, StudentModel)
        return cached

    @app.post("/api/ai/student/correct")
    async def student_correct(req: StudentCorrectRequest) -> dict[str, Any]:
        model = _load_student()
        # SNR gate (slice-117): above the gate the decoder output is
        # usually already exact; correcting there only adds risk.
        gated = (
            model.snr_gate is not None
            and req.snr_db is not None
            and req.snr_db >= model.snr_gate
        )
        corrected = req.text if gated else model.correct(req.text)
        return {
            "input": req.text,
            "corrected": corrected,
            "changed": corrected != req.text,
            "edit_distance": edit_distance(req.text, corrected),
            "gated": gated,
        }

    return teacher


__all__ = ["StudentCorrectRequest", "TeacherAnalyzeRequest", "register_ai_routes"]
