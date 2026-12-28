/** Visualization registry pin + mechanics (slice-93, viz plugin kind).
 *
 *  Mirrors the server-side decoder registry pin: an unimported builtin
 *  is a dead visualization. The builtin components themselves are
 *  browser-bound (workers, canvas, maplibre) and cannot execute in
 *  the node test env, so the pin is source-level: builtins.ts must
 *  import exactly the expected modules, and each of those modules
 *  must register exactly the expected viz type. The registry
 *  mechanics (register/list/metadata/unregister) are exercised live
 *  with a fake component.
 */
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { describe, expect, it } from 'vitest';

import {
  getViz,
  listVizMetadata,
  registerViz,
  unregisterViz,
  type VizComponent,
} from './registry';

const HERE = dirname(fileURLToPath(import.meta.url));

const EXPECTED_MODULES = [
  'AircraftListViz',
  'AudioTerrainViz',
  'AircraftMapViz',
  'DabServiceListViz',
  'DigiMessageListViz',
  'FrequencyCounterViz',
  'ImageViz',
  'PacketListViz',
  'PropagationMapViz',
  'SMeterViz',
  'Spectrum3DViz',
  'SpectrumCascadeViz',
  'SpectrumViz',
  'TextStreamViz',
  'VesselListViz',
  'VesselMapViz',
  'WaterfallViz',
].sort();

const EXPECTED_TYPES = [
  'aircraft-list',
  'audio-terrain-3d',
  'aircraft-map',
  'dab-service-list',
  'digi-message-list',
  'frequency-counter',
  'image',
  'packet-list',
  'propagation-map',
  'smeter',
  'spectrum',
  'spectrum-3d',
  'spectrum-3d-cascade',
  'textstream',
  'vessel-list',
  'vessel-map',
  'waterfall',
].sort();

describe('builtin visualizations (source pin)', () => {
  it('builtins.ts imports exactly the expected modules', () => {
    const src = readFileSync(join(HERE, 'builtins.ts'), 'utf8');
    const imported = [...src.matchAll(/import '\.\/(\w+)';/g)].map((m) => m[1]).sort();
    expect(imported).toEqual(EXPECTED_MODULES);
  });

  it('each builtin module registers its expected viz type', () => {
    const types: string[] = [];
    for (const mod of EXPECTED_MODULES) {
      const src = readFileSync(join(HERE, `${mod}.tsx`), 'utf8');
      const matches = [...src.matchAll(/registerViz\(\{\s*type: '([^']+)'/g)];
      expect(matches, `${mod} must register exactly one viz`).toHaveLength(1);
      types.push(matches[0][1]);
    }
    expect(types.sort()).toEqual(EXPECTED_TYPES);
  });
});

describe('registry mechanics', () => {
  it('register/unregister round-trips with metadata listing', () => {
    const component = (() => null) as unknown as VizComponent;
    registerViz({
      type: 'test-viz',
      displayName: 'Test Viz',
      icon: null,
      defaultWidth: 320,
      defaultHeight: 200,
      live: false,
      component,
    });
    try {
      expect(getViz('test-viz')?.displayName).toBe('Test Viz');
      const meta = listVizMetadata().find((m) => m.type === 'test-viz');
      expect(meta).toBeDefined();
      expect(meta).not.toHaveProperty('component');
      expect(() => JSON.stringify(meta)).not.toThrow();
    } finally {
      expect(unregisterViz('test-viz')).toBe(true);
    }
    expect(getViz('test-viz')).toBeUndefined();
    expect(unregisterViz('test-viz')).toBe(false);
  });
});
