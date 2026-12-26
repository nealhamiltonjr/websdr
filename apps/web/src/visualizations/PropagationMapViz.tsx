/** PropagationMapViz — WSPR/FT8 spot heat-map (slice-139).
 *
 *  sdroxide's propagation heat-map, adapted to our decoder events:
 *  every wspr/ft8 spot folds into its 4-char Maidenhead cell; circle
 *  size = spot count in this session. Data appears when the wspr or
 *  ft8 decoder is attached and decodes (tune 14.0956 MHz WSPR /
 *  14.074 MHz FT8 dial). Map glue mirrors MapViz (lazy maplibre,
 *  demotiles fallback banner, header attach/fit controls).
 */

import {
  createEffect,
  createSignal,
  onCleanup,
  onMount,
  Show,
  For,
  type JSX,
} from 'solid-js';
import { receiverRegistry } from '../sessions/ReceiverSession';
import { api, ApiError } from '../lib/api';
import {
  aggregateSpots,
  spotFeatures,
  spotFromEnvelope,
  type SpotPoint,
} from '../lib/spotsHeat';
import { registerViz, type VizProps } from './registry';

const DEMOTILES_STYLE = 'https://demotiles.maplibre.org/style.json';
const SPOT_DECODERS = ['wspr', 'ft8'] as const;

interface MaplibreMap {
  addSource(id: string, src: unknown): void;
  addLayer(layer: unknown): void;
  getSource(id: string): { setData(d: unknown): void } | undefined;
  on(event: string, handler: (e: { error?: Error }) => void): void;
  off(event: string, handler: (e: { error?: Error }) => void): void;
  remove(): void;
  fitBounds(bounds: [[number, number], [number, number]], opts?: unknown): void;
}

async function loadMaplibre(): Promise<typeof import('maplibre-gl') | null> {
  try {
    return await import('maplibre-gl');
  } catch {
    return null;
  }
}

