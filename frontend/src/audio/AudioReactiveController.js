/**
 * AudioReactiveController — turns normalized backend audio analysis into
 * smoothed visual parameters.
 *
 * Contract (backend → frontend, topic `audio.frame`):
 *   { rms, volume, bands: number[8], beat, beat_detected, source: 'mic'|'tts' }
 * All values are normalized to 0..1 by the backend's AudioAnalyser (real FFT
 * + RMS analysis — no random animation anywhere in this path).
 *
 * Smoothing strategy:
 *   - RMS/volume: asymmetric envelope follower (fast attack, slow release)
 *     so transients pop but silence decays gracefully instead of flickering.
 *   - bands: per-band time-constant EMA (frame-rate independent).
 *   - beat: exponential impulse decay on each beat event.
 *
 * This module is deliberately DOM/Three-free so it can be unit tested in Node.
 */

const TAU_BAND = 0.06;      // seconds — band smoothing time constant
const ATTACK = 22.0;        // 1/s — envelope attack speed
const RELEASE = 4.0;        // 1/s — envelope release speed
const BEAT_DECAY = 7.0;     // 1/s — beat impulse decay
const HISTORY = 60;         // frames kept for the debug snapshot

export class AudioReactiveController {
  /**
   * @param {object} opts
   *   gain        overall multiplier (1 = neutral)
   *   displaceGain  how far audio pushes particles (0..1)
   *   idleFloor   tiny value used only when audio is present but silent
   */
  constructor(opts = {}) {
    this.gain = opts.gain ?? 1.0;
    this.displaceGain = opts.displaceGain ?? 0.34;
    this.enabled = opts.enabled !== false;

    this._env = 0;            // smoothed amplitude envelope 0..1+
    this._beat = 0;           // decaying beat impulse 0..1
    this._bands = new Array(8).fill(0);
    this._low = 0; this._mid = 0; this._high = 0;
    this._source = null;
    this._lastSampleTs = 0;
    this._frames = 0;
    this._history = [];

    // outputs (consumed each frame)
    this.out = {
      displace: 0,
      scaleBoost: 0,
      glowBoost: 0,
      ringSpeedBoost: 0,
      ringRadiusBoost: 0,
      ringOpacityBoost: 0,
      streamSpeed: 0,
      streamBrightness: 0,
      bloom: 0,
      rms: 0,
      beat: 0,
      bands: [0, 0, 0],
    };
  }

  /** Feed one backend frame. Safe to call at any rate (30 Hz typical). */
  push(sample) {
    if (!sample || typeof sample !== 'object') return;
    const rms = clamp(num(sample.rms ?? sample.volume, 0));
    const bands = Array.isArray(sample.bands) ? sample.bands : [];
    for (let i = 0; i < 8; i++) this._bands[i] = clamp(num(bands[i], 0));
    if (sample.beat_detected) this._beat = Math.max(this._beat, 1.0);
    else this._beat = Math.max(this._beat, clamp(num(sample.beat, 0)) * 0.6);
    this._source = sample.source || this._source;
    this._lastSampleTs = performance.now();
    this._envRaw = rms;
    this._frames += 1;
    this._history.push({ rms, bands: [...this._bands], beat: this._beat });
    if (this._history.length > HISTORY) this._history.shift();
  }

  /**
   * Advance smoothing by ``dt`` seconds and write outputs.
   * Returns the output object (also stored on ``this.out``).
   *
   * @param {number} dt seconds since last frame
   * @param {object} context {state} current assistant state, e.g. 'SPEAKING'
   */
  update(dt, context = {}) {
    if (!Number.isFinite(dt) || dt <= 0) return this.out;
    const raw = this.enabled ? clamp(num(this._envRaw, 0)) * this.gain : 0;

    // --- asymmetric envelope follower (attack/release) --------------------
    const rate = raw > this._env ? ATTACK : RELEASE;
    const alpha = 1 - Math.exp(-rate * dt);
    this._env += (raw - this._env) * alpha;

    // --- beat impulse ------------------------------------------------------
    this._beat *= Math.exp(-BEAT_DECAY * dt);
    if (this._beat < 0.001) this._beat = 0;

    // --- band EMA (time-constant based → frame-rate independent) -----------
    const bandAlpha = 1 - Math.exp(-dt / TAU_BAND);
    for (let i = 0; i < 8; i++) {
      const target = this.enabled ? this._bands[i] : 0;
      this._bands[i] += (target - this._bands[i]) * bandAlpha;
    }
    this._low = avg(this._bands, 0, 3);
    this._mid = avg(this._bands, 3, 6);
    this._high = avg(this._bands, 6, 8);

    const env = this._env;
    const beat = this._beat;

    // Speaking needs a slightly hotter response than idle ambience.
    const stateGain = context.state === 'SPEAKING' ? 1.15
      : context.state === 'LISTENING' ? 1.0
        : context.state === 'ERROR' ? 1.25 : 0.9;

    const drive = (env * 0.75 + beat * 0.45) * stateGain;

    this.out = {
      displace: clamp(drive * this.displaceGain),
      scaleBoost: clamp(drive * 0.055),
      glowBoost: clamp(drive * 0.55),
      ringSpeedBoost: clamp(drive * 0.85),
      ringRadiusBoost: clamp(drive * 0.045),
      ringOpacityBoost: clamp(drive * 0.6),
      streamSpeed: clamp(drive * 0.7),
      streamBrightness: clamp(env * 0.8 * stateGain),
      bloom: clamp(0.85 + drive * 0.7),
      rms: env,
      beat,
      bands: [this._low, this._mid, this._high],
    };
    return this.out;
  }

  /** True when audio frames are arriving (fresh within 750 ms). */
  get live() {
    return this._lastSampleTs > 0 && (performance.now() - this._lastSampleTs) < 750;
  }

  /** Push outputs into the scene modules (called once per render frame). */
  applyTargets({ core, rings, field, onBloom } = {}) {
    const o = this.out;
    if (core) core.setAudio({ displace: o.displace, scaleBoost: o.scaleBoost, glowBoost: o.glowBoost, rms: o.rms, bands: o.bands });
    if (rings) rings.setAudio({ speedBoost: o.ringSpeedBoost, radiusBoost: o.ringRadiusBoost, opacityBoost: o.ringOpacityBoost });
    if (field) field.setAudio({ speed: o.streamSpeed, brightness: o.streamBrightness });
    if (onBloom) onBloom(o.bloom);
  }

  snapshot() {
    return {
      env: this._env, beat: this._beat, bands: [...this._bands],
      low: this._low, mid: this._mid, high: this._high,
      source: this._source, frames: this._frames, live: this.live,
      out: { ...this.out, bands: [...this.out.bands] },
    };
  }

  reset() {
    this._env = 0; this._beat = 0;
    this._bands.fill(0);
    this._low = this._mid = this._high = 0;
    this._envRaw = 0;
    this._history.length = 0;
  }
}

// --------------------------------------------------------------------- utils
function clamp(v, min = 0, max = 1) { return v < min ? min : v > max ? max : v; }
function num(v, fallback) { return typeof v === 'number' && Number.isFinite(v) ? v : fallback; }
function avg(arr, from, to) {
  let s = 0;
  for (let i = from; i < to; i++) s += arr[i];
  return s / Math.max(1, to - from);
}
