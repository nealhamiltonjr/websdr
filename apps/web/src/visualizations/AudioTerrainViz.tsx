/** AudioTerrainViz — 3D terrain of post-demod audio spectrum (slice-133).
 *
 *  Subscribes to the session's audioStream (PCM frames from the
 *  AudioChain), FFTs each 256-sample window into a scrolling
 *  freq×time grid, and renders it as an orbitable WebGL surface.
 *  Reference look: TRXdeck-style "audio terrain" (height = level,
 *  newest audio at the front edge). Drag to orbit, wheel to zoom.
 *  Opus sessions are skipped (terrain needs decoded PCM; the
 *  AudioPlayer's WebCodecs path is separate) — documented v1 limit.
 */

import { onCleanup, onMount, Show, createSignal } from 'solid-js';
import { receiverRegistry } from '../sessions/ReceiverSession';
import { registerViz, type VizProps } from './registry';
import { AudioSpectrumHistory } from '../lib/audioSpectrum';
import { AutoRanger } from '../lib/webgl2/autoRange';
import { TerrainRenderer } from '../lib/webgl2/TerrainRenderer';
import { userSettings } from '../lib/userSettingsStore';

export interface AudioTerrainConfig {
  /** Highest audio frequency shown, Hz (default 2000). */
  maxFreqHz?: number;
}

const DEFAULTS: Required<AudioTerrainConfig> = {
  maxFreqHz: 2000,
};

function AudioTerrainViz(props: VizProps): import('solid-js').JSX.Element {
  let canvasRef: HTMLCanvasElement | undefined;
  const [failed, setFailed] = createSignal(false);
  const cfg = { ...DEFAULTS, ...(props.config ?? {}) };

  onMount(() => {
    if (!canvasRef) return;
    let renderer: TerrainRenderer | null = null;
    try {
      const disp = userSettings()?.display;
      renderer = new TerrainRenderer(canvasRef, {
        colorMap: disp?.waterfall_colormap ?? 'viridis',
      });
    } catch (e) {
      console.warn('[AudioTerrainViz] WebGL2 unavailable', e);
      setFailed(true);
      return;
    }
    const session = receiverRegistry.getOrCreate(props.receiverId);
    const history = new AudioSpectrumHistory(cfg.maxFreqHz, 64);
    const ranger = new AutoRanger(-100, -20);
    const unsub = session.audioStream.subscribe((frame) => {
      if (frame.codec !== 'pcm' || frame.samples.length === 0) return;
      if (history.pushSamples(frame.samples, frame.sampleRate)) {
        const snap = history.snapshot();
        if (snap.rows < 2 || snap.cols < 2) return;
        const range = ranger.update(snap.data);
        renderer?.setSurface(snap.data, snap.cols, snap.rows, range.minDb, range.maxDb);
      }
    });

    // Orbit controls: drag = yaw/pitch, wheel = zoom.
    let dragging = false;
    let lastX = 0;
    let lastY = 0;
    const onDown = (e: PointerEvent) => {
      dragging = true;
      lastX = e.clientX;
      lastY = e.clientY;
      canvasRef?.setPointerCapture(e.pointerId);
    };
    const onMove = (e: PointerEvent) => {
      if (!dragging) return;
      renderer?.rotate((e.clientX - lastX) * 0.01, (e.clientY - lastY) * 0.01);
      lastX = e.clientX;
      lastY = e.clientY;
    };
    const onUp = () => {
      dragging = false;
    };
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      renderer?.zoom(e.deltaY < 0 ? 1.12 : 0.89);
    };
    canvasRef.addEventListener('pointerdown', onDown);
    canvasRef.addEventListener('pointermove', onMove);
    canvasRef.addEventListener('pointerup', onUp);
    canvasRef.addEventListener('pointercancel', onUp);
    canvasRef.addEventListener('wheel', onWheel, { passive: false });

    onCleanup(() => {
      unsub();
      canvasRef?.removeEventListener('pointerdown', onDown);
      canvasRef?.removeEventListener('pointermove', onMove);
      canvasRef?.removeEventListener('pointerup', onUp);
      canvasRef?.removeEventListener('pointercancel', onUp);
      canvasRef?.removeEventListener('wheel', onWheel);
      renderer?.dispose();
    });
  });

  return (
    <div class="relative h-full w-full overflow-hidden bg-base-950">
      <canvas
        ref={canvasRef}
        class="h-full w-full cursor-grab touch-none active:cursor-grabbing"
        title="Audio terrain — drag to orbit, scroll to zoom"
      />
      <Show when={failed()}>
        <div class="absolute inset-0 flex items-center justify-center font-mono text-xs text-rose-300">
          WebGL2 unavailable — 3D terrain needs a WebGL2-capable browser
        </div>
      </Show>
      <div class="pointer-events-none absolute bottom-1 left-2 font-mono text-[10px] text-base-400">
        audio terrain · 0–{cfg.maxFreqHz} Hz · drag to orbit
      </div>
    </div>
  );
}

registerViz({
  type: 'audio-terrain-3d',
  displayName: 'Audio Terrain 3D',
  icon: 'mountain',
  defaultWidth: 640,
  defaultHeight: 320,
  minWidth: 480,
  minHeight: 240,
  live: true,
  component: AudioTerrainViz,
});
