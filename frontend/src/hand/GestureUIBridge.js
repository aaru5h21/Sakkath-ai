/**
 * GestureUIBridge — high-level gesture events → holographic UI actions.
 *
 *   HAND_OPEN   → toggle interaction on/off (panel group brightens)
 *   PINCH_START → select: raycast the cursor onto a panel, begin drag
 *   PINCH_MOVE  → drag the selected panel (backend streams palm updates too,
 *                 but drag follows the smoothed cursor for natural motion)
 *   PINCH_END   → release
 *   SWIPE_*     → switch the active panel (carousel rotate)
 *   FIST        → cancel the current interaction (drag + offsets reset)
 *
 * Cursor position is polled from CursorController each frame so dragging
 * tracks continuously even between gesture events.
 */
import * as THREE from 'three';

export class GestureUIBridge {
  constructor({ panels, cursor, scene, state, camera, onParallax } = {}) {
    this.panels = panels;
    this.cursor = cursor;
    this.scene = scene;
    this.state = state;
    this.camera = camera;
    this.onParallax = onParallax || (() => {});
    this.enabled = true;
    this.activeGesture = '—';
    this._dragging = false;
    this._ndc = new THREE.Vector2();
    this._lastSwipeHandled = 0;
  }

  /** Handle one `hand.gesture` event. */
  handle(name, data = {}) {
    this.state.gesture = name;
    this.activeGesture = name;

    switch (name) {
      case 'HAND_OPEN':
        this.setEnabled(!this.enabled);
        this._toast(this.enabled ? 'interaction engaged' : 'interaction paused', 'info');
        break;

      case 'FIST':
        this._cancel();
        break;

      case 'PINCH_START':
        this._beginSelect();
        break;

      case 'PINCH_END':
        this._endSelect();
        break;

      case 'SWIPE_LEFT':
      case 'SWIPE_RIGHT':
        this._swipe(name === 'SWIPE_RIGHT' ? 1 : -1);
        break;

      case 'SWIPE_UP':
      case 'SWIPE_DOWN':
        // vertical swipes nudge the camera framing (reset on up)
        if (name === 'SWIPE_UP') this.panels?.reset();
        break;

      case 'HAND_LOST':
        this._endSelect();
        this.cursor?.hide();
        break;

      default:
        break; // POINT / *_END are informational for the HUD
    }
  }

  setEnabled(on) {
    this.enabled = on;
    this.panels?.setInteractionEnabled(on);
    this.state.bus.emit('ui.interaction', { enabled: on });
  }

  // -------------------------------------------------------------- selection
  _beginSelect() {
    if (!this.enabled || !this.panels) return;
    const ndc = this.cursor.ndc();
    this._ndc.set(ndc.x, ndc.y);
    const hit = this.panels.pick(this._ndc, this.camera);
    if (hit) {
      this.panels.startDrag(hit.panel, hit.point);
      this._dragging = true;
      this._toast(`select · panel ${hit.panel.def.id}`, 'info');
      this.state.bus.emit('ui.select', { panel: hit.panel.def.id });
    } else {
      this._toast('select · empty space', 'info');
    }
  }

  _endSelect() {
    if (!this._dragging) return;
    this.panels?.endDrag();
    this._dragging = false;
  }

  /** Called once per frame while pinching (continuous drag). */
  update() {
    if (!this.enabled) return;
    const ndc = this.cursor.ndc();
    this.onParallax(ndc.x, ndc.y);
    if (this._dragging && this.panels) {
      this._ndc.set(ndc.x, ndc.y);
      this.panels.dragTo(this._ndc, this.camera);
    }
  }

  _swipe(direction) {
    if (!this.enabled || !this.panels) return;
    const now = performance.now();
    if (now - this._lastSwipeHandled < 500) return;
    this._lastSwipeHandled = now;
    const id = this.panels.nudge(direction);
    if (id) {
      this._toast(`panel · ${id}`, 'info');
      this.state.bus.emit('ui.panel', { panel: id, direction });
    }
  }

  _cancel() {
    this.panels?.cancelDrag();
    this._dragging = false;
    this._toast('interaction cancelled', 'error');
    this.state.bus.emit('ui.cancel', {});
  }

  _toast(text, kind) {
    this.state.bus.emit('ui.toast', { text, kind });
  }
}
