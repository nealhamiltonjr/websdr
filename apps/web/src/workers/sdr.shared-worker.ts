/// <reference lib="webworker" />
/** SharedWorker — single source of truth for SDR WebSocket connections.
 *
 *  One WebSocket per ReceiverSession lives here. The main window and any
 *  popout windows subscribe to a receiverId via postMessage; the worker
 *  fans out received FFT/metadata/audio frames to all subscribers.
 *
 *  Connection lifecycle:
 *    - First subscriber for a receiverId → worker opens the WebSocket
 *    - Last subscriber unsubscribes → worker closes the WebSocket
 *
 *  Binary frame routing (peek at the first 4 bytes for the magic):
 *    - 0x4f465257 ("WRFO") → FFT frame
 *    - 0x41554449 ("AUDI") → Audio frame
 *    - anything else        → log warning, drop
 *
 *  Protocol (client → worker):
 *    { type: 'subscribe', receiverId }
 *    { type: 'unsubscribe', receiverId }
 *    { type: 'control', receiverId, command: 'setFrequency', value: 14_205_000 }
 *    { type: 'cursor', receiverId, hz: number|null, sourceVizId: string }
 *      (slice-6.3: cross-window cursor broadcast — originator skips its own
 *       echo by comparing sourceVizId in attachCrosshair)
 *
 *  Protocol (worker → client):
 *    { type: 'fft', receiverId, data: ArrayBuffer }
 *    { type: 'audio', receiverId, data: ArrayBuffer }
 *    { type: 'metadata', receiverId, data: ReceiverMetadata }
 *    { type: 'decoder', receiverId, data: DecoderEventEnvelope }
 *    { type: 'cursor', receiverId, hz: number|null, sourceVizId: string }
 *    { type: 'open', receiverId }
 *    { type: 'close', receiverId, code, reason }
 *
 *  See ADR-001 § Cross-Window Data Sharing.
 */

import { FFT_HEADER_MAGIC, AUDIO_HEADER_MAGIC } from '@openwebrx-plus/shared-types';

interface ClientMessage {
  type: 'subscribe' | 'unsubscribe' | 'control' | 'cursor';
  receiverId: string;
  command?: string;
  value?: unknown;
  /** Cursor payload (only present when type === 'cursor'). */
  hz?: number | null;
  sourceVizId?: string;
}

// SharedWorker scope: this script runs in a SharedWorkerGlobalScope, which is
// not in the default lib.dom.d.ts. We use a typed alias to `self` for clarity
// and to satisfy the TypeScript compiler when we set onconnect.
type SharedWorkerScope = DedicatedWorkerGlobalScope & {
  onconnect: ((ev: MessageEvent) => void) | null;
};
const workerScope = self as unknown as SharedWorkerScope;

const subscriptions = new Map<string, Set<MessagePort>>();
const sockets = new Map<string, WebSocket>();

/** FNV-1a 32-bit of the receiver id — must match the server's wire
 *  receiverIdHash (slice-126). Frames whose header hash doesn't match
 *  this socket's receiver are dropped (wrong-worker enforcement). */
function fnv1a32(text: string): number {
  let h = 0x811c9dc5;
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i) & 0xff;
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return h;
}
const expectedHash = new Map<string, number>();

function expectedHashFor(receiverId: string): number {
  let h = expectedHash.get(receiverId);
  if (h === undefined) {
    h = fnv1a32(receiverId);
    expectedHash.set(receiverId, h);
  }
  return h;
}
// Slice-125: reconnect bookkeeping. A dead socket with live
// subscriptions tentatively froze that receiver's panels forever
// (one transient close at 04:44 left Heppen stale while the server
// kept streaming) — reopen with backoff while anyone listens.
const reconnectTimers = new Map<string, ReturnType<typeof setTimeout>>();
const reconnectAttempts = new Map<string, number>();
/** Slice-142: terminal close codes — retrying can never succeed.
 *  4401 = receiver-not-found (server) or auth rejected. Without this,
 *  onopen reset the backoff each cycle and a stale subscription to a
 *  deleted receiver retried every ~1 s forever, spamming beacons. */
const TERMINAL_CLOSE_CODES = new Set([4401]);
const terminalReceivers = new Set<string>();

/** Best-effort flight-recorder beacon from worker scope (main-thread
 *  beacon in lib/debugBeacon.ts cannot see worker errors). */
