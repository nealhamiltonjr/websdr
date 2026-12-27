"""REST endpoints for user settings and the in-app debugger.

Endpoints:
    GET  /api/settings                    → return current user settings
    PUT  /api/settings                    → partial update (deep-merge per section)
    POST /api/settings/reset              → reset to defaults
    GET  /api/debug/logs                  → recent log entries (filterable)
    GET  /api/debug/errors                → recent warnings+errors
    GET  /api/debug/stats                 → counts by level + buffer stats
    POST /api/debug/clear                 → drop all entries
    GET  /api/debug/export                → download all entries as JSON
    POST /api/debug/client-events         → batched browser events (flight recorder)

The settings module persists to $XDG_CONFIG_HOME/openwebrx-plus/user-settings.toml
(or ~/.config/openwebrx-plus/user-settings.toml). See config/user_settings.py.

The debug module reads from the in-process ring buffer populated by the
structlog capture processor. See observability/debug_log.py.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import structlog
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from ..config.calibration import get_calibration_service
from ..config.user_settings import (
    SavedRemote,
    get_user_settings_service,
)
from ..observability import get_debug_log_buffer

log = structlog.get_logger(__name__)


# --- Pydantic models for the settings endpoints ---


class DisplaySettingsPatch(BaseModel):
    theme: str | None = None
    waterfall_colormap: str | None = None
    spectrum_show_peak_hold: bool | None = None
    spectrum_averaging: str | None = None
    spectrum_decay_alpha: float | None = None
    freq_display_unit: str | None = None
    show_passband_overlay: bool | None = None


class AudioSettingsPatch(BaseModel):
    master_volume: float | None = None
    connection_profile: str | None = None
    preferred_output_device: str | None = None
    default_squelch_db: float | None = None
    force_mono: bool | None = None


class DSPSettingsPatch(BaseModel):
    default_dsp_mode: str | None = None
    default_agc_enabled: bool | None = None
    default_low_cut_hz: int | None = None
    default_high_cut_hz: int | None = None
    default_notch_enabled: bool | None = None
    default_notch_freq_hz: float | None = None
    default_notch_q: float | None = None
    default_noise_blanker_enabled: bool | None = None
    default_noise_blanker_threshold: float | None = None


class SourcesSettingsPatch(BaseModel):
    default_source_type: str | None = None
    default_sample_rate: int | None = None
    default_center_freq: int | None = None


class DecoderSettingsPatch(BaseModel):
    auto_attach_adsb: bool | None = None
    auto_attach_ais: bool | None = None
    auto_attach_dump978: bool | None = None


class DebugSettingsPatch(BaseModel):
    log_capture_enabled: bool | None = None
    log_ring_capacity: int | None = None
    error_ring_capacity: int | None = None
    capture_async_exceptions: bool | None = None
    capture_unhandled_exceptions: bool | None = None


class UserSettingsPatch(BaseModel):
    """Body for PUT /api/settings. All sections optional — only present
    sections are mutated. Within a section, only present fields change."""

    display: DisplaySettingsPatch | None = None
    audio: AudioSettingsPatch | None = None
    dsp: DSPSettingsPatch | None = None
    sources: SourcesSettingsPatch | None = None
    decoders: DecoderSettingsPatch | None = None
    debug: DebugSettingsPatch | None = None


class CalibrationUpdate(BaseModel):
    """Body for PUT /api/calibration/{source_type}."""

    offset_db: float = Field(ge=-200.0, le=200.0)
    measured: bool = False
    note: str = ""


class ClientDebugEvent(BaseModel):
    """One browser-originated flight-recorder event."""

    level: str = "info"
    component: str = "web"
    message: str
    fields: dict[str, Any] | None = None


class ClientDebugBatch(BaseModel):
    """Batch posted by the browser debug beacon."""

    events: list[ClientDebugEvent] = Field(default_factory=list, max_length=50)


def register_settings_and_debug_routes(app: FastAPI) -> None:
    """Wire the settings + debug endpoints onto a FastAPI app."""

    # --- Settings -------------------------------------------------------------

    @app.get("/api/settings")
    async def get_settings() -> dict[str, Any]:
        """Return the current user settings (with the file's effective values,
        not just defaults — useful for the Settings panel to display)."""
        service = get_user_settings_service()
        return service.snapshot()

    @app.put("/api/settings")
    async def update_settings(patch: UserSettingsPatch) -> dict[str, Any]:
        """Partial-update user settings. Only sections present in the body are
        mutated; sections omitted are preserved as-is. Within a section,
        only present fields change.

        Validation: pydantic will reject invalid enum values with a 422.
        Range constraints (e.g. master_volume between 0 and 1) also
        surface as 422 with a clear message.
        """
        service = get_user_settings_service()
        # Convert the patch model to a dict that drops None values per section.
        patch_dict: dict[str, dict[str, Any]] = {}
        for section_name, section_patch in patch.model_dump(exclude_none=True).items():
            if isinstance(section_patch, dict):
                patch_dict[section_name] = section_patch
        if not patch_dict:
            # Empty patch — return current settings unchanged.
            return service.snapshot()
        try:
            updated = await service.update(patch_dict)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        log.info(
            "user settings updated",
            sections=list(patch_dict.keys()),
        )
        return updated.model_dump()

    @app.post("/api/settings/reset")
    async def reset_settings() -> dict[str, Any]:
        """Reset user settings to defaults and persist."""
        service = get_user_settings_service()
        await service.reset()
        log.info("user settings reset to defaults")
        return service.snapshot()

    # --- Saved remote receivers (slice-155) ----------------------------------

    @app.get("/api/remotes")
    async def list_remotes() -> dict[str, Any]:
        """Saved remote receivers, most-recently-used first."""
        service = get_user_settings_service()
        return {
            "remotes": [r.model_dump() for r in service.list_remotes()]
        }

    @app.post("/api/remotes")
    async def save_remote(entry: SavedRemote) -> dict[str, Any]:
        """Upsert a saved remote (dedupes on type+endpoint; password
        kwargs are stripped server-side before persistence)."""
        service = get_user_settings_service()
        saved = await service.upsert_remote(entry)
        return saved.model_dump()

    @app.delete("/api/remotes/{remote_id}", status_code=204)
    async def delete_remote(remote_id: str) -> None:
        service = get_user_settings_service()
        if not await service.delete_remote(remote_id):
            raise HTTPException(status_code=404, detail="saved remote not found")

    # --- Calibration ----------------------------------------------------------

    @app.get("/api/calibration")
    async def get_calibration() -> dict[str, Any]:
        """All level-calibration profiles (measured ones convert dBFS→dBm)."""
        service = get_calibration_service()
        return {
            "profiles": [p.to_dict() for p in service.all_profiles()],
            "path": str(service.path),
        }

    @app.put("/api/calibration/{source_type}")
    async def update_calibration(source_type: str, body: CalibrationUpdate) -> dict[str, Any]:
        """Create/update the calibration profile for a source type."""
        service = get_calibration_service()
        try:
            profile = await service.update(
                source_type, body.offset_db, body.measured, body.note
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        log.info("calibration updated", source_type=source_type, offset_db=body.offset_db)
        return profile.to_dict()

    # --- Debug ----------------------------------------------------------------

    @app.get("/api/debug/logs")
    async def get_debug_logs(
        level: str | None = Query(
            None, description="Filter by level (debug/info/warning/error/critical)."
        ),
        logger: str | None = Query(
            None, description="Filter by substring in logger name."
        ),
        message: str | None = Query(
            None, description="Filter by substring in message text."
        ),
        limit: int = Query(
            200, ge=1, le=2000, description="Maximum entries to return."
        ),
        offset: int = Query(0, ge=0, description="Skip the first N entries."),
    ) -> dict[str, Any]:
        """Return recent log entries, newest-first, filterable.

        The buffer is in-process and bounded (default 1000 entries). If
        you need more, bump ``log_ring_capacity`` in the user settings
        and the buffer will resize on next process start.
        """
        buf = get_debug_log_buffer()
        entries = await buf.get_entries(
            level=level,
            logger_substr=logger,
            message_substr=message,
            limit=limit,
            offset=offset,
        )
        stats = await buf.get_stats()
        return {
            "entries": [e.to_dict() for e in entries],
            "count": len(entries),
            "stats": stats,
            "filters": {
                "level": level,
                "logger": logger,
                "message": message,
                "limit": limit,
                "offset": offset,
            },
        }

    @app.get("/api/debug/errors")
    async def get_debug_errors(
        limit: int = Query(100, ge=1, le=1000),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        """Return warnings+errors, newest-first. Used by the Debugger panel's
        error-only view."""
        buf = get_debug_log_buffer()
        entries = await buf.get_errors(limit=limit, offset=offset)
        stats = await buf.get_stats()
        return {
            "entries": [e.to_dict() for e in entries],
            "count": len(entries),
            "stats": stats,
        }

    @app.get("/api/debug/stats")
    async def get_debug_stats() -> dict[str, Any]:
        """Return counts by level + buffer capacities. Useful for a small
        dashboard widget in the Debugger panel."""
        buf = get_debug_log_buffer()
        return await buf.get_stats()

    @app.post("/api/debug/clear")
    async def clear_debug_logs() -> dict[str, str]:
        """Drop all entries from the ring buffer."""
        buf = get_debug_log_buffer()
        await buf.clear()
        log.info("debug log buffer cleared")
        return {"status": "cleared"}

    @app.post("/api/debug/client-events")
    async def post_client_debug_events(batch: ClientDebugBatch) -> dict[str, int]:
        """Accept a batch of browser events into the flight recorder.

        The beacon (apps/web/src/lib/debugBeacon.ts) posts JS errors,
        worker/WebGL failures and console errors so they are queryable via
        GET /api/debug/logs?logger=client alongside server logs — no
        screenshots needed to diagnose client-side failures. Events are
        untrusted: sanitized/capped in DebugLogRingBuffer.add_client_event.
        """
        buf = get_debug_log_buffer()
        for event in batch.events:
            buf.add_client_event(event.level, event.component, event.message, event.fields)
        return {"accepted": len(batch.events)}

    # --- Debug audio tap (slice-126) ------------------------------------
    # Records exactly the PCM the server sends a browser for one
    # receiver, for pop/crackle forensics (compare tap vs IQ-side
    # analysis to isolate server vs browser-scheduling artifacts).

    @app.post("/api/debug/audio-tap/{receiver_id}/start")
    async def start_audio_tap(receiver_id: str) -> dict[str, Any]:
        from ..config import Settings as _Settings
        from ..sessions import get_session

        session = get_session(receiver_id)
        if session is None:
            raise HTTPException(status_code=404, detail=f"receiver not found: {receiver_id}")
        path = session.start_audio_tap(_Settings().recordings_dir)
        return {"receiver_id": receiver_id, "path": str(path), "recording": True}

    @app.post("/api/debug/audio-tap/{receiver_id}/stop")
    async def stop_audio_tap(receiver_id: str) -> dict[str, Any]:
        from ..sessions import get_session

        session = get_session(receiver_id)
        if session is None:
            raise HTTPException(status_code=404, detail=f"receiver not found: {receiver_id}")
        return {"receiver_id": receiver_id, **session.stop_audio_tap()}

    @app.get("/api/debug/station-check")
    async def station_check() -> dict[str, Any]:
        """Server-side checklist (slice-136, borrowed from sdroxide's
        station-check page pattern): recordings persistence, auth
        posture, link server, corpus/model presence, registries."""
        from datetime import UTC, datetime
        from pathlib import Path as _P

        from ..ai_teacher import AITeacherService, load_dataset_records
        from ..config import Settings as _Settings
        from ..config.auth import get_auth_service
        from ..plugins.registry import decoder_registry
        from ..sessions import list_sessions
        from ..sources.base import SourceRegistry

        settings = _Settings()
        recordings = _P(settings.recordings_dir)
        checks: list[dict[str, Any]] = []

        def add(cid: str, label: str, status: str, detail: str, hint: str = "") -> None:
            checks.append(
                {"id": cid, "label": label, "status": status, "detail": detail, "hint": hint}
            )

        add("server", "Server", "ok", f"up (tier={settings.tier})")
        if recordings.is_absolute():
            add("recordings_path", "Recordings path", "ok", str(recordings))
        else:
            add(
                "recordings_path",
                "Recordings path",
                "warn",
                f"relative path ({recordings}) — resolves under the workdir",
                "Set OPENWEBRX_RECORDINGS_DIR to the volume path (slice-118)",
            )
        def _probe_writable() -> None:
            recordings.mkdir(parents=True, exist_ok=True)
            probe = recordings / ".station-check-probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)

        try:
            await asyncio.to_thread(_probe_writable)
            add("recordings_writable", "Recordings writable", "ok", str(recordings))
        except OSError as exc:
            add("recordings_writable", "Recordings writable", "fail", str(exc))

        auth = get_auth_service()
        if auth.auth_enabled():
            add("auth", "Authentication", "ok", "enabled (token/passkey enforced)")
        else:
            add(
                "auth",
                "Authentication",
                "warn",
                "disabled — trusted-LAN mode",
                "Mint the first admin token in Settings → Access (docs/AUTH.md)",
            )

        link_server = getattr(app.state, "link_server", None)
        if settings.link.enabled and link_server is not None:
            add(
                "link_server",
                "OWRX-Link server",
                "ok",
                f"port {settings.link.port}, {len(link_server.clients_snapshot())} client(s)",
            )
        else:
            add("link_server", "OWRX-Link server", "info", "disabled")

        teacher = AITeacherService(settings)
        examples = len(load_dataset_records(teacher.dataset_path()))
        add(
            "teacher_dataset",
            "Teacher dataset",
            "ok" if examples else "warn",
            f"{examples} examples at {teacher.dataset_path()}",
            "" if examples else "Run scripts/generate_teacher_dataset.py",
        )
        model_path = recordings / "student-model.json"
        add(
            "student_model",
            "Student model",
            "ok" if model_path.exists() else "warn",
            str(model_path),
            "" if model_path.exists() else "Run scripts/train_student.py",
        )

        decoders = decoder_registry.manifests()
        add(
            "decoders",
            "Decoder plugins",
            "ok" if len(decoders) >= 18 else "warn",
            f"{len(decoders)} registered",
        )
        add(
            "sources",
            "Source backends",
            "ok",
            f"{len(SourceRegistry.all_manifests())} registered",
        )

        sessions = list_sessions()
        streaming = 0
        for s in sessions:
            try:
                if s.connection_status().get("state") == "streaming":
                    streaming += 1
            except Exception:  # noqa: BLE001 — status is advisory
                continue
        add(
            "sessions",
            "Receiver sessions",
            "ok" if sessions else "info",
            f"{len(sessions)} total, {streaming} streaming",
        )

        from ..sessions.receiver_session import _default_fixture_path

        fixture = _default_fixture_path(settings)
        add(
            "default_fixture",
            "Default IQ fixture",
            "ok" if fixture.exists() else "warn",
            str(fixture),
            "" if fixture.exists() else "Regenerate with scripts/generate_iq_fixtures.py",
        )
        add("clock", "Server clock", "info", datetime.now(UTC).isoformat())
        return {"checks": checks, "generated_at": datetime.now(UTC).isoformat()}

    @app.get("/api/debug/export")
    async def export_debug_logs() -> PlainTextResponse:
        """Export all captured log entries as newline-delimited JSON.

        Format: one JSON object per line, ordered newest-first (matches
        the in-buffer order). Suitable for piping into ``jq`` or loading
        into another log analysis tool.
        """
        buf = get_debug_log_buffer()
        entries = await buf.get_entries(limit=10_000, offset=0)
        lines = [json.dumps(e.to_dict()) for e in entries]
        body = "\n".join(lines)
        return PlainTextResponse(
            content=body,
            media_type="application/x-ndjson",
            headers={"Content-Disposition": "attachment; filename=openwebrx-plus-logs.ndjson"},
        )


__all__ = ["register_settings_and_debug_routes", "UserSettingsPatch"]
