/**
 * Minimal event emitter used inside the frontend.
 * Mirrors the backend EventBus topic/wildcard semantics (subset).
 */
export class EventBus {
  constructor() {
    this._subs = [];
  }

  subscribe(pattern, handler) {
    const sub = { pattern, handler };
    this._subs.push(sub);
    return () => {
      const i = this._subs.indexOf(sub);
      if (i >= 0) this._subs.splice(i, 1);
    };
  }

  emit(topic, data) {
    for (const sub of [...this._subs]) {
      if (match(sub.pattern, topic)) {
        try {
          sub.handler(topic, data);
        } catch (err) {
          console.error(`[bus] handler failed for ${topic}`, err);
        }
      }
    }
  }
}

function match(pattern, topic) {
  if (pattern === topic || pattern === '*') return true;
  if (pattern.endsWith('.*')) return topic.startsWith(pattern.slice(0, -1));
  return false;
}