function PropagationMapViz(props: VizProps): JSX.Element {
  const [spots, setSpots] = createSignal<SpotPoint[]>([]);
  const [attached, setAttached] = createSignal<string[]>([]);
  const [busy, setBusy] = createSignal(false);
  const [error, setError] = createSignal<string | null>(null);
  const [mapReady, setMapReady] = createSignal(false);
  const [tilesFailed, setTilesFailed] = createSignal<string | null>(null);

  let container: HTMLDivElement | undefined;
  let map: MaplibreMap | null = null;
  const sourceId = 'spots-heat';
  const layerId = 'spots-heat-layer';

  const cells = () => aggregateSpots(spots());
  const totalSpots = () => spots().length;

  const refreshStatus = async (): Promise<void> => {
    try {
      const decoders = await api.listReceiverDecoders(props.receiverId);
      setAttached(
        decoders.map((d) => d.name).filter((n) => (SPOT_DECODERS as readonly string[]).includes(n)),
      );
      setError(null);
    } catch (e) {
      if (e instanceof ApiError) setError(e.detail);
    }
  };

  const toggleDecoder = async (name: string): Promise<void> => {
    setBusy(true);
    setError(null);
    try {
      if (attached().includes(name)) {
        await api.detachDecoder(props.receiverId, name);
        setAttached(attached().filter((n) => n !== name));
      } else {
        await api.attachDecoder(props.receiverId, name);
        setAttached([...attached(), name]);
      }
    } catch (e) {
      setError(e instanceof ApiError ? e.detail : String(e));
    } finally {
      setBusy(false);
    }
  };

  const fitToCells = (): void => {
    if (!map) return;
    const cs = cells();
    if (cs.length === 0) return;
    let minLon = 180, maxLon = -180, minLat = 90, maxLat = -90;
    for (const c of cs) {
      minLon = Math.min(minLon, c.lon);
      maxLon = Math.max(maxLon, c.lon);
      minLat = Math.min(minLat, c.lat);
      maxLat = Math.max(maxLat, c.lat);
    }
    map.fitBounds([[minLon, minLat], [maxLon, maxLat]], { padding: 60, maxZoom: 10 });
  };

  onMount(() => {
    const session = receiverRegistry.getOrCreate(props.receiverId);
    const unsub = session.decoderStream.subscribe((env) => {
      const p = spotFromEnvelope(env);
      if (!p) return;
      setSpots((prev) => (prev.length > 2000 ? [...prev.slice(-1500), p] : [...prev, p]));
    });
    void refreshStatus();
    const statusTimer = setInterval(() => void refreshStatus(), 10_000);

    void (async () => {
      const ml = (await loadMaplibre()) as unknown as {
        Map: new (opts: Record<string, unknown>) => MaplibreMap;
      } | null;
      if (!ml || container === undefined) {
        setTilesFailed('maplibre unavailable — install maplibre-gl to enable the map');
        return;
      }
      try {
        map = new ml.Map({
          container,
          style: DEMOTILES_STYLE,
          center: [10, 45],
          zoom: 2,
          attributionControl: true,
        });
        const errorHandler = (e: { error?: Error }): void => {
          const err = e?.error;
          if (err && (err.message.includes('style') || err.message.includes('Network') || err.message.includes('tile'))) {
            setTilesFailed(`tiles unavailable (${err.message})`);
          }
        };
        map.on('error', errorHandler);
        map.on('load', () => {
          if (!map) return;
          map.addSource(sourceId, {
            type: 'geojson',
            data: { type: 'FeatureCollection', features: [] },
          });
          map.addLayer({
            id: layerId,
            type: 'circle',
            source: sourceId,
            paint: {
              'circle-radius': ['get', 'radius'],
              'circle-color': [
                'interpolate',
                ['linear'],
                ['get', 'count'],
                1, '#38bdf8',
                5, '#f59e0b',
                20, '#f43f5e',
              ],
              'circle-opacity': 0.55,
              'circle-stroke-color': '#ffffff',
              'circle-stroke-width': 1,
              'circle-stroke-opacity': 0.6,
            },
          });
          setMapReady(true);
        });
        onCleanup(() => {
          map?.off('error', errorHandler);
          map?.remove();
          map = null;
        });
      } catch (e) {
        setTilesFailed(`maplibre init failed: ${e instanceof Error ? e.message : String(e)}`);
      }
    })();

    onCleanup(() => {
      unsub();
      clearInterval(statusTimer);
    });
  });

  createEffect(() => {
    if (!map || !mapReady()) return;
    const source = map.getSource(sourceId);
    if (!source) return;
    source.setData({ type: 'FeatureCollection', features: spotFeatures(cells()) });
  });

  const decoderButton = (name: (typeof SPOT_DECODERS)[number]) => (
    <button
      type="button"
      disabled={busy()}
      class={`rounded px-1.5 py-0.5 text-[10px] disabled:opacity-50 ${
        attached().includes(name)
          ? 'bg-rose-450/15 text-rose-450 hover:bg-rose-450/25'
          : 'bg-amber-450/20 text-amber-450 hover:bg-amber-450/30'
      }`}
      onClick={() => void toggleDecoder(name)}
      title={attached().includes(name) ? `Detach ${name}` : `Attach ${name}`}
    >
      {attached().includes(name) ? `− ${name}` : `+ ${name}`}
    </button>
  );

  return (
    <div class="relative flex h-full w-full flex-col bg-base-900">
      <div class="flex h-9 shrink-0 items-center justify-between border-b border-base-800 px-2">
        <div class="flex items-center gap-2 text-[10px] text-base-300 font-mono">
          <span class="text-cyan-450">PROPAGATION</span>
          <Show when={totalSpots() > 0}>
            <span class="rounded bg-base-800 px-1">{totalSpots()} spots</span>
            <span class="rounded bg-base-800 px-1">{cells().length} grids</span>
          </Show>
        </div>
        <div class="flex items-center gap-1">
          <For each={[...SPOT_DECODERS]}>{(name) => decoderButton(name)}</For>
          <button
            type="button"
            class="rounded bg-base-800 px-1.5 py-0.5 text-[10px] text-base-200 hover:bg-base-700 disabled:opacity-40"
            disabled={!mapReady() || cells().length === 0}
            onClick={fitToCells}
            title="Fit view to all spot cells"
          >
            fit
          </button>
        </div>
      </div>
      <Show when={error()}>
        <div class="shrink-0 bg-rose-450/10 px-2 py-0.5 text-[10px] text-rose-350">
          {error()}
        </div>
      </Show>
      <div class="relative min-h-0 flex-1">
        <div ref={container} class="absolute inset-0" />
        <Show when={tilesFailed()}>
          <div class="absolute left-0 right-0 top-0 z-10 bg-amber-450/10 px-2 py-1 text-[10px] text-amber-450">
            {tilesFailed()}
          </div>
        </Show>
        <Show when={totalSpots() === 0}>
          <div class="pointer-events-none absolute inset-0 flex flex-col items-center justify-center gap-2 px-4 text-center text-[10px] text-base-400">
            <span>no decoded spots yet</span>
            <span class="text-base-500">
              attach wspr/ft8 above, then tune 14.0956 MHz (WSPR) or 14.074 MHz (FT8 dial)
            </span>
          </div>
        </Show>
      </div>
    </div>
  );
}

registerViz({
  type: 'propagation-map',
  displayName: 'Propagation Map',
  icon: 'globe',
  defaultWidth: 540,
  defaultHeight: 360,
  live: true,
  component: PropagationMapViz,
});

export default PropagationMapViz;
