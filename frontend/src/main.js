/**
 * main.js — bootstrap and glue.
 *
 * Wiring only: WS events → status/3D scene; UI actions → WS commands.
 * Layout follows the JARVIS // CORE spec: big state + status line + chat.
 */
import { SceneManager } from './scene/SceneManager.js';
import { AppState } from './core/state.js';
import { WSClient } from './core/ws.js';
import { STATE_COLORS } from './core/protocol.js';
import { AudioReactiveController } from './audio/AudioReactiveController.js';
import { CursorController } from './hand/CursorController.js';
import { GestureUIBridge } from './hand/GestureUIBridge.js';

const $ = (id) => document.getElementById(id);

const state = new AppState();
const scene = new SceneManager($('app'), state);
const audio = new AudioReactiveController();
const cursor = new CursorController($('handCursor'), $('cursorLabel'));
const bus = state.bus;

const bridge = new GestureUIBridge({
  cursor,
  state,
  camera: scene.camera,
  onParallax: (x, y) => scene.setCursorParallax(x, y),
});

const ws = new WSClient(bus);

// ══════════════════════════════════════════════════════════ HUD helpers ══

function toast(text, kind = 'info', ttl = 4200) {
  const box = $('toasts');
  const el = document.createElement('div');
  el.className = `toast ${kind}`;
  el.textContent = text;
  box.appendChild(el);
  while (box.children.length > 5) box.removeChild(box.firstChild);
  setTimeout(() => { el.classList.add('out'); setTimeout(() => el.remove(), 400); }, ttl);
}

function esc(s) {
  return String(s).replace(/[<>&]/g, (c) => ({ '<': '&lt;', '>': '&gt;', '&': '&amp;' }[c]));
}

const STATE_PHRASE = {
  IDLE: 'Standing by.',
  LISTENING: 'Listening.',
  THINKING: 'Processing.',
  SPEAKING: 'Speaking.',
  EXECUTING: 'Executing.',
  ERROR: 'Fault detected.',
  OFF: 'Standing by.',
};

let _replyText = '';
let _replyTimeout = 0;
let _replyUntil = 0;

function showReply(text) {
  if (!text) return;
  _replyText = esc(text.length > 110 ? `${text.slice(0, 110)}…` : text);
  const line = $('coreLine');
  line.textContent = `› ${_replyText}`;
  line.style.color = '#7ae9ff';
  _replyUntil = Date.now() + 8000;
  clearTimeout(_replyTimeout);
  _replyTimeout = setTimeout(() => { renderState(); }, 8000);
}

