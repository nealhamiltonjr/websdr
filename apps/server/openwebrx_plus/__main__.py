"""Entrypoint for the OpenWebRX+ backend.

Usage:
    uv run openwebrx-plus                 # run with defaults
    OPENWEBRX_PORT=8073 uv run openwebrx-plus

For development:
    uv run python -m openwebrx_plus  # or just `make dev-server`
"""

from __future__ import annotations

import structlog

from .api.rest import create_app
from .config.settings import Settings
from .observability.logging import configure_logging

log = structlog.get_logger(__name__)


def main() -> None:
    settings = Settings()
    # Wire the structlog capture processor BEFORE the first log call —
    # without this the flight recorder (/api/debug/*) stays empty in prod
    # (capture was only ever wired by a unit test calling this directly).
    configure_logging(str(settings.log_level).upper(), debug_capture=True)
    # Apply persisted debug ring capacities (slice-81 audit fix).
    from .config.user_settings import get_user_settings_service
    from .observability import get_debug_log_buffer

    _dbg = get_user_settings_service().get().debug
    get_debug_log_buffer().resize(_dbg.log_ring_capacity, _dbg.error_ring_capacity)
    log.info("openwebrx-plus starting", version="0.1.0", settings=settings.model_dump())
    app = create_app(settings)
    # Defer uvicorn import to keep startup fast in test environments
    import uvicorn

    if settings.tls_cert_file and settings.tls_key_file:
        log.info("serving HTTPS (TLS configured)", cert=str(settings.tls_cert_file))
        uvicorn.run(
            app,
            host=settings.host,
            port=settings.port,
            log_level=settings.log_level.lower(),
            access_log=False,  # structlog handles this
            ssl_certfile=str(settings.tls_cert_file),
            ssl_keyfile=str(settings.tls_key_file),
        )
    else:
        if settings.tls_cert_file or settings.tls_key_file:
            log.warning("only one of tls_cert_file/tls_key_file set — serving plain HTTP")
        uvicorn.run(
            app,
            host=settings.host,
            port=settings.port,
            log_level=settings.log_level.lower(),
            access_log=False,  # structlog handles this
        )


if __name__ == "__main__":
    main()
