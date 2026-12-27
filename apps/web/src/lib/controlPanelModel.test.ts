// @vitest-environment node
import { describe, it, expect } from 'vitest';
import {
  addBookmark,
  currentFilterWidth,
  filterWidthToCuts,
  formatFreqDigits,
  getWheelStepHz,
  modeDefaultWidthHz,
  setStoredWheelStepHz,
  type Bookmark,
} from './controlPanelModel';

describe('controlPanelModel (slice-150)', () => {
  it('formats the digit readout TRXdeck-style', () => {
    expect(formatFreqDigits(7_027_200)).toBe('07.027.200');
    expect(formatFreqDigits(14_205_000)).toBe('14.205.000');
    expect(formatFreqDigits(145_500_000)).toBe('145.500.000');
    expect(formatFreqDigits(1_090_000_000)).toBe('1.090.000.000');
    expect(formatFreqDigits(0)).toBe('00.000.000');
  });

  it('filter presets anchor per mode (slice-152); width round-trips', () => {
    expect(filterWidthToCuts(2800)).toEqual({ low_cut_hz: -1400, high_cut_hz: 1400 });
    expect(filterWidthToCuts(2800, 'USB')).toEqual({ low_cut_hz: 150, high_cut_hz: 2950 });
    expect(filterWidthToCuts(2800, 'LSB')).toEqual({ low_cut_hz: -2950, high_cut_hz: -150 });
    expect(filterWidthToCuts(500, 'CW')).toEqual({ low_cut_hz: 600, high_cut_hz: 1100 });
    expect(currentFilterWidth(filterWidthToCuts(2800, 'USB'))).toBe(2800);
    expect(currentFilterWidth(undefined)).toBeNull();
    expect(currentFilterWidth({ low_cut_hz: null, high_cut_hz: 1400 })).toBeNull();
    expect(modeDefaultWidthHz('USB')).toBe(2700);
    expect(modeDefaultWidthHz('CW')).toBe(300);
  });

  it('wheel step falls back to mode step without storage (node)', () => {
    setStoredWheelStepHz(null);
    expect(getWheelStepHz('CW')).toBe(10);
    expect(getWheelStepHz('USB')).toBe(25);
  });

  it('bookmarks dedupe on (receiver, freq, mode) and cap at 50', () => {
    const bm = (hz: number): Bookmark => ({
      receiverId: 'rx-1',
      frequencyHz: hz,
      mode: 'USB',
      label: String(hz),
      savedAt: 1,
    });
    let list = addBookmark([], bm(100));
    list = addBookmark(list, bm(100));
    expect(list).toHaveLength(1);
    list = addBookmark(list, bm(200));
    expect(list).toHaveLength(2);
    expect(list[0].frequencyHz).toBe(200);
  });
});
