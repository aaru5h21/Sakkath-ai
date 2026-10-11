/**
 * AppState — single source of truth for the HUD and the 3D scene.
 * Pure data + change notification; no rendering, no network.
 */
import { EventBus } from './bus.js';

export class AppState {
  constructor() {
    this.bus = new EventBus();
    this.assistantState = 'IDLE';
    this.connected = false;
    this.authed = false;
    this.voiceAvailable = null;
    this.cameraAvailable = null;
    this.transcript = [];        // {role, text, ts}
    this.toolStatus = new Map(); // callId -> {tool, status, risk, ts}
    this.tools = [];             // registered tools
    this.systemInfo = null;
    this.pendingConfirm = null;  // {call_id, tool, args, risk, description}
    this.gesture = '—';
    this.cursor = { x: 0, y: 0, visible: false, pinching: false };
    this.lastError = null;
    this.latencyMs = null;
    this.eventCount = 0;
  }

  setAssistantState(state) {
    if (state === this.assistantState) return;
    this.assistantState = state;
    this.bus.emit('state.assistant', state);
  }

  pushTranscript(entry) {
    this.transcript.push({ ts: Date.now(), ...entry });
    if (this.transcript.length > 200) this.transcript.shift();
    this.bus.emit('transcript', entry);
  }

  setToolStatus(callId, patch) {
    const prev = this.toolStatus.get(callId) || {};
    const next = { ...prev, ...patch, ts: Date.now() };
    this.toolStatus.set(callId, next);
    this.bus.emit('tool.status', { callId, ...next });
    if (this.toolStatus.size > 60) {
      const oldest = this.toolStatus.keys().next().value;
      this.toolStatus.delete(oldest);
    }
  }

  setPendingConfirm(payload) {
    this.pendingConfirm = payload;
    this.bus.emit('tool.pending', payload);
  }

  clearPendingConfirm() {
    this.pendingConfirm = null;
    this.bus.emit('tool.pending', null);
  }

  logEvent(topic, data) {
    this.eventCount += 1;
    this.bus.emit('log.event', { topic, data, ts: Date.now() });
  }
}
