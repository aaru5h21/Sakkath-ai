import { test } from 'node:test';
import assert from 'node:assert/strict';

import { AudioReactiveController } from '../src/audio/AudioReactiveController.js';

const silent = { rms: 0, volume: 0, bands: [0, 0, 0, 0, 0, 0, 0, 0], beat: 0, beat_detected: false };

test('silence decays outputs toward zero', () => {
  const c = new AudioReactiveController();
  let out;
  for (let i = 0; i < 60; i++) out = c.update(1 / 30, { state: 'IDLE' });
  assert.equal(out.displace, 0);
  assert.equal(out.scaleBoost, 0);
  assert.equal(out.glowBoost, 0);
  assert.equal(out.rms, 0);
});

test('loud input drives displace/scale/glow above zero', () => {
  const c = new AudioReactiveController();
  const loud = { rms: 0.9, volume: 0.9, bands: [1, 1, 1, 1, 1, 1, 1, 1], beat: 0, beat_detected: false };
  for (let i = 0; i < 60; i++) c.push(loud);
  let out;
  for (let i = 0; i < 60; i++) out = c.update(1 / 30, { state: 'SPEAKING' });
  assert.ok(out.displace > 0.1, `displace=${out.displace}`);
  assert.ok(out.scaleBoost > 0, 'scale boost must be positive');
  assert.ok(out.glowBoost > 0.2, 'glow boost must follow the audio');
  assert.ok(out.bloom > 0.85, 'bloom must react to loudness');
});

test('beat impulse decays over time', () => {
  const c = new AudioReactiveController();
  c.push({ ...silent, beat_detected: true });
  const first = c.update(1 / 30).beat;
  let later = first;
  for (let i = 0; i < 30; i++) later = c.update(1 / 30).beat;
  assert.ok(first > 0, 'beat should register');
  assert.ok(later < first, 'beat must decay');
  assert.ok(later < 0.05, `beat should be near zero eventually, got ${later}`);
});

test('bands smooth rather than snap (frame-rate independent EMA)', () => {
  const c = new AudioReactiveController();
  c.push({ ...silent, bands: [1, 0, 0, 0, 0, 0, 0, 0] });
  const afterOneFrame = c.update(1 / 60);
  assert.ok(afterOneFrame.bands[0] > 0 && afterOneFrame.bands[0] < 1,
    'single frame must not jump straight to the target');
  for (let i = 0; i < 120; i++) c.update(1 / 60);
  assert.ok(c.snapshot().bands[0] > 0.9, 'bands eventually track the input');
});

test('no audio data means outputs stay at rest (no random animation)', () => {
  const c = new AudioReactiveController();
  const a = c.update(1 / 30);
  const b = c.update(1 / 30);
  assert.deepEqual(a.displace, b.displace);
  assert.deepEqual(a.bands, b.bands);
  assert.equal(a.displace, 0);
});

test('applyTargets forwards parameters to scene modules', () => {
  const c = new AudioReactiveController();
  c.push({ rms: 1, bands: [1, 1, 1, 1, 1, 1, 1, 1], beat_detected: true });
  for (let i = 0; i < 20; i++) c.update(1 / 30, { state: 'SPEAKING' });

  const seen = { core: null, rings: null, field: null, bloom: null };
  c.applyTargets({
    core: { setAudio: (v) => { seen.core = v; } },
    rings: { setAudio: (v) => { seen.rings = v; } },
    field: { setAudio: (v) => { seen.field = v; } },
    onBloom: (v) => { seen.bloom = v; },
  });

  assert.ok(seen.core && seen.rings && seen.field);
  assert.equal(typeof seen.bloom, 'number');
  assert.ok(seen.core.displace > 0);
  assert.equal(seen.core.bands.length, 3);
});

test('reset clears internal state', () => {
  const c = new AudioReactiveController();
  c.push({ rms: 1, bands: [1, 1, 1, 1, 1, 1, 1, 1], beat_detected: true });
  for (let i = 0; i < 10; i++) c.update(1 / 30);
  c.reset();
  const snap = c.snapshot();
  assert.equal(snap.env, 0);
  assert.equal(snap.beat, 0);
  assert.deepEqual(snap.bands, [0, 0, 0, 0, 0, 0, 0, 0]);
});
