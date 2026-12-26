/** Bandplan segments for the waterfall strip (slice-136).
 *
 *  Static allocation data (ham bands + major broadcast segments),
 *  rendered as a colour strip under the waterfall (reference-client
 *  pattern: TRXdeck/sdroxide bandplan overlays). Pure data + helpers,
 *  unit-tested; seasons/regional variations intentionally omitted.
 */

export type BandKind = 'ham' | 'broadcast' | 'other';

export interface BandSegment {
  loHz: number;
  hiHz: number;
  label: string;
  kind: BandKind;
  /** CSS background for the strip block. */
  color: string;
}

const HAM = '#92400e';
const BC = '#1e3a5f';
const OTHER = '#334155';

export const BAND_SEGMENTS: BandSegment[] = [
  { loHz: 530_000, hiHz: 1_710_000, label: 'MW', kind: 'broadcast', color: BC },
  { loHz: 1_800_000, hiHz: 2_000_000, label: '160m', kind: 'ham', color: HAM },
  { loHz: 3_500_000, hiHz: 4_000_000, label: '80m', kind: 'ham', color: HAM },
  { loHz: 5_330_000, hiHz: 5_410_000, label: '60m', kind: 'ham', color: HAM },
  { loHz: 7_000_000, hiHz: 7_300_000, label: '40m', kind: 'ham', color: HAM },
  { loHz: 9_400_000, hiHz: 9_900_000, label: '31m BC', kind: 'broadcast', color: BC },
  { loHz: 11_600_000, hiHz: 12_100_000, label: '25m BC', kind: 'broadcast', color: BC },
  { loHz: 14_000_000, hiHz: 14_350_000, label: '20m', kind: 'ham', color: HAM },
  { loHz: 15_100_000, hiHz: 15_800_000, label: '19m BC', kind: 'broadcast', color: BC },
  { loHz: 21_000_000, hiHz: 21_450_000, label: '15m', kind: 'ham', color: HAM },
  { loHz: 21_450_000, hiHz: 21_850_000, label: '13m BC', kind: 'broadcast', color: BC },
  { loHz: 28_000_000, hiHz: 29_700_000, label: '10m', kind: 'ham', color: HAM },
  { loHz: 50_000_000, hiHz: 54_000_000, label: '6m', kind: 'ham', color: HAM },
  { loHz: 88_000_000, hiHz: 108_000_000, label: 'FM BC', kind: 'broadcast', color: BC },
  { loHz: 144_000_000, hiHz: 148_000_000, label: '2m', kind: 'ham', color: HAM },
  { loHz: 430_000_000, hiHz: 450_000_000, label: '70cm', kind: 'other', color: OTHER },
];

export interface PlacedSegment extends BandSegment {
  /** Fraction of axis width where the (clipped) segment starts. */
  leftFrac: number;
  /** Fraction of axis width the (clipped) segment occupies. */
  widthFrac: number;
}

/** Clip segments to an axis window [loHz, hiHz] as width fractions.
 *  ``fracOf`` maps Hz → 0..1 across the window (linear axis). */
export function placeSegments(
  segments: BandSegment[],
  loHz: number,
  hiHz: number,
): PlacedSegment[] {
  if (hiHz <= loHz) return [];
  const span = hiHz - loHz;
  const out: PlacedSegment[] = [];
  for (const seg of segments) {
    const lo = Math.max(seg.loHz, loHz);
    const hi = Math.min(seg.hiHz, hiHz);
    if (hi <= lo) continue;
    out.push({
      ...seg,
      leftFrac: (lo - loHz) / span,
      widthFrac: (hi - lo) / span,
    });
  }
  return out;
}
