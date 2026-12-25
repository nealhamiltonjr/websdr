# Plugin SDK v1 (slice-76)

Plugins extend the platform without touching core code. Two kinds ship
today; more kinds (DSP blocks, visualization, themes, AI stages) join
the same manifest/supervisor model as they land.

## Decoder plugins (in-process)

Subclass `openwebrx_plus.plugins.base.DecoderPlugin`, declare a
`DecoderManifest`, register with `@DecoderRegistry.register` (or ship
via entry points — see below):

```python
import numpy as np
from typing import Any, ClassVar
from openwebrx_plus.plugins.base import DecoderManifest, DecoderPlugin
from openwebrx_plus.plugins.registry import DecoderRegistry

@DecoderRegistry.register
class MyDecoder(DecoderPlugin):
    manifest: ClassVar[DecoderManifest] = DecoderManifest(
        name="my-mode",                 # unique registry key
        version="1.0.0",                # your plugin's version
        label="My Mode",
        tap_point="rf_band",            # or "audio_band"
        description="What it decodes",
        required_sample_rate=12_000,    # None = any rate (attach-time check)
        events=("frame", "message"),    # event kinds you emit
    )

    def feed_iq(self, iq: np.ndarray) -> list[dict[str, Any]]:
        """Complex64 IQ chunk → list of event dicts (JSON-serializable)."""
        return []

    def feed_audio(self, pcm: np.ndarray, sample_rate: int) -> list[dict[str, Any]]:
        """Int16 mono audio chunk (audio_band plugins)."""
        return []

    def status(self) -> dict[str, Any]:
        return {"frames_decoded": self._frames}
```

Lifecycle: the session instantiates your class per receiver, calls
`on_attach(DecoderAttachContext)` once, then `feed_iq`/`feed_audio` per
chunk from a dedicated task; `stop()`/`astop()` on detach. Events are
broadcast to that receiver's WebSocket subscribers as
`{"type": "decoder", "decoder": "<name>", "receiverId": ..., "event": {...}}`
and must pass protocol verification upstream of you — the host never
invents decoded text; if your decoder can't verify a frame (CRC etc.),
don't emit it as fact.

Supervision (in-process): the PluginSupervisor times every `feed_iq`
call, counts slow feeds (>50 ms), attachments, and crashes; see
`GET /api/plugins` → `supervisor`. Subprocess decoders supervise
themselves (restart backoff + status via the PluginRunner) and report
through their per-session `status()`.

Manifest `api_version` (currently `1`, `PLUGIN_API_VERSION` in
`plugins/base.py`) is the host/plugin contract version. Bump only on
breaking changes; the host refuses nothing on mismatch in v1 — it
records and warns. Packaged plugins should not raise in `feed_*` for
ordinary bad signals: return no events. Raising ends your decoder task
(the crash is counted and logged, other receivers are unaffected).

### Distribution via entry points

```toml
[project.entry-points."openwebrx_plus.plugins"]
my-mode = "my_package.decoder:MyDecoder"
```

Discovery (`DecoderRegistry.discover()`, run at import) loads each
entry point, skips anything that fails to import or isn't a
`DecoderPlugin` subclass (logged, never fatal), and registers it.
Name collisions with built-ins are skipped.

### Subprocess decoders

For native binaries: subclass/adapter over `PluginRunner`
(`plugins/subprocess.py`) — IQ in on stdin (cs16), NDJSON events on
stdout with a ready handshake, bounded crash-restart. See
`plugins/dump1090.py` for the shipped example.

## Source drivers

Sources follow the older `SourceRegistry` pattern (ADR-004):
`Source` protocol (`spawn(center, rate, gain) → AsyncIterator[cf32]`),
`SourceManifest` with `factory_entrypoint`, discovery via the
`openwebrx_plus.sources` entry-point group. Runtime gain is supported
by implementing `set_runtime_gain` (see `sources/base.py`).

## Audio-stage plugins (slice-89)

Second plugin kind: DSP blocks on the demodulated 8 kHz int16 PCM
path, occupying the session's AI-mode slot. Subclass
`AudioStagePlugin` (`plugins/audio_stages.py`), set `manifest`, and
implement `process(pcm) -> int16`, plus optional `drain()` /
`reset()` for streaming stages:

```python
from openwebrx_plus.plugins.audio_stages import AudioStageManifest, AudioStagePlugin

class MyGate(AudioStagePlugin):
    manifest = AudioStageManifest(
        name="my-gate", version="1.0.0", label="My Gate",
        description="Expander gate for SSB.",
    )
    def process(self, pcm):  # numpy int16 in -> int16 out
        ...
```

External stages register under the `openwebrx_plus.audio_stages`
entry-point group. Select one per deployment with
`DSPSettings.audio_stage` (env `OPENWEBRX_DSP__AUDIO_STAGE=my-gate`);
empty keeps the built-in selection (DeepFilterNet3 when promoted,
else the numpy denoiser). Stages run behind
`SupervisedStageAdapter`: a raising stage degrades to passthrough
audio and is counted in `GET /api/plugins` → `supervisor.audio_stages`
(never a dead stream). The built-in `spectral-subtraction` stage
wraps the numpy Stage-2a denoiser.

## Visualization plugins (frontend, slice-93)

Third plugin kind, browser-side: SolidJS panel components registered
with `registerViz()` from `src/visualizations/registry.ts` (a pure
leaf store). A viz is a component `({receiverId, config, linkedVizIds})`
plus a manifest (type, displayName, icon, default sizes, live flag).
Registration happens at module scope; built-ins are pulled in by
`src/visualizations/builtins.ts` side-effect imports — the same
"unimported = dead" rule as server plugins, pinned by
`visualizations/registry.test.ts`. External viz packages register
from their own module once imported by the app/workbench bundle;
`listVizMetadata()` exposes the serializable catalog (no components)
for tooling. `unregisterViz()` exists for tests/hot-reload parity
with the server registries.

## Testing your plugin

House rule (AGENTS.md): fakes, not mocks. Stand up a fake peer that
speaks the real wire protocol (see `apps/server/tests/fakes/` and
`tests/test_kiwi_driver.py`), drive recorded/synthetic IQ through
`feed_iq`, and assert on decoded events. Every shipped decoder must
register in `plugins/__init__.py` *and* appear in the registry pin
test (`tests/test_decoder_registry.py`) — an unimported plugin is a
dead plugin, however good its unit tests are.

## REST surface (for tooling/UI)

- `GET /api/plugins` — unified catalog: decoder + audio-stage +
  source manifests (with `api_version`) plus live supervisor status.
- `GET /api/decoders` — decoder manifests only.
- `POST /api/receivers/{id}/decoders {"name": ...}` — attach;
  `GET`/`DELETE` same path for status/detach.
