/**
 * SceneManager — renderer, camera, post-processing (bloom), resize and the
 * animation loop that drives every scene module.
 *
 * Rendering only: it never decides application logic, it just consumes
 * state/audio/hand inputs handed to it by main.js.
 */
import * as THREE from 'three';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';

import { CoreSphere } from './CoreSphere.js';
import { OrbitalRings } from './OrbitalRings.js';
import { ParticleField } from './ParticleField.js';

export class SceneManager {
  constructor(container, state) {
    this.container = container;
    this.state = state;
    this.clock = new THREE.Clock();
    this.elapsed = 0;
    this._camAngle = 0;
    this._camTarget = { azimuth: 0, polar: 0 };
    this._camCurrent = { azimuth: 0, polar: 0 };

    this.renderer = new THREE.WebGLRenderer({
      antialias: true,
      alpha: false,
      powerPreference: 'high-performance',
      stencil: false,
    });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.setSize(window.innerWidth, window.innerHeight);
    this.renderer.setClearColor(0x02040a, 1);
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = 0.92;
    container.appendChild(this.renderer.domElement);

    this.scene = new THREE.Scene();
    this.scene.fog = new THREE.FogExp2(0x02040a, 0.028);

    this.camera = new THREE.PerspectiveCamera(
      48, window.innerWidth / window.innerHeight, 0.1, 200,
    );
    this.camera.position.set(0, 0.6, 8.4);
    this.camera.lookAt(0, 0, 0);

    // --- scene modules -------------------------------------------------
    this.core = new CoreSphere();
    this.scene.add(this.core.group);

    this.rings = new OrbitalRings();
    this.scene.add(this.rings.group);

    this.field = new ParticleField();
    this.scene.add(this.field.group);

    // dev-only: ?hide=core|rings|field (comma-separated) for headless
    // visual QA of individual scene modules
    const hide = new URLSearchParams(location.search).get('hide') || '';
    for (const key of hide.split(',')) {
      if (key === 'core') this.core.group.visible = false;
      else if (key === 'rings') this.rings.group.visible = false;
      else if (key === 'field') this.field.group.visible = false;
    }

    // subtle key light for any standard materials added later
    this.scene.add(new THREE.AmbientLight(0x223344, 1.2));

    // --- post-processing ----------------------------------------------
    this.composer = new EffectComposer(this.renderer);
    this.composer.addPass(new RenderPass(this.scene, this.camera));
    this.bloom = new UnrealBloomPass(
      new THREE.Vector2(window.innerWidth, window.innerHeight),
      0.28,   // strength
      0.30,   // radius — kept tight so the dot lattice stays crisp
      0.62,   // threshold
    );
    this.composer.addPass(this.bloom);
    this.composer.addPass(new OutputPass());

    this._onResize = () => this.resize();
    window.addEventListener('resize', this._onResize);
    this.running = false;
  }

  // ------------------------------------------------------------------- loop
  start() {
    if (this.running) return;
    this.running = true;
    this.clock.start();
    const tick = () => {
      if (!this.running) return;
      this._raf = requestAnimationFrame(tick);
      const dt = Math.min(0.05, this.clock.getDelta());
      this.elapsed += dt;
      this.update(dt, this.elapsed);
      this.composer.render();
    };
    tick();
  }

  stop() {
    this.running = false;
    if (this._raf) cancelAnimationFrame(this._raf);
  }

  update(dt, elapsed) {
    // camera: slow orbital drift + slight parallax toward the hand cursor
    const targetAz = this._camTarget.azimuth + Math.sin(elapsed * 0.05) * 0.05;
    const targetPo = this._camTarget.polar + 0.04;
    this._camCurrent.azimuth += (targetAz - this._camCurrent.azimuth) * Math.min(1, dt * 1.4);
    this._camCurrent.polar += (targetPo - this._camCurrent.polar) * Math.min(1, dt * 1.4);

    const radius = 8.4;
    const az = this._camCurrent.azimuth;
    const po = this._camCurrent.polar;
    this.camera.position.set(
      Math.sin(az) * Math.cos(po) * radius,
      0.6 + Math.sin(po) * radius * 0.5,
      Math.cos(az) * Math.cos(po) * radius,
    );
    this.camera.lookAt(0, 0, 0);

    const profile = this.core._target;
    const hue = this.core._current.hue;
    this.rings.setStateSpeed(profile.ringSpeed);
    this.rings.setStateColor(hue[0], hue[1], hue[2]);

    this.core.update(dt, elapsed, this.camera);
    this.rings.update(dt, elapsed);
    this.field.update(dt, elapsed, profile.ringSpeed);
    if (this.onFrame) this.onFrame(dt, elapsed);
  }

  /** Feed a normalized hand cursor (-1..1) for subtle camera parallax. */
  setCursorParallax(x, y) {
    this._camTarget.azimuth = -x * 0.28;
    this._camTarget.polar = y * 0.14;
  }

  resize() {
    const w = window.innerWidth;
    const h = window.innerHeight;
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this.renderer.setSize(w, h);
    this.composer.setSize(w, h);
    this.bloom.setSize(w, h);
  }

  setBloom(strength) {
    // controller emits an abstract "bloom energy" (~0.85 idle → ~1.6 loud);
    // map it to a gentle on-screen strength so the hologram never clips white.
    this.bloom.strength = THREE.MathUtils.clamp(strength * 0.42, 0.05, 1.15);
  }

  dispose() {
    this.stop();
    window.removeEventListener('resize', this._onResize);
    this.core.dispose();
    this.rings.dispose();
    this.field.dispose();
    this.renderer.dispose();
  }
}
