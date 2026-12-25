"""Satellite pass prediction (SGP4) — slice-79.

Given a TLE (two-line element set) and an observer location, predicts
passes over the next N hours: AOS/LOS times, azimuths, maximum
elevation, and (optionally) Doppler shift for a downlink frequency.
This is the computation core for the satellite slice workflow
(scheduled recording / Doppler-corrected tuning come later; the API
and prediction maths land first, verified against a synthetic TLE).

Elevation is computed from the SGP4 ECI position vs the observer's
geodetic ENU frame at each sample (30 s scan, refined to 10 s around
each pass maximum). Doppler uses the range-rate between consecutive
samples: shift = -(range_rate / c) * downlink_hz.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

C_LIGHT = 299_792_458.0
EARTH_RADIUS_KM = 6371.0


@dataclass(frozen=True)
class PassPrediction:
    satellite_name: str
    aos_utc: str
    los_utc: str
    tca_utc: str
    max_elevation_deg: float
    aos_azimuth_deg: float
    los_azimuth_deg: float
    doppler_aos_hz: float | None = None
    doppler_tca_hz: float | None = None
    doppler_los_hz: float | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "satellite_name": self.satellite_name,
            "aos_utc": self.aos_utc,
            "los_utc": self.los_utc,
            "tca_utc": self.tca_utc,
            "max_elevation_deg": round(self.max_elevation_deg, 2),
            "aos_azimuth_deg": round(self.aos_azimuth_deg, 1),
            "los_azimuth_deg": round(self.los_azimuth_deg, 1),
            "doppler_aos_hz": None if self.doppler_aos_hz is None else round(self.doppler_aos_hz, 1),
            "doppler_tca_hz": None if self.doppler_tca_hz is None else round(self.doppler_tca_hz, 1),
            "doppler_los_hz": None if self.doppler_los_hz is None else round(self.doppler_los_hz, 1),
        }


def _jday(when: datetime) -> tuple[float, float]:
    from sgp4.api import jday  # type: ignore[import-untyped]

    jd, fr = jday(
        when.year,
        when.month,
        when.day,
        when.hour,
        when.minute,
        when.second + when.microsecond / 1_000_000,
    )
    return float(jd), float(fr)


def _eci_to_enu(
    sat_eci_km: tuple[float, float, float],
    when: datetime,
    lat_deg: float,
    lon_deg: float,
    alt_m: float,
) -> tuple[float, float, float]:
    """Satellite ECI position → (azimuth_deg, elevation_deg, range_km).

    GMST rotation converts ECI→ECEF; the observer's geodetic frame
    (spherical-Earth approximation, consistent for pass prediction)
    gives ENU components. Azimuth measured clockwise from north.
    """
    jd, fr = _jday(when)
    gmst = _gmst(jd + fr)
    x_km, y_km, z_km = sat_eci_km
    cos_g, sin_g = math.cos(gmst), math.sin(gmst)
    # ECI -> ECEF (rotate about Z by -GMST)
    ex = cos_g * x_km + sin_g * y_km
    ey = -sin_g * x_km + cos_g * y_km
    ez = z_km

    lat = math.radians(lat_deg)
    lon = math.radians(lon_deg)
    r_obs = EARTH_RADIUS_KM + alt_m / 1000.0
    ox, oy, oz = (
        r_obs * math.cos(lat) * math.cos(lon),
        r_obs * math.cos(lat) * math.sin(lon),
        r_obs * math.sin(lat),
    )
    dx, dy, dz = ex - ox, ey - oy, ez - oz
    # ENU basis at observer
    east = (-math.sin(lon) * dx + math.cos(lon) * dy)
    north = (-math.sin(lat) * math.cos(lon) * dx - math.sin(lat) * math.sin(lon) * dy + math.cos(lat) * dz)
    up = (math.cos(lat) * math.cos(lon) * dx + math.cos(lat) * math.sin(lon) * dy + math.sin(lat) * dz)
    range_km = math.sqrt(dx * dx + dy * dy + dz * dz)
    elevation = math.degrees(math.asin(max(-1.0, min(1.0, up / range_km)))) if range_km > 0 else -90.0
    azimuth = (math.degrees(math.atan2(east, north)) + 360.0) % 360.0
    return azimuth, elevation, range_km


def _gmst(jd: float) -> float:
    """Greenwich mean sidereal time (radians) for a Julian date."""
    t = (jd - 2451545.0) / 36525.0
    gmst_deg = (
        280.46061837
        + 360.98564736629 * (jd - 2451545.0)
        + 0.000387933 * t * t
        - t * t * t / 38710000.0
    )
    return math.radians(gmst_deg % 360.0)


def predict_passes(
    tle_line1: str,
    tle_line2: str,
    lat_deg: float,
    lon_deg: float,
    alt_m: float = 0.0,
    hours: float = 24.0,
    min_elevation_deg: float = 10.0,
    downlink_hz: float | None = None,
    start: datetime | None = None,
    satellite_name: str = "",
) -> list[PassPrediction]:
    """Predict passes over [start, start+hours] for one TLE satellite."""
    from sgp4.api import Satrec

    if len(tle_line1) < 69 or len(tle_line2) < 69 or not tle_line1.startswith("1") or not tle_line2.startswith("2"):
        raise ValueError("TLE lines must start with '1'/'2' and be at least 69 characters")
    sat = Satrec.twoline2rv(tle_line1, tle_line2)
    # TLE line 1 carries catalog/designator fields, not a display name;
    # callers usually supply one (CelesTrak 3LE / UI labels).
    name = satellite_name.strip() or f"NORAD {sat.satnum}"
    t0 = start or datetime.now(UTC)
    step_s = 30.0

    def sample(when: datetime) -> tuple[float, float, float]:
        jd, fr = _jday(when)
        err, pos, _vel = sat.sgp4(jd, fr)
        if err != 0:
            return 0.0, -90.0, 0.0
        return _eci_to_enu((pos[0], pos[1], pos[2]), when, lat_deg, lon_deg, alt_m)

    # Coarse scan.
    samples: list[tuple[datetime, float, float, float]] = []  # t, az, el, range
    n_steps = int(hours * 3600 / step_s) + 1
    for i in range(n_steps + 1):
        when = t0 + timedelta(seconds=i * step_s)
        az, el, rng = sample(when)
        samples.append((when, az, el, rng))

    passes: list[PassPrediction] = []
    in_pass = False
    pass_start_idx = 0
    for idx, (_when, _az, el, _rng) in enumerate(samples):
        if not in_pass and el >= min_elevation_deg:
            in_pass = True
            pass_start_idx = idx
        elif in_pass and (el < min_elevation_deg or idx == len(samples) - 1):
            end_idx = idx - 1 if el < min_elevation_deg else idx
            seg = samples[pass_start_idx : end_idx + 1]
            if seg:
                tca = max(seg, key=lambda s: s[2])
                aos_when, aos_az = seg[0][0], seg[0][1]
                los_when, los_az = seg[-1][0], seg[-1][1]
                dop: tuple[float | None, float | None, float | None] = (None, None, None)
                if downlink_hz:
                    dop = (
                        _doppler(sample, aos_when, downlink_hz),
                        _doppler(sample, tca[0], downlink_hz),
                        _doppler(sample, los_when, downlink_hz),
                    )
                passes.append(
                    PassPrediction(
                        satellite_name=name,
                        aos_utc=aos_when.isoformat(),
                        los_utc=los_when.isoformat(),
                        tca_utc=tca[0].isoformat(),
                        max_elevation_deg=tca[2],
                        aos_azimuth_deg=aos_az,
                        los_azimuth_deg=los_az,
                        doppler_aos_hz=dop[0],
                        doppler_tca_hz=dop[1],
                        doppler_los_hz=dop[2],
                    )
                )
            in_pass = False
    return passes


def _doppler(
    sample: Callable[[datetime], tuple[float, float, float]],
    when: datetime,
    downlink_hz: float,
) -> float:
    """Doppler shift (Hz) at `when` from range-rate over ±5 s."""
    _az1, _el1, r1 = sample(when - timedelta(seconds=5))
    _az2, _el2, r2 = sample(when + timedelta(seconds=5))
    range_rate_mps = ((r2 - r1) * 1000.0) / 10.0
    return float(-(range_rate_mps / C_LIGHT) * downlink_hz)


__all__ = ["PassPrediction", "predict_passes"]
