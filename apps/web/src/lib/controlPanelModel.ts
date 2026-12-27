/** Pure helpers for the left control panel (slice-150, TRXdeck-style
 *  configuration surface): digit-grouped frequency readout, filter
 *  width presets, wheel-step persistence, and bookmarks storage.
 *  DOM/storage touches are guarded so the module stays node-safe
 *  in tests (localStorage may be absent). */

import { tuneStepHz } from '../visualizations/freqAxis';

/** "07.027.200" — MHz zero-padded to 2 digits, then kHz/Hz groups
 *  of 3 separated by dots (TRXdeck-style digit readout). */
export function formatFreqDigits(hz: number): string {
  const whole = Math.max(0, Math.round(hz));
  // Pad to at least 8 digits so the MHz group has 2 digits ("07").
  const digits = String(whole).padStart(8, '0');
  const groups: string[] = [];
  for (let i = digits.length; i > 0; i -= 3) {
    groups.unshift(digits.slice(Math.max(0, i - 3), i));
  }
  return groups.join('.');
}

/** Filter-width preset buttons (Hz), TRXdeck-style grid. */
export const FILTER_PRESETS: readonly number[] = [
  1800, 2200, 2400, 2600, 2800, 3000, 3200, 3400, 3600,
];

/** Symmetric DSP cuts for a preset width (mode-relative offsets). */
export function filterWidthToCuts(widthHz: number): {
  low_cut_hz: number;
  high_cut_hz: number;
} {
  const half = Math.round(widthHz / 2);
  return { low_cut_hz: -half, high_cut_hz: half };
}

/** Current filter width from DSP params, or null when unset/wide. */
export function currentFilterWidth(
  p: { low_cut_hz: number | null; high_cut_hz: number | null } | undefined,
): number | null {
  if (!p || p.low_cut_hz == null || p.high_cut_hz == null) return null;
  return p.high_cut_hz - p.low_cut_hz;
}

// ---- Wheel step (slice-149/150) -------------------------------------------

const WHEEL_STEP_KEY = 'owrx-wheel-step-hz';

/** Explicit wheel-step choices offered in the panel (Hz per notch). */
export const WHEEL_STEP_OPTIONS: readonly number[] = [1, 5, 10, 25, 50, 100, 500, 1000];

export function getStoredWheelStepHz(): number | null {
  try {
    const raw = localStorage.getItem(WHEEL_STEP_KEY);
    if (!raw) return null;
    const v = Number(raw);
    return Number.isFinite(v) && v > 0 ? v : null;
  } catch {
    return null;
  }
}

export function setStoredWheelStepHz(hz: number | null): void {
  try {
    if (hz == null) localStorage.removeItem(WHEEL_STEP_KEY);
    else localStorage.setItem(WHEEL_STEP_KEY, String(hz));
  } catch {
    /* storage unavailable — step falls back to mode default */
  }
}

/** Effective wheel step: explicit panel choice, else mode default. */
export function getWheelStepHz(mode: string | undefined | null): number {
  return getStoredWheelStepHz() ?? tuneStepHz(mode);
}

// ---- Bookmarks --------------------------------------------------------------

export interface Bookmark {
  receiverId: string;
  frequencyHz: number;
  mode: string;
  label: string;
  savedAt: number;
}

const BOOKMARKS_KEY = 'owrx-bookmarks';

export function loadBookmarks(): Bookmark[] {
  try {
    const raw = localStorage.getItem(BOOKMARKS_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw) as unknown;
    if (!Array.isArray(parsed)) return [];
    return parsed.filter(
      (b): b is Bookmark =>
        !!b &&
        typeof b === 'object' &&
        typeof (b as Bookmark).receiverId === 'string' &&
        typeof (b as Bookmark).frequencyHz === 'number',
    );
  } catch {
    return [];
  }
}

export function saveBookmarks(list: readonly Bookmark[]): void {
  try {
    localStorage.setItem(BOOKMARKS_KEY, JSON.stringify(list.slice(0, 50)));
  } catch {
    /* storage unavailable — bookmarks become session-local */
  }
}

export function addBookmark(list: readonly Bookmark[], bm: Bookmark): Bookmark[] {
  const deduped = list.filter(
    (b) =>
      !(
        b.receiverId === bm.receiverId &&
        b.frequencyHz === bm.frequencyHz &&
        b.mode === bm.mode
      ),
  );
  return [bm, ...deduped].slice(0, 50);
}