function beacon(level: string, message: string, fields?: Record<string, unknown>): void {
  try {
    void fetch('/api/debug/client-events', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ events: [{ level, component: 'shared-worker', message, fields }] }),
      keepalive: true,
    }).catch(() => undefined);
  } catch {
    // ignore — beacon must never break the worker
  }
}

workerScope.onconnect = (e: MessageEvent) => {
  const port: MessagePort = e.ports[0];
  port.onmessage = (ev: MessageEvent) => {
    const msg = ev.data as ClientMessage;
    switch (msg.type) {
      case 'subscribe':
        subscribe(msg.receiverId, port);
        break;
      case 'unsubscribe':
        unsubscribe(msg.receiverId, port);
        break;
      case 'control':
        sendControl(msg.receiverId, msg);
        break;
      case 'cursor':
        // Slice-6.3: broadcast the cursor to every subscriber (including the
        // originator). The originator's viz skips its own echo via
        // `sourceVizId === vizId` check in attachCrosshair.
        fanoutCursor(msg.receiverId, msg.hz ?? null, msg.sourceVizId ?? '');
        break;
      default:
        console.warn('[SharedWorker] unknown message', msg);
    }
  };
  port.start();
};

function subscribe(receiverId: string, port: MessagePort): void {
  let subs = subscriptions.get(receiverId);
  if (!subs) {
    subs = new Set();
    subscriptions.set(receiverId, subs);
    openSocket(receiverId);
  } else if (terminalReceivers.has(receiverId)) {
    // Slice-142: explicit resubscribe revives a terminal receiver.
    terminalReceivers.delete(receiverId);
    openSocket(receiverId);
  }
  subs.add(port);
}

function unsubscribe(receiverId: string, port: MessagePort): void {
  const subs = subscriptions.get(receiverId);
  if (!subs) return;
  subs.delete(port);
  if (subs.size === 0) {
    closeSocket(receiverId);
    subscriptions.delete(receiverId);
    terminalReceivers.delete(receiverId);
  }
}

function openSocket(receiverId: string): void {
  // Derive backend WS URL from current origin (dev proxy from Vite, or direct
  // in production where the same origin serves both the app and the WS).
  const wsUrl = `${location.origin.replace(/^http/, 'ws')}/ws/${receiverId}`;
  console.info(`[SharedWorker] opening WebSocket for receiver ${receiverId}: ${wsUrl}`);
  const ws = new WebSocket(wsUrl);
  ws.binaryType = 'arraybuffer';

  ws.onopen = () => {
    reconnectAttempts.delete(receiverId);
    const timer = reconnectTimers.get(receiverId);
    if (timer) {
      clearTimeout(timer);
      reconnectTimers.delete(receiverId);
    }
    fanout(receiverId, { type: 'open', receiverId });
  };
  ws.onclose = (ev) => {
    sockets.delete(receiverId);
    const subs = subscriptions.get(receiverId);
    const terminal = TERMINAL_CLOSE_CODES.has(ev.code);
    const willReconnect = !terminal && !!subs && subs.size > 0;
    beacon(
      'warning',
      `WS closed for ${receiverId} (reconnecting=${willReconnect}${terminal ? ', terminal' : ''})`,
      {
        receiverId,
        code: ev.code,
        reason: ev.reason,
      },
    );
    fanout(receiverId, { type: 'close', receiverId, code: ev.code, reason: ev.reason });
    if (terminal) {
      terminalReceivers.add(receiverId);
    } else if (willReconnect) {
      scheduleReconnect(receiverId);
    }
  };
  ws.onerror = (ev) => {
    console.error(`[SharedWorker] WS error for ${receiverId}:`, ev);
    beacon('error', `WS error for ${receiverId}`, { readyState: ws.readyState });
  };
  ws.onmessage = (ev) => {
    if (typeof ev.data === 'string') {
      // JSON text frames: metadata (legacy, after every binary frame) or
      // decoder events (ADR-003) — dispatch on the payload's type field.
      try {
        const json = JSON.parse(ev.data);
        if (json && json.type === 'decoder') {
          fanout(receiverId, { type: 'decoder', receiverId, data: json });
        } else if (json && json.type === 'error') {
          // Slice-141: server error frames (invalid JSON / bad command)
          // are NOT metadata — forwarding them as such made main.tsx
          // dereference env.source and beacon a parse error.
          fanout(receiverId, { type: 'error', receiverId, data: json });
        } else {
          fanout(receiverId, { type: 'metadata', receiverId, data: json });
        }
      } catch (e) {
        console.error('[SharedWorker] bad JSON from server', e);
        beacon('error', 'bad JSON from server', { error: String(e) });
      }
    } else {
      // Binary frame — peek at the first 4 bytes to determine type.
      const buf = ev.data as ArrayBuffer;
      if (buf.byteLength < 4) {
        console.warn('[SharedWorker] binary frame too small:', buf.byteLength);
        return;
      }
      const magic = new DataView(buf).getUint32(0, true);
      if (magic === FFT_HEADER_MAGIC) {
        // Slice-126 routing enforcement: the frame's receiverIdHash
        // must match this socket's receiver, else it's misrouted
        // data (wrong panel would render another receiver's RF).
        const frameHash = new DataView(buf).getUint32(8, true);
        if (frameHash !== expectedHashFor(receiverId)) {
          beacon('warning', `FFT hash mismatch dropped for ${receiverId}`, {
            receiverId,
            frameHash,
            expected: expectedHashFor(receiverId),
          });
          return;
        }
        fanout(receiverId, { type: 'fft', receiverId, data: buf });
      } else if (magic === AUDIO_HEADER_MAGIC) {
        fanout(receiverId, { type: 'audio', receiverId, data: buf });
      } else {
        console.warn(
          `[SharedWorker] unknown binary magic: 0x${magic.toString(16)} (${buf.byteLength} bytes)`,
        );
        beacon('warning', `unknown binary magic 0x${magic.toString(16)}`, {
          receiverId,
          bytes: buf.byteLength,
        });
      }
    }
  };

  sockets.set(receiverId, ws);
}

