/** Theme resolution/application (slice-71).
 *
 *  The persisted setting is 'dark' | 'light' | 'system'; the applied
 *  theme is set as `data-theme` on <html> and the token overrides in
 *  styles/globals.css do the rest (Tailwind utilities reference the
 *  --color-* variables, Dockview tokens map onto them). Previously the
 *  theme setting was persisted but never applied anywhere.
 */

export type ThemeSetting = 'dark' | 'light' | 'system';

export function resolveTheme(setting: ThemeSetting, prefersDark: boolean): 'dark' | 'light' {
  if (setting === 'system') return prefersDark ? 'dark' : 'light';
  return setting;
}

let currentSetting: ThemeSetting = 'dark';
let listenerInstalled = false;

function applyResolved(): void {
  if (typeof document === 'undefined') return;
  const prefersDark =
    typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      ? window.matchMedia('(prefers-color-scheme: dark)').matches
      : true;
  document.documentElement.dataset.theme = resolveTheme(currentSetting, prefersDark);
}

/** Apply a user theme setting now (and follow OS changes while in system). */
export function applyThemeSetting(setting: ThemeSetting): void {
  currentSetting = setting;
  applyResolved();
  if (
    !listenerInstalled &&
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function'
  ) {
    listenerInstalled = true;
    window
      .matchMedia('(prefers-color-scheme: dark)')
      .addEventListener?.('change', () => {
        if (currentSetting === 'system') applyResolved();
      });
  }
}
