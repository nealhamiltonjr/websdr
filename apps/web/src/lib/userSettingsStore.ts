/** Shared user-settings store (slice-71).
 *
 *  One signal holding the server-persisted UserSettings, loaded once at
 *  boot and updated whenever the Settings panel saves. Consumers that
 *  previously ignored persisted settings (theme, spectrum averaging /
 *  peak-hold) subscribe here instead of fetching privately — a setting
 *  that isn't read by its consumers is a dead setting, which is how the
 *  audit found theme/averaging/peak-hold unapplied.
 */

import { createSignal } from 'solid-js';

import { api, type UserSettings } from './api';

const [settings, setSettings] = createSignal<UserSettings | null>(null);

export { settings as userSettings };

let loadPromise: Promise<UserSettings | null> | null = null;

/** Load settings from the server once (deduped); failures resolve null
 *  and consumers fall back to their own defaults. */
export function loadUserSettings(): Promise<UserSettings | null> {
  if (!loadPromise) {
    loadPromise = api
      .getUserSettings()
      .then((s) => {
        setSettings(s);
        return s;
      })
      .catch(() => null);
  }
  return loadPromise;
}

/** Publish a freshly saved settings object (Settings panel after PUT/reset). */
export function publishUserSettings(next: UserSettings): void {
  setSettings(next);
  loadPromise = Promise.resolve(next);
}
