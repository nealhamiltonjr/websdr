"""Decoder plugin supervisor (slice-76, Plugin SDK v1).

One lightweight supervisor for *in-process* decoders: subprocess plugins
already supervise themselves (PluginRunner restart/backoff/status in
subprocess.py) and surface their counters via status(). This module
adds the missing pieces for in-process plugins and a single status
view across both families:

  * attach/detach accounting (which receivers run which decoder),
  * feed timing (slow feeds counted — v1 observes and logs via status,
    it does not kill slow plugins; budgets become enforcement later),
  * crash counting (a decoder task that dies increments, with the
    error string retained for the debug flight recorder).

State is in-memory and asyncio-single-threaded by design (same model
as the subprocess runner). Reset hook exists for tests.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

SLOW_FEED_S = 0.05  # feeds slower than 50 ms are counted as "slow"


@dataclass
class _Attachment:
    receiver_id: str
    feeds: int = 0
    slow_feeds: int = 0
    total_feed_s: float = 0.0


@dataclass
class PluginSupervisor:
    _attachments: dict[str, list[_Attachment]] = field(default_factory=dict)
    _crashes: dict[str, int] = field(default_factory=dict)
    _last_error: dict[str, str] = field(default_factory=dict)

    def note_attach(self, decoder: str, receiver_id: str) -> None:
        self._attachments.setdefault(decoder, []).append(
            _Attachment(receiver_id=receiver_id)
        )

    def note_detach(self, decoder: str, receiver_id: str) -> None:
        atts = self._attachments.get(decoder)
        if not atts:
            return
        self._attachments[decoder] = [a for a in atts if a.receiver_id != receiver_id]

    def note_feed(self, decoder: str, receiver_id: str, duration_s: float) -> None:
        for att in self._attachments.get(decoder, []):
            if att.receiver_id == receiver_id:
                att.feeds += 1
                att.total_feed_s += duration_s
                if duration_s > SLOW_FEED_S:
                    att.slow_feeds += 1
                return

    def note_crash(self, decoder: str, receiver_id: str, exc: BaseException) -> None:
        self._crashes[decoder] = self._crashes.get(decoder, 0) + 1
        self._last_error[decoder] = f"{receiver_id}: {type(exc).__name__}: {exc}"[:300]

    def status(self) -> dict[str, Any]:
        decoders: dict[str, Any] = {}
        for name, atts in self._attachments.items():
            decoders[name] = {
                "attached_to": [a.receiver_id for a in atts],
                "attachments": [
                    {
                        "receiver_id": a.receiver_id,
                        "feeds": a.feeds,
                        "slow_feeds": a.slow_feeds,
                        "avg_feed_ms": round(a.total_feed_s / a.feeds * 1000, 3) if a.feeds else 0.0,
                    }
                    for a in atts
                ],
                "crashes": self._crashes.get(name, 0),
                "last_error": self._last_error.get(name),
            }
        # Decoders that crashed but are no longer attached still surface.
        for name, crashes in self._crashes.items():
            decoders.setdefault(
                name,
                {
                    "attached_to": [],
                    "attachments": [],
                    "crashes": crashes,
                    "last_error": self._last_error.get(name),
                },
            )
        return {
            "decoders": decoders,
            "total_attached": sum(len(v) for v in self._attachments.values()),
            "total_crashes": sum(self._crashes.values()),
            "slow_feed_threshold_ms": SLOW_FEED_S * 1000,
            "uptime_s": round(time.monotonic() - self._started_at, 1),
        }

    _started_at: float = field(default_factory=time.monotonic, repr=False)

    def reset(self) -> None:
        self._attachments.clear()
        self._crashes.clear()
        self._last_error.clear()
        self._started_at = time.monotonic()


_supervisor: PluginSupervisor | None = None


def get_supervisor() -> PluginSupervisor:
    global _supervisor
    if _supervisor is None:
        _supervisor = PluginSupervisor()
    return _supervisor


__all__ = ["PluginSupervisor", "SLOW_FEED_S", "get_supervisor"]
