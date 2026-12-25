"""Decoder registry completeness — every bundled decoder must be live.

Regression pin for the slice-68 audit finding: 12 decoder modules
(rtty/psk31/sstv/olivia/wspr/ax25/jt65/jt9/fax/acars/dab/atc) existed
and were unit-tested in isolation but were never imported by
``openwebrx_plus.plugins``, so ``GET /api/decoders`` listed only 6 of
18. Registration happens by import side-effect; this test fails loudly
if a future decoder module is added without being wired in.
"""

from __future__ import annotations

import openwebrx_plus.plugins  # noqa: F401  (import registers bundled decoders)
from openwebrx_plus.plugins.registry import decoder_registry

EXPECTED_DECODERS = {
    "acars",
    "adsb",
    "ais",
    "atc",
    "ax25",
    "cw",
    "dab",
    "dump1090",
    "dump978",
    "fax",
    "ft8",
    "jt65",
    "jt9",
    "olivia",
    "psk31",
    "rtty",
    "sstv",
    "wspr",
}


def test_all_bundled_decoders_registered() -> None:
    names = {m.name for m in decoder_registry.manifests()}
    assert names == EXPECTED_DECODERS


def test_every_registered_decoder_instantiates() -> None:
    for name in EXPECTED_DECODERS:
        plugin = decoder_registry.create(name)
        assert plugin.manifest.name == name
        assert plugin.status() is not None
