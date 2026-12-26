/** Auto-scale layout engine (slice-135, core plugin).
 *
 *  Pure sizing math for the workspace: given a container size and
 *  per-panel min/preferred sizes, compute target panel sizes that
 *  (a) grant preferred sizes when space allows, (b) shrink
 *  proportionally when it doesn't, and (c) never go below minima
 *  (overflow is left to the dock layout to clip/scroll). Width and
 *  height are solved independently. WorkspaceManager applies the
 *  targets via dockview setSize on spawn and container resize —
 *  users never hand-drag splitters to make scopes readable again.
 */

export interface PanelSizeSpec {
  id: string;
  minWidth: number;
  minHeight: number;
  preferredWidth: number;
  preferredHeight: number;
}

export interface PanelSize {
  width: number;
  height: number;
}

function solveAxis(available: number, specs: { min: number; pref: number }[]): number[] {
  if (specs.length === 0) return [];
  const totalPref = specs.reduce((s, x) => s + x.pref, 0);
  if (totalPref <= available) {
    return specs.map((x) => x.pref);
  }
  // Proportional shrink with iterative min-clamping (water-filling).
  const out = specs.map((x) => x.pref);
  let active = specs.map((_, i) => i);
  let remaining = available;
  for (let iter = 0; iter < specs.length + 1 && active.length > 0; iter++) {
    const activePref = active.reduce((s, i) => s + specs[i].pref, 0);
    if (activePref <= 0) break;
    const scale = remaining / activePref;
    let clampedAny = false;
    const nextActive: number[] = [];
    for (const i of active) {
      const scaled = specs[i].pref * scale;
      if (scaled < specs[i].min) {
        out[i] = specs[i].min;
        remaining -= specs[i].min;
        clampedAny = true;
      } else {
        out[i] = scaled;
        nextActive.push(i);
      }
    }
    active = nextActive;
    if (!clampedAny) break;
    if (remaining <= 0) {
      for (const i of active) out[i] = specs[i].min;
      break;
    }
  }
  return out.map((v) => Math.round(v));
}

export function computePanelSizes(
  containerWidth: number,
  containerHeight: number,
  specs: PanelSizeSpec[],
): Map<string, PanelSize> {
  const widths = solveAxis(
    containerWidth,
    specs.map((s) => ({ min: s.minWidth, pref: s.preferredWidth })),
  );
  const heights = solveAxis(
    containerHeight,
    specs.map((s) => ({ min: s.minHeight, pref: s.preferredHeight })),
  );
  const out = new Map<string, PanelSize>();
  specs.forEach((s, i) => {
    out.set(s.id, { width: widths[i], height: heights[i] });
  });
  return out;
}
