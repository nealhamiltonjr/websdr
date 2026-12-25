"""REST API — FastAPI app factory.
Endpoints:
    GET  /                  → redirect to /app/ (the frontend)
    GET  /api/health        → liveness probe
    GET  /api/version       → version info
    GET  /api/sources       → list available Source manifests (ADR-004)
    GET  /api/hardware      → probe locally connected SDRs (slice-3)
    GET  /api/directory/kiwi     → public KiwiSDR receivers (ADR-006)
    GET  /api/directory/receiverbook → public OpenWebRX receivers (ADR-006)
    GET  /api/receivers     → list active ReceiverSessions
    POST /api/receivers     → spawn a new ReceiverSession (returns its id)
    DELETE /api/receivers/{receiver_id} → tear down a session

The frontend (apps/web) is served by Vite in dev, by a static file
mount in production. The REST API is for control; all streams go
over WebSocket (see ws.py).
"""

from __future__ import annotations

import time
from typing import Any

import structlog
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field, field_validator

from ..config import Settings
from ..plugins.base import (
    DecoderAlreadyAttached,
    DecoderAttachError,
    DecoderBinaryMissing,
)
from ..plugins.registry import decoder_registry
from ..sessions import (
    create_session,
    destroy_session,
    get_session,
    init_default_sessions,
    list_sessions,
)
from ..sessions.registry import VfoValidationError
from ..sources import SourceRegistry
from ..sources.directory import DirectoryUnavailable, directory_service
from ..sources.wideband import get_hub
from .ai_teacher import register_ai_routes
from .auth import AuthMiddleware, register_auth_routes
from .settings_debug import register_settings_and_debug_routes

log = structlog.get_logger(__name__)


def _list_fixtures() -> list[dict[str, Any]]:
    """Scan the baked IQ fixtures (sync — Path I/O stays out of the loop)."""
    import json as _json
    from pathlib import Path

    fixture_dir = Path(__file__).resolve().parents[2] / "fixtures" / "iq"
    out: list[dict[str, Any]] = []
    if not fixture_dir.is_dir():
        return out
    for meta_path in sorted(fixture_dir.glob("*.meta")):
        try:
            meta = _json.loads(meta_path.read_text())
            data_path = meta_path.with_suffix(".cf32")
            if not data_path.exists():
                continue
            global_meta = meta.get("global", {})
            captures = meta.get("captures") or [{}]
            annotations = meta.get("annotations") or [{}]
            out.append(
                {
                    "name": meta_path.stem,
                    "path": str(data_path),
                    "sample_rate": global_meta.get("core:sample_rate"),
                    "center_freq": captures[0].get("core:frequency"),
                    "description": global_meta.get("core:description"),
                    "label": annotations[0].get("core:label"),
                }
            )
        except (OSError, ValueError, KeyError, IndexError):
            continue  # malformed sidecar — skip, don't hide the rest
    return out


# --- Pydantic models for the REST API ---


class CreateReceiverRequest(BaseModel):
    """Body for POST /api/receivers. All fields optional — defaults apply.

    source_type must match a manifest returned by GET /api/sources.
    Defaults to "simulated" (zero-config, hardware-free). Use "file" for
    IQ replay, "vfo" with source_kwargs={"parent_receiver_id": ...} to
    tap a wideband receiver (ADR-005), a hardware driver type, or a remote
    source: "rtl_tcp" / "kiwi" with source_kwargs={"host": ...}, or
    "openwebrx_remote" with source_kwargs={"url": ...} for any public
    OpenWebRX receiver (ADR-006 federation client — deep-link URLs like
    http://boomerthedog.com:8073/#freq=3570000,mod=lsb,sql=-150 work
    as-is). source_kwargs is passed through to the Source factory (e.g.
    {"file_path": "/path/to/capture.cf32"} for FileSource,
    {"signal_set": "am_band"} for SimulatedSource,
    {"transport": "tcp", "host": ..., "port": ...} for RtlSdrSource,
    {"host": "rx.example.com", "port": 8073} for KiwiSdrSource).
    """

    receiver_id: str | None = None  # auto-generate UUID if not provided
    center_freq: int = 14_205_000  # Hz
    sample_rate: int = 2_400_000  # Hz
    mode: str = "USB"
    source_type: str = "simulated"  # ADR-004: key into SourceRegistry
    source_kwargs: dict[str, Any] = {}  # passed through to Source factory
    fft_size: int = Field(default=1024, ge=256, le=65536)  # power of two (validated)
    fft_fps: int = Field(default=10, ge=1, le=60)
    dsp_mode: str = "classic"

    @field_validator("fft_size")
    @classmethod
    def _fft_size_pow2(cls, v: int) -> int:
        if v & (v - 1):
            raise ValueError(f"fft_size must be a power of two, got {v}")
        return v


