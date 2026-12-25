"""Per-source-type level-calibration profiles (slice-73).

FFT bins are dBFS-relative (legacy ``add_db=-10`` scaling). A calibration
profile converts them to an absolute level display: when a profile is
*measured*, ``dBm ≈ dBFS + offset_db``; until then the UI must honestly
label values "dBFS (uncalibrated)" instead of pretending to dBm/S-units
accuracy. Profiles are operator-measured against a known source (signal
generator / noise source) per device+source-type and persisted to TOML
at ``$XDG_CONFIG_HOME/openwebrx-plus/calibration.toml`` — the same
pattern as user_settings.py.
"""

from __future__ import annotations

import asyncio
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Source types with built-in (uncalibrated) profile entries. External
# plugin sources can create profiles for their own type via the API.
KNOWN_SOURCE_TYPES = (
    "simulated",
    "file",
    "rtl_sdr",
    "rtl_tcp",
    "airspy",
    "sdrplay",
    "soapy",
    "spyserver",
    "kiwi",
    "openwebrx_remote",
    "sdrangel",
    "vfo",
)


@dataclass(frozen=True)
class CalibrationProfile:
    source_type: str
    offset_db: float = 0.0  # add to a dBFS bin value to estimate dBm
    measured: bool = False  # True only when measured against a known source
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_type": self.source_type,
            "offset_db": self.offset_db,
            "measured": self.measured,
            "reference": "dBm" if self.measured else "dBFS",
            "note": self.note,
        }


def _default_profiles() -> dict[str, CalibrationProfile]:
    return {t: CalibrationProfile(source_type=t) for t in KNOWN_SOURCE_TYPES}


def _default_calibration_path() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "openwebrx-plus" / "calibration.toml"


class CalibrationService:
    """Singleton (process-wide) load/save/update of calibration profiles."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path or _default_calibration_path()
        self._profiles: dict[str, CalibrationProfile] = self._load_sync()
        self._lock = asyncio.Lock()

    def _load_sync(self) -> dict[str, CalibrationProfile]:
        profiles = _default_profiles()
        if not self._path.exists():
            return profiles
        try:
            with self._path.open("rb") as f:
                data = tomllib.load(f)
        except (tomllib.TOMLDecodeError, OSError):
            return profiles
        for source_type, raw in (data.get("profiles") or {}).items():
            if isinstance(raw, dict):
                profiles[str(source_type)] = CalibrationProfile(
                    source_type=str(source_type),
                    offset_db=float(raw.get("offset_db", 0.0)),
                    measured=bool(raw.get("measured", False)),
                    note=str(raw.get("note", "")),
                )
        return profiles

    def _save_sync(self) -> None:
        import tomli_w

        self._path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "profiles": {
                t: {
                    "offset_db": p.offset_db,
                    "measured": p.measured,
                    "note": p.note,
                }
                for t, p in sorted(self._profiles.items())
            }
        }
        with self._path.open("wb") as f:
            tomli_w.dump(data, f)

    @property
    def path(self) -> Path:
        return self._path

    def profile_for(self, source_type: str) -> CalibrationProfile:
        """Effective profile for a source type (uncalibrated default if none)."""
        return self._profiles.get(source_type) or CalibrationProfile(source_type=source_type)

    def all_profiles(self) -> list[CalibrationProfile]:
        return [self._profiles[t] for t in sorted(self._profiles)]

    async def update(
        self,
        source_type: str,
        offset_db: float,
        measured: bool,
        note: str = "",
    ) -> CalibrationProfile:
        if not (-200.0 <= offset_db <= 200.0):
            raise ValueError("offset_db must be between -200 and 200")
        async with self._lock:
            profile = CalibrationProfile(
                source_type=source_type,
                offset_db=float(offset_db),
                measured=bool(measured),
                note=note[:200],
            )
            self._profiles[source_type] = profile
            self._save_sync()
            return profile


_service: CalibrationService | None = None


def get_calibration_service() -> CalibrationService:
    global _service
    if _service is None:
        _service = CalibrationService()
    return _service


def reset_calibration_service() -> None:
    global _service
    _service = None


__all__ = [
    "CalibrationProfile",
    "CalibrationService",
    "get_calibration_service",
    "reset_calibration_service",
]
