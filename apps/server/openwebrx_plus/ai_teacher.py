"""LLM teacher service (slice-90) — the learning-loop's teacher half.

An operator (or a decoder pipeline) submits text — a weak-signal
decode, a log note, a transcript fragment — with context (receiver,
mode, frequency, decoder). The service asks a configured
OpenAI-compatible chat model to review/complete it, and appends the
exchange to a local JSONL dataset: those (context, text, teacher)
triples are the labeled corpus a future local student model (the
denoiser/decoder-assist roadmap) trains on, progressively reducing
dependence on the remote teacher.

Honesty rules (AGENTS.md): every unavailable path raises
``TeacherUnavailable`` with an actionable message and surfaces as
HTTP 503 — never a fabricated answer. The API key comes from the
environment variable named in settings, never from config files.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import structlog

from .config import AISettings, Settings

log = structlog.get_logger(__name__)

_SYSTEM_PROMPT = (
    "You are an expert amateur-radio operator and signals analyst "
    "acting as a teacher for a local SDR application. You will be "
    "given context (receiver, mode, frequency, decoder) and a piece "
    "of text — often a weak-signal decode or log note. Review it for "
    "errors, suggest corrections or completions, and follow the "
    "instruction if one is given. Be concise and specific; if you "
    "are unsure, say so rather than inventing content."
)


class TeacherUnavailable(Exception):
    """The teacher cannot be consulted (disabled, unconfigured, down).

    Carries an operator-actionable message; REST maps it to 503.
    """


@dataclass(frozen=True)
class TeacherResult:
    text: str
    model: str
    latency_ms: float
    example_id: str
    recorded: bool


class AITeacherService:
    """OpenAI-compatible chat client + JSONL example dataset."""

    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._transport = transport

    # -- configuration --------------------------------------------------

    @property
    def _ai(self) -> AISettings:
        return self._settings.ai

    @property
    def configured(self) -> bool:
        return bool(self._ai.teacher_enabled and self._ai.teacher_model)

    def _api_key(self) -> str | None:
        env_name = self._ai.teacher_api_key_env or ""
        if not env_name:
            return None
        return os.environ.get(env_name) or None

    def dataset_path(self) -> Path:
        override = self._ai.teacher_dataset or ""
        if override:
            return Path(override)
        return Path(self._settings.recordings_dir) / "ai-teacher-dataset.jsonl"

    def example_count(self) -> int:
        path = self.dataset_path()
        try:
            with path.open("rb") as fh:
                return sum(1 for _ in fh)
        except (OSError, ValueError):
            return 0

    def status(self) -> dict[str, Any]:
        stats = dataset_stats(load_dataset_records(self.dataset_path()))
        return {
            "enabled": bool(self._ai.teacher_enabled),
            "configured": self.configured,
            "base_url": self._ai.teacher_base_url,
            "model": self._ai.teacher_model,
            "api_key_configured": self._api_key() is not None,
            "dataset_path": str(self.dataset_path()),
            "examples": stats["examples"],
            "dataset": stats,
        }

    # -- the actual teacher call -----------------------------------------

    async def analyze(
        self,
        *,
        text: str,
        instruction: str = "",
        context: dict[str, Any] | None = None,
    ) -> TeacherResult:
        ai = self._ai
        if not ai.teacher_enabled:
            raise TeacherUnavailable(
                "AI teacher is disabled — set ai.teacher_enabled "
                "(env OPENWEBRX_AI__TEACHER_ENABLED=1)"
            )
        if not ai.teacher_model:
            raise TeacherUnavailable(
                "AI teacher has no model configured — set "
                "ai.teacher_model (env OPENWEBRX_AI__TEACHER_MODEL)"
            )
        payload_context = {k: v for k, v in (context or {}).items() if v not in (None, "")}
        user_content = json.dumps(
            {
                "context": payload_context,
                "instruction": instruction or "Review and improve this text.",
                "text": text,
            },
            indent=2,
        )
        body = {
            "model": ai.teacher_model,
            "temperature": 0.2,
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": user_content},
            ],
        }
        headers = {"Content-Type": "application/json"}
        api_key = self._api_key()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        url = f"{str(ai.teacher_base_url).rstrip('/')}/chat/completions"
        started = time.monotonic()
        try:
            async with httpx.AsyncClient(
                transport=self._transport,
                timeout=float(ai.teacher_timeout_s),
            ) as client:
                response = await client.post(url, json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise TeacherUnavailable(
                f"teacher request to {url} failed ({type(exc).__name__}: {exc}) — "
                "check ai.teacher_base_url and that the provider is reachable"
            ) from exc
        latency_ms = round((time.monotonic() - started) * 1000, 1)
        if response.status_code != 200:
            snippet = response.text[:200].replace("\n", " ")
            raise TeacherUnavailable(f"teacher returned HTTP {response.status_code}: {snippet}")
        try:
            data = response.json()
            content = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise TeacherUnavailable("malformed teacher response (no choices[0].message.content)") from exc
        if not isinstance(content, str) or not content.strip():
            raise TeacherUnavailable("malformed teacher response (empty content)")

        example_id = uuid.uuid4().hex[:12]
        recorded = self._append_example(
            {
                "id": example_id,
                "ts": datetime.now(UTC).isoformat(),
                "context": payload_context,
                "instruction": instruction,
                "text": text,
                "teacher": content,
                "model": ai.teacher_model,
                "latency_ms": latency_ms,
            }
        )
        return TeacherResult(
            text=content,
            model=str(ai.teacher_model),
            latency_ms=latency_ms,
            example_id=example_id,
            recorded=recorded,
        )

    def _append_example(self, record: dict[str, Any]) -> bool:
        path = self.dataset_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            return True
        except OSError as exc:
            log.warning("ai teacher: dataset append failed", path=str(path), error=str(exc))
            return False


# --- Dataset analytics + student-export helpers (slice-94) ------------------
# The JSONL dataset is the teacher loop's accumulated corpus. These pure
# helpers back the status endpoint's stats and the offline
# scripts/build_teacher_dataset.py export (dedupe -> train.jsonl).


def load_dataset_records(path: Path) -> list[dict[str, Any]]:
    """Read the JSONL dataset; malformed lines are skipped, never fatal."""
    records: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return records
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            records.append(parsed)
    return records


def dataset_stats(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts by decoder/mode/context plus mean teacher latency."""
    by_decoder: dict[str, int] = {}
    by_mode: dict[str, int] = {}
    latencies: list[float] = []
    for rec in records:
        ctx = rec.get("context") or {}
        if not isinstance(ctx, dict):
            ctx = {}
        decoder = str(ctx.get("decoder") or "(none)")
        mode = str(ctx.get("mode") or "(none)")
        by_decoder[decoder] = by_decoder.get(decoder, 0) + 1
        by_mode[mode] = by_mode.get(mode, 0) + 1
        lat = rec.get("latency_ms")
        if isinstance(lat, (int, float)):
            latencies.append(float(lat))
    return {
        "examples": len(records),
        "by_decoder": dict(sorted(by_decoder.items())),
        "by_mode": dict(sorted(by_mode.items())),
        "avg_latency_ms": round(sum(latencies) / len(latencies), 1) if latencies else None,
    }


def dedupe_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop records with empty text/teacher and exact (text, context) dupes.

    Order is preserved (first occurrence wins); callers sort by ts if
    they need chronology.
    """
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for rec in records:
        text = str(rec.get("text") or "").strip()
        teacher = str(rec.get("teacher") or "").strip()
        if not text or not teacher:
            continue
        key = json.dumps([text, rec.get("context") or {}], sort_keys=True, ensure_ascii=False)
        if key in seen:
            continue
        seen.add(key)
        out.append(rec)
    return out
