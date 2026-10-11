/**
 * WSClient — connection, auth handshake, request/response correlation and
 * reconnect with backoff. Server events are re-emitted on the local EventBus.
 */
import { command, decode, authCommand } from './protocol.js';

export class WSClient {
  /**
   * @param {EventBus} bus local event bus (receives `server:<topic>` events)
   * @param {object} opts {url, token, autoReconnect}
   */
  constructor(bus, opts = {}) {
    this.bus = bus;
    this.url = opts.url || defaultURL(opts.token);
    this.token = opts.token || readToken();
    this.autoReconnect = opts.autoReconnect !== false;
    this.ws = null;
    this.connected = false;
    this.authed = false;
    this._pending = new Map();
    this._retries = 0;
    this._closed = false;
    this._latency = 0;
    this._ready = null;
    this._readyResolve = null;
    this._readyReject = null;
  }

/**
   * Point the client at a different backend WebSocket endpoint.
   * `token` is kept in memory only — it is never written to storage.
   * Calling this tears down the current socket and reconnects immediately.
   */
  setEndpoint(url, token) {
    if (url) this.url = url;
    else this.url = defaultURL(this.token);
    if (token !== undefined) this.token = token;   // memory only
    this.authed = false;
    this._retries = 0;
    this._closed = false;
    this._ready = null;
    this._readyResolve = null;
    this._readyReject = null;
    if (this.ws) {
      this.ws.onclose = null;   // suppress auto-reconnect of old socket
      try { this.ws.close(); } catch (_err) { /* already closed */ }
      this.ws = null;
    }
    return this.connect();
  }

  connect() {
    this._closed = false;
    // One shared "ready" promise: it settles on the first successful
    // (re)connect, so callers awaiting connect() still unblock after the
    // initial attempt failed and a later retry succeeded.
    if (!this._ready) {
      this._ready = new Promise((resolve, reject) => {
        this._readyResolve = resolve;
        this._readyReject = reject;
      });
    }
    this._open();
    return this._ready;
  }

  _settleReady(err) {
    const resolve = this._readyResolve;
    const reject = this._readyReject;
    this._ready = null;
    this._readyResolve = null;
    this._readyReject = null;
    if (err) reject?.(err);
    else resolve?.(this);
  }

  _open() {
    if (this.ws && this.ws.readyState <= WebSocket.OPEN) return; // already live
    let ws;
    try {
      ws = new WebSocket(this.url);
    } catch (err) {
      this._settleReady(err);
      return;
    }
    this.ws = ws;

    ws.onopen = () => {
      this.connected = true;
      this._retries = 0;
      this.bus.emit('transport.state', { connected: true });
      if (this.token) {
        this.request('auth', { token: this.token }).then((res) => {
          this.authed = res?.ok !== false;
          this.bus.emit('transport.auth', { authed: this.authed });
          this._settleReady();
        }).catch((err) => this._settleReady(err));
      } else {
        this.authed = true;
        this._settleReady();
      }
    };

    ws.onmessage = (evt) => this._onMessage(evt.data);

    ws.onerror = () => { /* handled by onclose */ };

    ws.onclose = (evt) => {
      this.connected = false;
      this.authed = false;
      this.bus.emit('transport.state', { connected: false, code: evt.code });
      this._failPending('connection closed');
      if (!this._closed && this.autoReconnect) {
        this._scheduleReconnect();
      } else if (this._ready) {
        this._settleReady(new Error('connection closed'));
      }
    };
  }

  _scheduleReconnect() {
    this._retries += 1;
    const delay = Math.min(8000, 400 * 2 ** (this._retries - 1));
    this.bus.emit('transport.retrying', { attempt: this._retries, delay });
    setTimeout(() => { if (!this._closed) this._open(); }, delay);
  }

  _onMessage(raw) {
    let msg;
    try {
      msg = decode(raw);
    } catch (err) {
      console.error('[ws] bad frame', err);
      return;
    }

    if (msg.type === 'ping') { this._send({ ...msg, type: 'pong' }); return; }
    if (msg.type === 'hello') {
      this.hello = msg.data;
      this.bus.emit('hello', msg.data);
      return;
    }
    if (msg.type === 'result' || msg.type === 'error') {
      const pending = this._pending.get(msg.id);
      if (pending) {
        this._pending.delete(msg.id);
        clearTimeout(pending.timer);
        if (msg.type === 'error') pending.reject(Object.assign(new Error(msg.data?.message || 'error'), msg.data));
        else pending.resolve(msg.data);
      }
      return;
    }
    if (msg.type === 'event') {
      this.bus.emit(msg.topic, { ...msg.data, _ts: msg.ts, _id: msg.id });
    }
  }

  _send(frame) {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return false;
    this.ws.send(JSON.stringify(frame));
    return true;
  }

  /** Send a command and await its result/error. */
  request(topic, data = {}, timeoutMs = 15000) {
    const frame = command(topic, data);
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this._pending.delete(frame.id);
        reject(new Error(`timeout waiting for ${topic}`));
      }, timeoutMs);
      this._pending.set(frame.id, { resolve, reject, timer });
      if (!this._send(frame)) {
        clearTimeout(timer);
        this._pending.delete(frame.id);
        reject(new Error('not connected'));
      }
    });
  }

  /** Fire-and-forget send. */
  send(topic, data = {}) {
    return this._send(command(topic, data));
  }

  _failPending(reason) {
    for (const [, pending] of this._pending) {
      clearTimeout(pending.timer);
      pending.reject(new Error(reason));
    }
    this._pending.clear();
  }

  close() {
    this._closed = true;
    if (this.ws) this.ws.close();
    if (this._ready) this._settleReady(new Error('client closed'));
  }
}

function defaultURL(token) {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const q = token ? `?token=${encodeURIComponent(token)}` : '';
  return `${proto}://${location.host}/ws${q}`;
}

function readToken() {
  // query param only — kept in memory, never persisted
  return new URLSearchParams(location.search).get('token') || '';
}