function hexToRgba(hex, a) {
  const n = parseInt(hex.replace('#', ''), 16);
  return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`;
}

function renderState() {
  const name = state.assistantState || 'IDLE';
  const el = $('coreState');
  const color = STATE_COLORS[name] || '#4de3ff';
  el.textContent = name;
  el.style.color = color;
  el.style.textShadow = `0 0 24px ${hexToRgba(color, 0.55)}, 0 0 60px rgba(0,0,0,.6)`;
  // Don't clobber a just-shown reply: state changes (e.g. THINKING→IDLE right
  // after a turn) must not overwrite the answer until its display window ends.
  if (Date.now() >= _replyUntil) {
    $('coreLine').textContent = STATE_PHRASE[name] || 'Standing by.';
    $('coreLine').style.color = '';
  }
  scene.core.setState(name);
}

function showConfirm(payload) {
  const card = $('confirmCard');
  if (!payload) { card.classList.remove('show'); return; }
  $('confirmDesc').textContent = payload.description || payload.tool || 'confirm';
  const args = payload.args || {};
  $('confirmArgs').textContent = Object.keys(args).length
    ? JSON.stringify(args).slice(0, 180)
    : 'no arguments';
  card.classList.add('show');
}

// ══════════════════════════════════════════════════════════ bus wiring ══

bus.subscribe('assistant.state', (_t, d) => {
  if (d?.state) state.setAssistantState(d.state);
});

bus.subscribe('state.assistant', () => renderState());

bus.subscribe('assistant.transcript', (_t, d) => {
  if (!d || !d.text) return;
  state.pushTranscript({ role: d.role, text: d.text });
  if (d.role === 'assistant') showReply(d.text);
});

bus.subscribe('tool.pending', (_t, d) => {
  state.setPendingConfirm(d);
  showConfirm(d);
  if (d) toast(`confirmation required · ${d.tool || ''}`, 'info');
});

bus.subscribe('tool.status', (_t, d) => {
  if (!d) return;
  state.setToolStatus(d.call_id || d.callId || '—', d);
  if (d.status === 'ok' || d.status === 'failed' || d.status === 'denied') {
    if (d.call_id && d.call_id === state.pendingConfirm?.call_id) {
      state.clearPendingConfirm();
      showConfirm(null);
    }
    const noun = d.tool ? `${d.tool} ` : '';
    toast(`${noun}${d.status}${d.error ? ` · ${d.error}` : ''}`,
      d.status === 'ok' ? 'ok' : d.status === 'denied' ? 'info' : 'error');
  }
});

bus.subscribe('tool.executed', (_t, d) => {
  if (!d) return;
  if (d.ok === false) toast(`${d.tool || 'tool'} failed`, 'error');
});

bus.subscribe('audio.frame', (_t, d) => audio.push(d));

bus.subscribe('hand.cursor', (_t, d) => {
  if (!d) return;
  cursor.push(d);
  state.cursor.x = d.x; state.cursor.y = d.y;
  state.cursor.visible = (d.confidence ?? 1) > 0.01;
  state.cursor.pinching = !!d.pinching;
});

bus.subscribe('gesture.event', (_t, d) => {
  if (!d) return;
  bridge.handle(d.name, d.data || {});
});

bus.subscribe('camera.state', (_t, d) => {
  const starting = d?.state === 'starting';
  state.cameraAvailable = d?.available === true || d?.state === 'running';
  const btn = $('btnCam');
  btn.classList.toggle('on', state.cameraAvailable === true);
  btn.classList.toggle('none', state.cameraAvailable !== true);
  btn.textContent = starting ? 'CAM …' : (state.cameraAvailable ? 'CAM ON' : 'CAM OFF');
});

bus.subscribe('voice.state', (_t, d) => {
  // Pipeline state changes (LISTENING/SPEAKING/…) omit `available`; only
  // update the mic toggle when availability is actually reported, otherwise
  // those events would wrongly reset the button to "MIC OFF".
  const btn = $('btnVoice');
  if (d?.state === 'STARTING') {
    btn.textContent = 'MIC …';
    btn.classList.remove('on');
    return;
  }
  if (d?.available == null) return;
  state.voiceAvailable = !!d.available;
  btn.classList.toggle('on', !!d.available);
  btn.classList.toggle('none', !d.available);
  btn.textContent = d.available ? 'MIC ON' : 'MIC OFF';
});

bus.subscribe('voice.skipped', (_t, d) => {
  state.voiceAvailable = false;
  const btn = $('btnVoice');
  btn.textContent = 'MIC N/A';
  btn.classList.add('none');
  toast(`voice unavailable · ${d?.reason || 'not configured'}`, 'info', 6000);
});

bus.subscribe('voice.error', (_t, d) => toast(`voice · ${d?.error || 'error'}`, 'error'));

bus.subscribe('transport.state', (_t, d) => {
  state.connected = !!d?.connected;
  if (!state.connected) toast('connection lost — retrying', 'info');
});

bus.subscribe('transport.auth', (_t, d) => {
  if (d?.authed) state.connected = true;
  else toast('access denied', 'error');
});

bus.subscribe('transport.retrying', () => {});

bus.subscribe('hello', (_t) => {
  state.connected = true;
});

bus.subscribe('system.error', (_t, d) => toast(d?.message || 'system error', 'error', 6000));

bus.subscribe('chat.response', (_t, d) => { if (d?.text ?? d?.reply) showReply(d.text ?? d.reply); });

bus.subscribe('ui.toast', (_t, d) => { if (d?.text) toast(d.text, d.kind || 'info'); });

// ═════════════════════════════════════════════════════════ HUD actions ══

function submitChat() {
  const input = $('chatInput');
  const text = input.value.trim();
  if (!text || !ws.connected) return;
  state.pushTranscript({ role: 'user', text });
  input.value = '';
  ws.send('chat.submit', { text });
}

$('btnSend').addEventListener('click', submitChat);
$('chatInput').addEventListener('keydown', (e) => { if (e.key === 'Enter') submitChat(); });

$('btnVoice').addEventListener('click', async () => {
  const btn = $('btnVoice');
  const on = state.voiceAvailable !== true;
  if (on) btn.textContent = 'MIC …';
  try {
    await ws.request('voice.toggle', { on });
    if (on) toast('microphone on — speak now', 'info');
    else btn.textContent = 'MIC OFF';
  } catch (err) {
    btn.textContent = state.voiceAvailable ? 'MIC ON' : 'MIC OFF';
    toast(`voice toggle failed · ${err.message}`, 'error');
  }
});

$('btnCam').addEventListener('click', async () => {
  const btn = $('btnCam');
  const on = state.cameraAvailable !== true;
  if (on) btn.textContent = 'CAM …';
  try {
    await ws.request('vision.toggle', { on });
    if (on) toast('camera on — show your hand', 'info');
    else btn.textContent = 'CAM OFF';
  } catch (err) {
    btn.textContent = state.cameraAvailable ? 'CAM ON' : 'CAM OFF';
    toast(`camera toggle failed · ${err.message}`, 'error');
  }
});

$('confirmApprove').addEventListener('click', async () => {
  const callId = state.pendingConfirm?.call_id;
  if (!callId) return;
  try {
    await ws.request('tool.confirm', { call_id: callId, approved: true });
    state.clearPendingConfirm(); showConfirm(null);
  } catch (err) { toast(err.message, 'error'); }
});

$('confirmDeny').addEventListener('click', async () => {
  const callId = state.pendingConfirm?.call_id;
  if (!callId) return;
  try {
    await ws.request('tool.confirm', { call_id: callId, approved: false });
    state.clearPendingConfirm(); showConfirm(null);
    toast('action denied', 'info');
  } catch (err) { toast(err.message, 'error'); }
});

// ══════════════════════════════════════════════════════════ frame loop ══

scene.onFrame = (dt, elapsed) => {
  const out = audio.update(dt, { state: state.assistantState });
  audio.applyTargets({
    core: scene.core,
    rings: scene.rings,
    field: scene.field,
    onBloom: (v) => scene.setBloom(v),
  });

  const ndc = cursor.update(dt);
  if (cursor.visible) {
    state.cursor.x = ndc.x; state.cursor.y = ndc.y;
    bridge.update();
  }

  // silence → gentle baseline glow so the scene never goes fully dead
  if (!audio.live) {
    scene.core.setAudio({ displace: 0.02 + Math.sin(elapsed * 1.3) * 0.005, scaleBoost: 0, glowBoost: 0.12, rms: 0, bands: [0, 0, 0] });
    scene.rings.setAudio({ speedBoost: 0, radiusBoost: 0, opacityBoost: 0 });
    scene.setBloom(0.60 + Math.sin(elapsed * 0.9) * 0.05);
  }
};

// ══════════════════════════════════════════════════════════════ boot ══

function boot() {
  scene.start();

  try {
    renderState();
  } catch (err) {
    console.error('[hud] initial render failed', err);
  }

  ws.connect().then(async () => {
    ws.send('audio.subscribe', { on: true });
    toast('JARVIS online', 'ok');
  }).catch((err) => {
    toast(`connection failed · ${err.message}`, 'error', 8000);
  });
}

window.addEventListener('beforeunload', () => {
  ws.close();
  scene.dispose();
});

boot();