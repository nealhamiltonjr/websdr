// @vitest-environment node
/** DSP bus — decoupled "patch this receiver's DSP params" channel
 *  (slice-157, mirroring tuneBus). Viz components (aperture drag)
 *  call requestDSPPatch(); the main route registers the single
 *  handler that forwards to the session's setDSPParams control.
 *  Popouts register no handler — requests degrade gracefully. */

import type { DSPParams } from '../lib/api';

type DSPHandler = (receiverId: string, patch: Partial<DSPParams>) => void;

let handler: DSPHandler | null = null;

/** Register the (single) DSP handler. Returns an unregister function. */
export function registerDSPHandler(fn: DSPHandler): () => void {
  handler = fn;
  return () => {
    if (handler === fn) handler = null;
  };
}

/** Request a DSP param patch from anywhere in the app. */
export function requestDSPPatch(receiverId: string, patch: Partial<DSPParams>): void {
  if (handler) {
    handler(receiverId, patch);
    return;
  }
  console.info('[dspBus] no handler registered; ignoring DSP patch', {
    receiverId,
    patch,
  });
}