function closeSocket(receiverId: string): void {
  const timer = reconnectTimers.get(receiverId);
  if (timer) {
    clearTimeout(timer);
    reconnectTimers.delete(receiverId);
  }
  reconnectAttempts.delete(receiverId);
  const ws = sockets.get(receiverId);
  if (ws) {
    ws.close();
    sockets.delete(receiverId);
  }
}

/** Reopen a dead socket while subscribers remain (slice-125). */
function scheduleReconnect(receiverId: string): void {
  if (reconnectTimers.has(receiverId)) return;
  const attempt = (reconnectAttempts.get(receiverId) ?? 0) + 1;
  reconnectAttempts.set(receiverId, attempt);
  const delay = Math.min(1000 * 2 ** (attempt - 1), 10_000);
  const timer = setTimeout(() => {
    reconnectTimers.delete(receiverId);
    const subs = subscriptions.get(receiverId);
    if (subs && subs.size > 0 && !sockets.has(receiverId)) {
      openSocket(receiverId);
    }
  }, delay);
  reconnectTimers.set(receiverId, timer);
}

function sendControl(receiverId: string, msg: ClientMessage): void {
  const ws = sockets.get(receiverId);
  if (!ws || ws.readyState !== WebSocket.OPEN) {
    console.warn(`[SharedWorker] cannot send control to ${receiverId}: not open`);
    beacon('warning', `control dropped (socket not open) for ${receiverId}`, {
      receiverId,
      command: msg.command ?? '',
    });
    return;
  }
  ws.send(JSON.stringify({ type: 'control', command: msg.command, value: msg.value }));
}

function fanout(receiverId: string, message: unknown, transfer?: Transferable[]): void {
  const subs = subscriptions.get(receiverId);
  if (!subs) return;
  for (const port of subs) {
    if (transfer && transfer.length > 0) {
      port.postMessage(message, transfer);
    } else {
      port.postMessage(message);
    }
  }
}

/**
 * Slice-6.3 — broadcast a cursor state to all subscribers of a receiver.
 *
 * The cursor is per-receiver: hovering over a canvas in window A publishes
 * a cursor for receiver R; the worker fans that out to every window that
 * has subscribed to R, so window B's visualizations of R can draw the
 * crosshair too. The originator's viz skips its own echo via the
 * `sourceVizId === vizId` check in `attachCrosshair`.
 */
function fanoutCursor(receiverId: string, hz: number | null, sourceVizId: string): void {
  const subs = subscriptions.get(receiverId);
  if (!subs) return;
  for (const port of subs) {
    port.postMessage({ type: 'cursor', receiverId, hz, sourceVizId });
  }
}