class ReceiverInfo(BaseModel):
    """One entry in the GET /api/receivers response."""
    receiver_id: str
    center_freq: int
    sample_rate: int
    mode: str
    gain: float | None = None  # dB, None = auto/AGC (slice-4.7)
    dsp_mode: str = "classic"  # ADR-002: raw | classic (ai/cascade pending)
    fft_size: int = 1024
    fft_fps: int = 10
    calibration: dict[str, Any] | None = None
    source: dict[str, Any]
    # Slice-99: live connection health (state/error/frame counters).
    connection: dict[str, Any] | None = None


class CreateReceiverResponse(BaseModel):
    receiver_id: str
    center_freq: int
    sample_rate: int
    mode: str
    fft_size: int = 1024
    fft_fps: int = 10


class AttachDecoderRequest(BaseModel):
    """Body for POST /api/receivers/{id}/decoders.

    ``name`` must match a decoder manifest from GET /api/decoders
    (e.g. "adsb" — the bundled Mode S decoder).
    """

    name: str


class SatelliteJobRequest(BaseModel):
    """Body for POST /api/satellites/jobs (slice-83)."""

    tle1: str
    tle2: str
    receiver_id: str
    lat: float = Field(ge=-90.0, le=90.0)
    lon: float = Field(ge=-180.0, le=180.0)
    alt_m: float = 0.0
    downlink_hz: float | None = None
    min_elevation_deg: float = Field(default=10.0, ge=0.0, le=90.0)
    pre_roll_s: float = Field(default=30.0, ge=0.0, le=3600.0)
    post_roll_s: float = Field(default=30.0, ge=0.0, le=3600.0)
    name: str = ""


class SatellitePassRequest(BaseModel):
    """Body for POST /api/satellites/passes (slice-79). Module-level so
    FastAPI annotation resolution works with future-annotations."""

    tle1: str
    tle2: str
    lat: float = Field(ge=-90.0, le=90.0)
    lon: float = Field(ge=-180.0, le=180.0)
    alt_m: float = 0.0
    hours: float = Field(default=24.0, gt=0.0, le=168.0)
    min_elevation_deg: float = Field(default=10.0, ge=0.0, le=90.0)
    downlink_hz: float | None = None
    name: str = ""
    start_utc: str | None = None  # ISO-8601; default: now


def _source_manifest_dict(m: Any) -> dict[str, Any]:
    """Serialize a SourceManifest for /api/sources and /api/plugins."""
    return {
        "source_type": m.source_type,
        "label": m.label,
        "sdk": m.sdk,
        "hardware_required": m.hardware_required,
        "default_sample_rate": m.default_sample_rate,
        "sample_rate_range": list(m.sample_rate_range),
        "gain_range": (list(m.gain_range) if m.gain_range is not None else None),
        "supports_bias_tee": m.supports_bias_tee,
        "supports_agc": m.supports_agc,
        "description": m.description,
    }


