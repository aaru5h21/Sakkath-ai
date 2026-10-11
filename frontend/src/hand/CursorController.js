/**
 * CursorController — hand NDC → smoothed screen cursor.
 *
 * Coordinate pipeline (camera → UI):
 *   backend:  image px (0..1, y down), mirrored if configured
 *             → NDC  (−1..1, y up)  [sent as hand.cursor]
 *   frontend: NDC → screen px  x_px = (x+1)/2 * W , y_px = (1−y)/2 * H
 *             NDC → raycast      used directly with camera
 *
 * The backend already applies an EMA; this adds a light client-side EMA so the
 * cursor stays smooth even if WS frames arrive unevenly.
 */
export class CursorController {
  constructor(element, labelElement, opts = {}) {
    this.el = element;
    this.label = labelElement;
    this.alpha = opts.alpha ?? 0.42;      // higher = more responsive
    this.visible = false;
    this.pinching = false;
    this.target = { x: 0, y: 0 };
    this.current = { x: 0, y: 0 };
    this.confidence = 0;
    this._hadFirstSample = false;
  }

  /** @param {{x:number,y:number,confidence:number,pinching:boolean}} sample */
  push(sample) {
    if (!sample) return;
    const conf = typeof sample.confidence === 'number' ? sample.confidence : 1;
    this.confidence = conf;
    if (conf <= 0.01) { this.hide(); return; }

    this.target.x = sample.x;
    this.target.y = sample.y;
    this.pinching = !!sample.pinching;
    if (!this._hadFirstSample) {
      this.current = { x: sample.x, y: sample.y };
      this._hadFirstSample = true;
    }
    this.show();
  }

  hide() {
    if (!this.visible) return;
    this.visible = false;
    this._hadFirstSample = false;
    this.el.classList.remove('visible');
  }

  show() {
    if (this.visible) return;
    this.visible = true;
    this.el.classList.add('visible');
  }

  /** Advance smoothing and reposition the DOM cursor. */
  update(dt) {
    const a = 1 - Math.exp(-this.alpha * 12 * Math.min(dt, 0.1) * 6);
    this.current.x += (this.target.x - this.current.x) * a;
    this.current.y += (this.target.y - this.current.y) * a;

    const xPx = ((this.current.x + 1) / 2) * window.innerWidth;
    const yPx = ((1 - this.current.y) / 2) * window.innerHeight;
    this.el.style.left = `${xPx.toFixed(1)}px`;
    this.el.style.top = `${yPx.toFixed(1)}px`;
    this.el.classList.toggle('pinching', this.pinching);
    return this.current;
  }

  setLabel(text) {
    if (this.label) this.label.textContent = text || '';
  }

  /** Smoothed NDC, ready for raycasting / parallax. */
  ndc() {
    return { x: this.current.x, y: this.current.y };
  }
}
