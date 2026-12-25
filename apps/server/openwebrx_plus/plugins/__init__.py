"""Plugins module — decoder plugin SDK + registry (ADR-003).

Importing this package registers every bundled decoder: in-process
ADS-B/AIS/dump978/CW/FT8/rtty/psk31/sstv/olivia/wspr/ax25/jt65/jt9/
fax/acars/dab/atc plus the subprocess dump1090 plugin. (Slice-68:
the 12 audio-band decoders below existed and were unit-tested but were
never imported here, so they were not registered at runtime — only
6 of 18 appeared in GET /api/decoders. Import-everything is the fix;
the registry test pins the full set.)
"""

from .acars import AcarsDecoderPlugin  # noqa: F401  (registers itself)
from .adsb import AdsbDecoderPlugin  # noqa: F401  (registers itself)
from .ais import AisDecoderPlugin  # noqa: F401  (registers itself)
from .atc import AtcDecoderPlugin  # noqa: F401  (registers itself)
from .ax25 import Ax25DecoderPlugin  # noqa: F401  (registers itself)
from .base import (  # noqa: F401
    DecoderAlreadyAttached,
    DecoderAttachContext,
    DecoderAttachError,
    DecoderBinaryMissing,
    DecoderManifest,
    DecoderPlugin,
    TapPoint,
)
from .cw import CwDecoderPlugin  # noqa: F401  (registers itself)
from .dab import DabDecoderPlugin  # noqa: F401  (registers itself)
from .dump978 import Dump978Plugin  # noqa: F401  (registers itself)
from .dump1090 import Dump1090Plugin  # noqa: F401  (registers itself)
from .fax import FaxDecoderPlugin  # noqa: F401  (registers itself)
from .ft8 import FT8DecoderPlugin  # noqa: F401  (registers itself)
from .jt9 import Jt9DecoderPlugin  # noqa: F401  (registers itself)
from .jt65 import Jt65DecoderPlugin  # noqa: F401  (registers itself)
from .olivia import OliviaDecoderPlugin  # noqa: F401  (registers itself)
from .psk31 import Psk31DecoderPlugin  # noqa: F401  (registers itself)
from .registry import DecoderRegistry, decoder_registry  # noqa: F401
from .rtty import RttyDecoderPlugin  # noqa: F401  (registers itself)
from .sstv import SstvDecoderPlugin  # noqa: F401  (registers itself)
from .subprocess import (  # noqa: F401
    PluginRunner,
    SubprocessDecoderPlugin,
    SubprocessSpec,
    iq_to_bytes,
)
from .wspr import WsprDecoderPlugin  # noqa: F401  (registers itself)

# External decoder plugins via entry points (slice-76; failures logged, not fatal).
decoder_registry.discover()

__all__ = [
    "AcarsDecoderPlugin",
    "AdsbDecoderPlugin",
    "AisDecoderPlugin",
    "AtcDecoderPlugin",
    "Ax25DecoderPlugin",
    "CwDecoderPlugin",
    "DabDecoderPlugin",
    "DecoderAlreadyAttached",
    "DecoderAttachContext",
    "DecoderAttachError",
    "DecoderBinaryMissing",
    "DecoderManifest",
    "DecoderPlugin",
    "DecoderRegistry",
    "Dump1090Plugin",
    "Dump978Plugin",
    "FT8DecoderPlugin",
    "FaxDecoderPlugin",
    "Jt65DecoderPlugin",
    "Jt9DecoderPlugin",
    "OliviaDecoderPlugin",
    "PluginRunner",
    "Psk31DecoderPlugin",
    "RttyDecoderPlugin",
    "SstvDecoderPlugin",
    "SubprocessDecoderPlugin",
    "SubprocessSpec",
    "TapPoint",
    "WsprDecoderPlugin",
    "decoder_registry",
    "iq_to_bytes",
]