def create_app(settings: Settings) -> FastAPI:
    """Create the FastAPI app, configured per settings."""
    app = FastAPI(
        title="OpenWebRX+ API",
        version="0.1.0",
        description="Backend orchestration for OpenWebRX+ modernization.",
    )

    # Initialize the default rx-default session eagerly. This is safe because
    # init_default_sessions just creates the session and registers it — the
    # stream task is only started when the WS endpoint calls
    # `await session.start()`. Eager init means REST endpoints (which the
    # frontend uses to list available receivers) see the session immediately.
    init_default_sessions(settings)

    # Wire the in-app Settings + Debugger endpoints (slice-5.1).
    register_settings_and_debug_routes(app)

    # Auth (slice-77): routes + middleware. Enforcement activates only
    # once a token exists (bootstrap-open on a trusted LAN until then).
    register_auth_routes(app)
    app.add_middleware(AuthMiddleware)

    # AI teacher (slice-90): LLM review loop + labeled-example dataset.
    register_ai_routes(app, settings)

    @app.on_event("startup")
    async def _startup() -> None:
        # Belt-and-suspenders: also init on startup in case create_app was
        # called before the settings were final.
        init_default_sessions(settings)
        log.info("default sessions initialized", count=len(list_sessions()))
        # Hook the async-loop + threading excepthooks so crashes land in
        # the debug ring buffer (slice-5.1). Guarded by user settings so
        # the user can disable capture if it becomes noisy.
        import asyncio as _asyncio
        import sys as _sys

        from ..config.user_settings import get_user_settings_service
        from ..observability import (
            capture_async_exception,
            capture_unhandled_exception,
        )

        debug_settings = get_user_settings_service().get().debug
        if debug_settings.capture_async_exceptions:
            # We're inside an async startup handler, so a loop is running.
            # get_running_loop() is the Python 3.12+ API (get_event_loop
            # is deprecated).
            loop = _asyncio.get_running_loop()
            loop.set_exception_handler(capture_async_exception)
        if debug_settings.capture_unhandled_exceptions:
            _sys.excepthook = capture_unhandled_exception
        # Satellite scheduler background loop (slice-83; defined below in
        # create_app — resolved by closure at startup time).
        app.state.satellite_task = _asyncio.create_task(satellite_scheduler.run())
        # OWRX-Link capture server (slice-106; same closure pattern).
        if settings.link.enabled:
            app.state.link_task = _asyncio.create_task(link_server.run())
        if settings.link.spyserver_enabled:
            app.state.spyserver_task = _asyncio.create_task(spyserver_listener.run())
        if settings.link.enabled and settings.link.discovery_enabled:
            app.state.link_discovery_task = _asyncio.create_task(link_discovery.run())

    # CORS — allow the Vite dev server (port 5173) to call us.
    if settings.tier == "dev":
        app.add_middleware(
            CORSMiddleware,
            allow_origins=["http://localhost:5173"],
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    @app.get("/")
    async def root() -> RedirectResponse:
        return RedirectResponse(url="/app/")

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/version")
    async def version() -> dict[str, Any]:
        return {
            "version": "0.1.0",
            "tier": settings.tier,
            "default_source": settings.default_source_type,
            "dsp_mode": settings.dsp.default_mode,
            "source_count": len(SourceRegistry.all_manifests()),
        }

    @app.get("/api/sources")
    async def list_sources() -> list[dict[str, Any]]:
        """List available SDR source manifests (ADR-004).

        Returns the union of built-in + discovered manifests. The UI uses
        this to render the source picker when spawning a new receiver.
        """
        return [_source_manifest_dict(m) for m in SourceRegistry.all_manifests()]

    @app.get("/api/sources/probe")
    async def probe_source(url: str) -> dict[str, Any]:
        """Classify a receiver homepage (slice-99): kiwi | openwebrx | unknown.

        Lets Quick-connect auto-correct the tab when the pasted URL is a
        different receiver software than the selected one. Never raises:
        unreachable/bad URLs come back kind=unknown with an error string.
        """
        from ..sources.probe import probe_receiver_url

        return await probe_receiver_url(url)

    @app.get("/api/hardware")
    async def list_hardware() -> list[dict[str, Any]]:
        """Probe every driver for connected SDRs (slice-3).

        USB (librtlsdr / libairspy / SDRplay API), rtl_tcp on the default
        host:port, and SoapySDR enumeration. A driver whose SDK is missing
        simply contributes nothing — one broken install must not hide the
        others. The UI uses this to badge sources as "present".
        """
        from ..sources.probe import detect_hardware

        devices = await detect_hardware()
        return [d.to_dict() for d in devices]

    @app.get("/api/fixtures")
    async def list_fixtures() -> list[dict[str, Any]]:
        """Baked IQ fixtures (fixtures/iq/*.meta) — replayable via the
        "file" source. The AddReceiverModal's file form turns these into
        one-click options (e.g. the ADS-B fixture for decoder demos).
        """
        return _list_fixtures()

    # --- Decoder plugins (ADR-003) -----------------------------------------

    @app.get("/api/decoders")
    async def list_decoders() -> list[dict[str, Any]]:
        """Available decoder plugins (name, tap point, event kinds).

        Attach one to a running receiver with
        POST /api/receivers/{id}/decoders {"name": ...}; events stream
        over that receiver's WebSocket as {"type": "decoder", ...} text
        frames.
        """
        return [m.to_dict() for m in decoder_registry.manifests()]

    @app.get("/api/plugins")
    async def list_plugins() -> dict[str, Any]:
        """Unified plugin catalog + supervisor status (slice-76, SDK v1).

        Decoders and sources with their manifests, plus live supervisor
        accounting for in-process decoders (attachments, feed counts,
        slow feeds, crashes). Subprocess decoders report their own
        restart/state counters via their per-session status().
        """
        from ..plugins.base import PLUGIN_API_VERSION
        from ..plugins.registry import audio_stage_registry
        from ..plugins.supervisor import get_supervisor

        return {
            "plugin_api_version": PLUGIN_API_VERSION,
            "decoders": [m.to_dict() for m in decoder_registry.manifests()],
            "audio_stages": [m.to_dict() for m in audio_stage_registry.manifests()],
            "sources": [_source_manifest_dict(m) for m in SourceRegistry.all_manifests()],
            "supervisor": get_supervisor().status(),
        }

    @app.get("/api/receivers/{receiver_id}/decoders")
    async def list_receiver_decoders(receiver_id: str) -> list[dict[str, Any]]:
        session = get_session(receiver_id)
        if session is None:
            raise HTTPException(status_code=404, detail=f"receiver not found: {receiver_id}")
        return session.decoder_status()

    @app.post("/api/receivers/{receiver_id}/decoders", status_code=201)
    async def attach_decoder(
        receiver_id: str, req: AttachDecoderRequest
    ) -> dict[str, Any]:
        session = get_session(receiver_id)
        if session is None:
            raise HTTPException(status_code=404, detail=f"receiver not found: {receiver_id}")
        try:
            await session.attach_decoder(req.name)
        except KeyError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except DecoderAlreadyAttached as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except DecoderBinaryMissing as exc:
            # The plugin is fine; the external binary it drives is not
            # installed/executable — an environment problem, not a bad request.
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except DecoderAttachError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"name": req.name, "attached": True}

    @app.delete("/api/receivers/{receiver_id}/decoders/{decoder_name}", status_code=204)
    async def detach_decoder(receiver_id: str, decoder_name: str) -> None:
        session = get_session(receiver_id)
        if session is None:
            raise HTTPException(status_code=404, detail=f"receiver not found: {receiver_id}")
        if not await session.detach_decoder(decoder_name):
            raise HTTPException(
                status_code=404,
                detail=f"decoder not attached: {decoder_name}",
            )

    # --- Remote receiver directories (ADR-006 network sources) ---

    def _directory_response(name: str, receivers: list[Any]) -> dict[str, Any]:
        return {
            "directory": name,
            "count": len(receivers),
            "receivers": [r.to_dict() for r in receivers],
        }

    @app.get("/api/directory/kiwi")
    async def directory_kiwi(refresh: bool = False) -> dict[str, Any]:
        """Public KiwiSDR receivers (rx.kiwisdr.com), TTL-cached.

        Every entry is spawnable right now: POST /api/receivers with
        source_type="kiwi" and source_kwargs={"host": ..., "port": ...}
        parsed from the entry's URL. ?refresh=1 bypasses the cache.
        503 when the directory is unreachable and no stale copy exists
        (this dev box has restricted egress — the graceful path matters).
        """
        try:
            receivers = await directory_service.list_kiwi(refresh=refresh)
        except DirectoryUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return _directory_response("kiwi", receivers)

    @app.get("/api/directory/receiverbook")
    async def directory_receiverbook(refresh: bool = False) -> dict[str, Any]:
        """Public OpenWebRX/OpenWebRX+ receivers (receiverbook.de), TTL-cached.

        Every entry is spawnable: POST /api/receivers with
        source_type="openwebrx_remote" and source_kwargs={"url": <entry url>}
        — the federation client parses host/port (and any deep-link
        freq/mod/sql) from it (ADR-006).
        """
        try:
            receivers = await directory_service.list_receiverbook(refresh=refresh)
        except DirectoryUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return _directory_response("receiverbook", receivers)

    @app.get("/api/listing")
    async def self_listing() -> dict[str, Any]:
        """Self-listing endpoint (slice-14, ADR-006 federation polish).

        Returns THIS receiver's metadata in receiverbook-compatible JSON so
        an operator can self-list by adding their public-facing URL to the
        receiverbook registry (https://receiverbook.de). The shape mirrors
        receiverbook's `RemoteReceiver` schema (the same one
        `/api/directory/receiverbook` returns).

        All fields are sourced from the server settings so an operator only
        edits one place (apps/server/openwebrx_plus/config/settings.py — the
        `listing` section) to publish their station.

        The endpoint intentionally returns 404 when `settings.listing.enabled`
        is False — operators must OPT IN to public listing (the privacy-
        preserving default; the receiver doesn't broadcast itself anywhere).
        """
        listing = settings.listing
        if not listing.enabled:
            raise HTTPException(status_code=404, detail="self-listing disabled (enable via settings.listing.enabled)")
        return {
            "directory": "self",
            "source_type": "openwebrx_remote",
            "id": listing.id,
            "name": listing.name,
            "url": listing.url,
            "lat": listing.lat,
            "lon": listing.lon,
            "users": None,
            "online": True,
            "extra": {
                "description": listing.description,
                "software": "openwebrx-plus",
                "version": "0.1.0",
                "tier": settings.tier,
                "default_source": settings.default_source_type,
                "source_count": len(SourceRegistry.all_manifests()),
                "decoder_count": len(decoder_registry.manifests()),
            },
        }

    @app.get("/api/receivers", response_model=list[ReceiverInfo])
    async def list_receivers() -> list[ReceiverInfo]:
        return [
            ReceiverInfo(
                receiver_id=s.receiver_id,
                center_freq=s.center_freq,
                sample_rate=s.sample_rate,
                mode=s.mode,
                gain=s.gain,
                dsp_mode=s.dsp_mode,
                fft_size=s.fft_size,
                fft_fps=s.fft_fps,
                calibration=s.calibration(),
                source={
                    "type": s.source.info.type,
                    "label": s.source.info.label,
                    "sampleRate": s.source.info.sample_rate,
                    "endpoint": s.source.info.endpoint,
                },
                connection=s.connection_status(),
            )
            for s in list_sessions()
        ]

    @app.get("/api/connections")
    async def list_connections() -> dict[str, Any]:
        """Connection health snapshot (slice-107): every receiver's stream
        state plus the link server's client table — the one-glance answer
        to "what is connected, to what, and is it actually flowing?" """
        receivers = [
            {
                "receiver_id": s.receiver_id,
                "source_type": s.source.info.type,
                "source_label": s.source.info.label,
                "endpoint": s.source.info.endpoint,
                "connection": s.connection_status(),
            }
            for s in list_sessions()
        ]
        link_state: dict[str, Any] = {
            "enabled": settings.link.enabled,
            "port": settings.link.port,
            "discovery_port": getattr(app.state, "link_discovery_port", 0),
            "clients": [],
        }
        link_server = getattr(app.state, "link_server", None)
        if link_server is not None:
            link_state["clients"] = link_server.clients_snapshot()
        spy_state: dict[str, Any] = {
            "enabled": settings.link.spyserver_enabled,
            "port": settings.link.spyserver_port,
            "clients": [],
        }
        spy_listener = getattr(app.state, "spyserver_listener", None)
        if spy_listener is not None:
            spy_state["clients"] = spy_listener.clients_snapshot()
        return {"receivers": receivers, "link": link_state, "spyserver": spy_state}

    @app.get("/api/hubs")
    async def list_hubs() -> dict[str, Any]:
        """Wideband captures (hubs) and their VFO taps (slice-75).

        One entry per streaming parent session that owns a hub: the
        capture parameters, subscriber/drop counters, and the tap
        (slice) receivers currently spawned from it.
        """
        sessions = list_sessions()
        hubs: list[dict[str, Any]] = []
        for s in sessions:
            hub = get_hub(s.receiver_id)
            if hub is None:
                continue
            taps = [
                {
                    "receiver_id": t.receiver_id,
                    "center_freq": t.center_freq,
                    "sample_rate": t.sample_rate,
                    "mode": t.mode,
                }
                for t in sessions
                if getattr(t.source, "parent_receiver_id", None) == s.receiver_id
            ]
            hubs.append(
                {
                    "receiver_id": s.receiver_id,
                    "center_freq": hub.center_freq,
                    "sample_rate": hub.sample_rate,
                    "subscriber_count": hub.subscriber_count,
                    "max_subscribers": hub.max_subscribers,
                    "dropped_chunks": hub.dropped_chunks,
                    "subscribers": hub.subscriber_stats(),
                    "cached_samples": hub.cached_samples,
                    "taps": taps,
                }
            )
        return {"hubs": hubs}

    @app.post("/api/receivers", response_model=CreateReceiverResponse, status_code=201)
    async def spawn_receiver(req: CreateReceiverRequest) -> CreateReceiverResponse:
        # Validate source_type up front so the error is 400, not 500.
        if SourceRegistry.get_manifest(req.source_type) is None:
            raise HTTPException(
                status_code=400,
                detail=f"unknown source_type: {req.source_type!r}. "
                       "See GET /api/sources for available types.",
            )
        # DSP mode: explicit request value wins; otherwise the persisted
        # user DSP default applies (slice-80). Invalid values are a 422.
        from ..sessions.receiver_session import DSP_MODES

        effective_dsp_mode = req.dsp_mode
        if "dsp_mode" not in req.model_fields_set:
            try:
                from ..config.user_settings import get_user_settings_service

                effective_dsp_mode = get_user_settings_service().get().dsp.default_dsp_mode
            except Exception:  # noqa: BLE001 — defaults overlay must never block spawn
                pass
        if effective_dsp_mode not in DSP_MODES:
            raise HTTPException(
                status_code=422,
                detail=f"unknown dsp_mode {effective_dsp_mode!r} (expected one of {DSP_MODES})",
            )
        try:
            session = create_session(
                receiver_id=req.receiver_id,
                center_freq=req.center_freq,
                sample_rate=req.sample_rate,
                mode=req.mode,
                source_type=req.source_type,
                source_kwargs=req.source_kwargs,
                fft_size=req.fft_size,
                fft_fps=req.fft_fps,
                dsp_mode=effective_dsp_mode,
            )
        except VfoValidationError as exc:
            # Rate-incompatible VFO slice — a plain bad request, not a
            # conflict (the id wasn't the problem).
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        # Start the session's stream task (idempotent if already started).
        await session.start()
        log.info(
            "spawned receiver",
            receiver_id=session.receiver_id,
            freq=session.center_freq,
            mode=session.mode,
        )
        return CreateReceiverResponse(
            receiver_id=session.receiver_id,
            center_freq=session.center_freq,
            sample_rate=session.sample_rate,
            mode=session.mode,
            fft_size=session.fft_size,
            fft_fps=session.fft_fps,
        )

    @app.delete("/api/receivers/{receiver_id}", status_code=204)
    async def destroy_receiver(receiver_id: str) -> None:
        # Don't allow destroying the default session via REST.
        if receiver_id == "rx-default":
            raise HTTPException(
                status_code=403,
                detail="the default session cannot be destroyed",
            )
        destroyed = await destroy_session(receiver_id)
        if not destroyed:
            raise HTTPException(status_code=404, detail=f"receiver not found: {receiver_id}")
        log.info("destroyed receiver", receiver_id=receiver_id)

    # --- QSL log endpoints (slice-60) ---
    from ..qsl import QslLog, QsoEntry

    qsl_log = QslLog()

    @app.get("/api/qsl")
    async def list_qsl(limit: int = 100, offset: int = 0) -> dict[str, Any]:
        entries = qsl_log.list(limit=limit, offset=offset)
        return {"qsos": [e.model_dump() for e in entries], "total": qsl_log.count()}

    @app.post("/api/qsl", status_code=201)
    async def add_qso(entry: QsoEntry) -> QsoEntry:
        import uuid
        if not entry.id:
            entry.id = str(uuid.uuid4())
        if not entry.timestamp:
            entry.timestamp = time.time()
        return qsl_log.add(entry)

    @app.delete("/api/qsl/{qso_id}", status_code=204)
    async def delete_qso(qso_id: str) -> None:
        if not qsl_log.delete(qso_id):
            raise HTTPException(status_code=404, detail=f"QSO not found: {qso_id}")

    # --- IQ recording endpoints (slice-61) ---
    from ..recording import init_iq_recorder

    iq_recorder = init_iq_recorder(settings.recordings_dir)

    @app.get("/api/recordings")
    async def list_recordings() -> dict[str, Any]:
        return {
            "recordings": iq_recorder.list_recordings(),
            "active": iq_recorder.active_recordings,
        }

    @app.post("/api/recordings/{receiver_id}", status_code=201)
    async def start_recording(receiver_id: str) -> dict[str, Any]:
        session = get_session(receiver_id)
        if session is None:
            raise HTTPException(status_code=404, detail=f"receiver not found: {receiver_id}")
        if iq_recorder.is_recording(receiver_id):
            raise HTTPException(status_code=409, detail="already recording")
        rec = iq_recorder.start(receiver_id, session.center_freq, session.sample_rate)
        return {"path": str(rec.path), "started_at": rec.started_at}

    @app.delete("/api/recordings/{receiver_id}", status_code=204)
    async def stop_recording(receiver_id: str) -> None:
        rec = iq_recorder.stop(receiver_id)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"no active recording for {receiver_id}")

    @app.delete("/api/recordings/file/{filename}", status_code=204)
    async def delete_recording_file(filename: str) -> None:
        if not iq_recorder.delete_recording(filename):
            raise HTTPException(status_code=404, detail=f"recording not found: {filename}")

    # --- Propagation intelligence endpoints (slice-62) ---
    from ..propagation import get_propagation_service

    @app.get("/api/propagation")
    async def get_propagation() -> dict[str, Any]:
        svc = get_propagation_service()
        data = await svc.get()
        result = data.to_dict()
        result["band_conditions"] = data.band_conditions
        return result

    # --- Satellite pass prediction (slice-79) ---

    @app.post("/api/satellites/passes")
    async def satellite_passes(req: SatellitePassRequest) -> dict[str, Any]:
        from datetime import datetime as _dt

        from ..satellites import predict_passes

        start = None
        if req.start_utc:
            try:
                start = _dt.fromisoformat(req.start_utc.replace("Z", "+00:00"))
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=f"bad start_utc: {exc}") from exc
            if start.tzinfo is None:
                from datetime import UTC as _UTC

                start = start.replace(tzinfo=_UTC)
        try:
            passes = predict_passes(
                req.tle1,
                req.tle2,
                req.lat,
                req.lon,
                alt_m=req.alt_m,
                hours=req.hours,
                min_elevation_deg=req.min_elevation_deg,
                downlink_hz=req.downlink_hz,
                start=start,
                satellite_name=req.name,
            )
        except Exception as exc:  # noqa: BLE001 — bad TLE is a client error
            raise HTTPException(status_code=422, detail=f"invalid TLE: {exc}") from exc
        return {
            "satellite_name": passes[0].satellite_name if passes else "unknown",
            "observer": {"lat": req.lat, "lon": req.lon, "alt_m": req.alt_m},
            "passes": [p.to_dict() for p in passes],
        }

    # --- Satellite scheduled recording (slice-83) ---

    from ..satellites import SatelliteJob, SatelliteScheduler

    async def _sat_on_start(job: SatelliteJob) -> None:
        sess = get_session(job.receiver_id)
        if sess is not None and not iq_recorder.is_recording(job.receiver_id):
            iq_recorder.start(job.receiver_id, sess.center_freq, sess.sample_rate)
        satellite_scheduler.save()

    async def _sat_on_stop(job: SatelliteJob) -> None:
        iq_recorder.stop(job.receiver_id)
        satellite_scheduler.save()

    async def _sat_on_tune(job: SatelliteJob, freq_hz: float) -> None:
        sess = get_session(job.receiver_id)
        if sess is not None:
            await sess.set_frequency(int(round(freq_hz)))

    satellite_scheduler = SatelliteScheduler(
        on_start=_sat_on_start,
        on_stop=_sat_on_stop,
        on_tune=_sat_on_tune,
        persist_path=settings.recordings_dir / "satellite-jobs.json",
    )
    satellite_scheduler.load()
    app.state.satellite_scheduler = satellite_scheduler

    # OWRX-Link capture server (slice-106): serves the default capture to
    # peer cores when enabled (antenna-Pi role). Started in _startup.
    import os as _os

    from ..link.server import LinkServer

    async def _start_default_for_link() -> None:
        default_sess = get_session("rx-default")
        if default_sess is not None:
            await default_sess.start()

    link_server = LinkServer(
        hub_getter=lambda: get_hub("rx-default"),
        session_starter=_start_default_for_link,
        host=settings.link.host,
        port=settings.link.port,
        token=_os.environ.get(settings.link.token_env) or None,
        buffer_seconds=settings.link.buffer_seconds,
        max_clients=settings.link.max_clients,
        max_slices_per_client=settings.link.max_slices_per_client,
    )
    app.state.link_server = link_server

    # SpyServer-compatible listener (slice-110, M5) on the same capture.
    from ..link.spyserver_listener import SpyServerListener

    spyserver_listener = SpyServerListener(
        hub_getter=lambda: get_hub("rx-default"),
        session_starter=_start_default_for_link,
        host=settings.link.host,
        port=settings.link.spyserver_port,
        max_clients=settings.link.max_clients,
    )
    app.state.spyserver_listener = spyserver_listener

    # UDP LAN discovery (slice-111, M6): metadata-only probe responder.
    from ..link.discovery import DiscoveryResponder

    def _link_peer_info() -> dict[str, object]:
        import socket as _socket

        hub = get_hub("rx-default")
        return {
            "name": "openwebrx-plus",
            "hostname": _socket.gethostname(),
            "link_port": settings.link.port,
            "spyserver_port": settings.link.spyserver_port if settings.link.spyserver_enabled else 0,
            "sample_rate": int(hub.sample_rate) if hub is not None else 0,
            "center_freq": int(hub.center_freq) if hub is not None else 0,
            "link_clients": len(link_server.clients_snapshot()),
            "spyserver_clients": spyserver_listener.client_count,
        }

    discovery_port = settings.link.discovery_port or (settings.link.port + 1)
    link_discovery = DiscoveryResponder(
        _link_peer_info, host=settings.link.host, port=discovery_port
    )
    app.state.link_discovery = link_discovery
    app.state.link_discovery_port = discovery_port if settings.link.discovery_enabled else 0

    @app.get("/api/link/discover")
    async def discover_link_peer(host: str, port: int | None = None) -> dict[str, Any]:
        """Probe a LAN peer's OWRX-Link discovery port (slice-111).

        Never raises: unreachable/foreign endpoints return
        reachable=false with the probed address echoed.
        """
        from ..link.discovery import probe_peer

        udp_port = port if port is not None else discovery_port
        peer = await probe_peer(host, udp_port, timeout_s=2.0)
        return {
            "reachable": peer is not None,
            "host": host,
            "port": udp_port,
            "peer": peer,
        }

    @app.post("/api/satellites/jobs", status_code=201)
    async def create_satellite_job(req: SatelliteJobRequest) -> dict[str, Any]:
        if get_session(req.receiver_id) is None:
            raise HTTPException(
                status_code=404, detail=f"receiver not found: {req.receiver_id}"
            )
        import uuid as _uuid

        job = SatelliteJob(
            id=_uuid.uuid4().hex[:16],
            name=req.name,
            tle1=req.tle1,
            tle2=req.tle2,
            receiver_id=req.receiver_id,
            lat_deg=req.lat,
            lon_deg=req.lon,
            alt_m=req.alt_m,
            downlink_hz=req.downlink_hz,
            min_elevation_deg=req.min_elevation_deg,
            pre_roll_s=req.pre_roll_s,
            post_roll_s=req.post_roll_s,
        )
        try:
            satellite_scheduler.add_job(job)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        satellite_scheduler.save()
        return job.to_dict()

    @app.get("/api/satellites/jobs")
    async def list_satellite_jobs() -> dict[str, Any]:
        from datetime import UTC, datetime

        now = datetime.now(UTC)
        jobs = satellite_scheduler.list_jobs()
        for job in jobs:
            if job.next_pass is None:
                try:
                    satellite_scheduler.refresh_next_pass(job, now)
                except Exception:  # noqa: BLE001 — listing must not fail on one bad job
                    job.last_error = "pass prediction failed (see server logs)"
        return {"jobs": [j.to_dict() for j in jobs]}

    @app.delete("/api/satellites/jobs/{job_id}", status_code=204)
    async def delete_satellite_job(job_id: str) -> None:
        job = satellite_scheduler.remove_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"unknown job: {job_id}")
        if job.state == "recording":
            iq_recorder.stop(job.receiver_id)
        satellite_scheduler.save()

    # Wire up WebSocket endpoints (see ws.py)
    from .ws import register_websocket_routes

    register_websocket_routes(app)

    # Production: serve the built frontend at /app/
    # (dev: Vite proxies through; we don't mount anything)
    if settings.tier != "dev":
        from pathlib import Path

        from fastapi.staticfiles import StaticFiles

        static_dir = Path(__file__).parent.parent.parent / "static"
        if static_dir.exists():
            app.mount("/app", StaticFiles(directory=static_dir, html=True), name="app")

    return app
