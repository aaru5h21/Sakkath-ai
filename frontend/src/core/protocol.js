/**
 * WebSocket protocol helpers — must stay in sync with
 * backend/jarvis/transport/protocol.py
 */
export const PROTOCOL_VERSION = 1;

let counter = 0;

export function command(topic, data = {}) {
  return {
    v: PROTOCOL_VERSION,
    type: 'command',
    id: `f${Date.now().toString(36)}${(counter++).toString(36)}`,
    topic,
    ts: Date.now() / 1000,
    data,
  };
}

export function authCommand(token) {
  return command('auth', { token });
}

export function decode(raw) {
  const msg = JSON.parse(raw);
  if (typeof msg !== 'object' || msg === null) throw new Error('frame must be an object');
  if (!['event', 'command', 'result', 'error', 'hello', 'ping', 'pong'].includes(msg.type)) {
    throw new Error(`unknown frame type: ${msg.type}`);
  }
  return msg;
}

export const STATE_COLORS = {
  IDLE: '#4de3ff',
  LISTENING: '#5cffb1',
  THINKING: '#ffc65c',
  SPEAKING: '#a97bff',
  EXECUTING: '#ffb347',
  ERROR: '#ff4d6d',
};
