/**
 * CoreSphere — the central AI hologram.
 *
 * A cyan hologram rendered as co-located geodesic structures:
 *   - a DOT lattice (Points) on the icosphere vertices
 *   - the matching LINE mesh (LineSegments) along the icosphere edges
 *   - a luminous FILL volume inside the lattice so it reads as solid light
 * wrapped in a fresnel glass shell, a faint double-exposure "ghost" shell,
 * a volumetric glow billboard, and a projection base (light cone + emitter
 * ring + floating dust + a point light) so it reads as projected light.
 *
 * Dots and lines share the same vertex set and the same GLSL displacement
 * function, so the lines stay welded to the dots as the hologram swirls.
 * A rolling scan beam (uScan) sweeps the surface like a projector raster.
 *
 * 6 states, each a uniform profile that is *lerped* (never snapped) in JS;
 * audio is fed in through setAudio() (from AudioReactiveController).
 */
import * as THREE from 'three';
import {
  HOLO_DOT_VERT, HOLO_DOT_FRAG, HOLO_LINE_VERT, HOLO_LINE_FRAG,
  GLASS_VERT, GLASS_FRAG, GLOW_VERT, GLOW_FRAG,
  FILL_VERT, FILL_FRAG,
  CONE_VERT, CONE_FRAG, RING_VERT, RING_FRAG, DUST_VERT, DUST_FRAG,
} from '../shaders/sphere.js';

/** Per-state uniform targets. Values are lerped in update(). Hues match the
 *  HUD STATE_COLORS palette so hologram + text agree per state. */
export const STATE_PROFILES = {
  IDLE:       { scale: 1.00, turbulence: 0.05, swirl:  0.10, expansion: 0.030, pulse: 0.9, jitter: 0.000, size: 2.2, glow: 0.90, flow: 1.0, lineOpacity: 0.38, ringSpeed: 1.0, scan: 0.14, hue: [0.30, 0.89, 1.00], hue2: [0.85, 0.96, 1.00] },
  LISTENING:  { scale: 1.05, turbulence: 0.10, swirl:  0.22, expansion: 0.090, pulse: 2.2, jitter: 0.000, size: 2.4, glow: 1.00, flow: 1.5, lineOpacity: 0.46, ringSpeed: 1.6, scan: 0.30, hue: [0.36, 1.00, 0.69], hue2: [0.72, 1.00, 0.90] },
  THINKING:   { scale: 1.02, turbulence: 0.34, swirl:  1.05, expansion: 0.055, pulse: 3.1, jitter: 0.008, size: 2.3, glow: 0.90, flow: 3.0, lineOpacity: 0.58, ringSpeed: 3.2, scan: 0.45, hue: [1.00, 0.78, 0.36], hue2: [1.00, 0.92, 0.70] },
  SPEAKING:   { scale: 1.04, turbulence: 0.14, swirl:  0.35, expansion: 0.130, pulse: 6.0, jitter: 0.000, size: 2.6, glow: 1.00, flow: 2.2, lineOpacity: 0.48, ringSpeed: 2.2, scan: 0.60, hue: [0.66, 0.48, 1.00], hue2: [0.83, 0.72, 1.00] },
  EXECUTING:  { scale: 0.97, turbulence: 0.20, swirl: -0.75, expansion: 0.070, pulse: 4.4, jitter: 0.020, size: 2.4, glow: 0.95, flow: 4.0, lineOpacity: 0.62, ringSpeed: 4.0, scan: 0.75, hue: [1.00, 0.70, 0.28], hue2: [1.00, 0.88, 0.60] },
  ERROR:      { scale: 0.92, turbulence: 0.55, swirl:  1.80, expansion: 0.040, pulse: 8.5, jitter: 0.130, size: 2.8, glow: 1.10, flow: 5.5, lineOpacity: 0.74, ringSpeed: 5.5, scan: 1.10, hue: [1.00, 0.30, 0.43], hue2: [1.00, 0.62, 0.62] },
};

const GEO_DETAIL = 4;   // icosphere subdivision → 2562 vertices, 7680 edges
const DUST_COUNT = 420;

export class CoreSphere {
  constructor() {
    this.group = new THREE.Group();
    this.group.scale.setScalar(2.1);   // core is the hero of the scene
    this.group.position.y = -0.2;      // sits slightly below center, like the reference
    this.state = 'IDLE';
    this._current = {
      ...STATE_PROFILES.IDLE,
      hue: [...STATE_PROFILES.IDLE.hue],
      hue2: [...STATE_PROFILES.IDLE.hue2],
    };
    this._target = STATE_PROFILES.IDLE;
    this._audio = { displace: 0, scaleBoost: 0, glowBoost: 0, rms: 0 };
    this._scan = 0;

    this._buildHologram();

    this.fill = this._buildFill();
    this.group.add(this.fill);

    this.glass = this._buildShell(0.40, 1.04, 0.15, 0.05, 3);
    this.glassMaterial = this.glass.mat;
    this.glass = this.glass.mesh;
    this.group.add(this.glass);

    this.ghost = this._buildShell(0.13, 1.07, -0.22, 0.08, 2);
    this.ghostMaterial = this.ghost.mat;
    this.ghost = this.ghost.mesh;
    this.ghost.position.set(0, -0.05, -0.10);
    this.ghost.renderOrder = -1;
    this.group.add(this.ghost);

    this.glow = this._buildGlow();
    this.group.add(this.glow);

    this._buildBase();
  }

  // ------------------------------------------------------------------ build
  _buildHologram() {
    const ico = new THREE.IcosahedronGeometry(1.0, GEO_DETAIL);

    // --- dots: de-duplicated icosphere vertices ------------------------
    const src = ico.getAttribute('position');
    const seen = new Set();
    const verts = [];
    for (let i = 0; i < src.count; i++) {
      const x = src.getX(i), y = src.getY(i), z = src.getZ(i);
      const key = `${x.toFixed(3)},${y.toFixed(3)},${z.toFixed(3)}`;
      if (seen.has(key)) continue;
      seen.add(key);
      verts.push(x, y, z);
    }

    const dotGeo = new THREE.BufferGeometry();
    dotGeo.setAttribute('position', new THREE.Float32BufferAttribute(verts, 3));
    dotGeo.boundingSphere = new THREE.Sphere(new THREE.Vector3(), 3);

    const p = this._current;
    this.dotMaterial = new THREE.ShaderMaterial({
      vertexShader: HOLO_DOT_VERT,
      fragmentShader: HOLO_DOT_FRAG,
      transparent: true,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
      uniforms: {
        uTime: { value: 0 },
        uScale: { value: p.scale },
        uDisplace: { value: 0 },
        uTurbulence: { value: p.turbulence },
        uSwirl: { value: p.swirl },
        uExpansion: { value: p.expansion },
        uPulse: { value: p.pulse },
        uJitter: { value: p.jitter },
        uSize: { value: p.size },
        uPixelRatio: { value: Math.min(window.devicePixelRatio || 1, 2) },
        uAudioRms: { value: 0 },
        uBands: { value: new THREE.Vector3(0, 0, 0) },
        uColor: { value: new THREE.Color(...p.hue) },
        uColor2: { value: new THREE.Color(...p.hue2) },
        uScan: { value: 0 },
        uScanSpeed: { value: p.scan },
      },
    });
    this.dots = new THREE.Points(dotGeo, this.dotMaterial);
    this.group.add(this.dots);

    // --- lines: icosphere edges (same vertices as the dots) ------------
    const lineGeo = new THREE.WireframeGeometry(ico);
    lineGeo.boundingSphere = new THREE.Sphere(new THREE.Vector3(), 3);

    this.lineMaterial = new THREE.ShaderMaterial({
      vertexShader: HOLO_LINE_VERT,
      fragmentShader: HOLO_LINE_FRAG,
      transparent: true,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
      uniforms: {
        uTime: { value: 0 },
        uScale: { value: p.scale },
        uDisplace: { value: 0 },
        uTurbulence: { value: p.turbulence },
        uSwirl: { value: p.swirl },
        uExpansion: { value: p.expansion },
        uPulse: { value: p.pulse },
        uJitter: { value: p.jitter },
        uLineColor: { value: new THREE.Color(...p.hue) },
        uLineOpacity: { value: p.lineOpacity },
        uFlow: { value: p.flow },
        uAudioRms: { value: 0 },
        uScan: { value: 0 },
        uScanSpeed: { value: p.scan },
      },
    });
    this.lines = new THREE.LineSegments(lineGeo, this.lineMaterial);
    this.group.add(this.lines);

    ico.dispose();
  }

  _buildShell(opacity, radius, rotY, rotX, detail) {
    const p = this._current;
    const mat = new THREE.ShaderMaterial({
      vertexShader: GLASS_VERT,
      fragmentShader: GLASS_FRAG,
      transparent: true,
      depthWrite: false,
      side: THREE.DoubleSide,
      blending: THREE.AdditiveBlending,
      uniforms: {
        uColor: { value: new THREE.Color(...p.hue) },
        uTime: { value: 0 },
        uOpacity: { value: opacity },
        uAudioRms: { value: 0 },
        uScan: { value: 0 },
        uScanSpeed: { value: p.scan },
      },
    });
    const mesh = new THREE.Mesh(new THREE.IcosahedronGeometry(radius, detail), mat);
    mesh.rotation.y = rotY;
    mesh.rotation.x = rotX;
    return { mesh, mat };
  }

  _buildGlow() {
    const p = this._current;
    this.glowMaterial = new THREE.ShaderMaterial({
      vertexShader: GLOW_VERT,
      fragmentShader: GLOW_FRAG,
      transparent: true,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
      uniforms: {
        uColor: { value: new THREE.Color(...p.hue) },
        uIntensity: { value: p.glow },
        uTime: { value: 0 },
      },
    });
    const mesh = new THREE.Mesh(new THREE.PlaneGeometry(3.6, 3.6), this.glowMaterial);
    mesh.renderOrder = -1;
    return mesh;
  }

  /** Luminous volume inside the lattice — the solid-light look. */
  _buildFill() {
    const p = this._current;
    this.fillMaterial = new THREE.ShaderMaterial({
      vertexShader: FILL_VERT,
      fragmentShader: FILL_FRAG,
      transparent: true,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
      uniforms: {
        uColor: { value: new THREE.Color(...p.hue) },
        uOpacity: { value: p.glow * 0.16 },
        uTime: { value: 0 },
        uAudioRms: { value: 0 },
        uScan: { value: 0 },
        uScanSpeed: { value: p.scan },
      },
    });
    const mesh = new THREE.Mesh(new THREE.IcosahedronGeometry(0.97, 2), this.fillMaterial);
    mesh.renderOrder = -3;   // behind dots/lines/glass
    return mesh;
  }

  _buildBase() {
    const p = this._current;
    const amber = new THREE.Color(...p.hue);

    // --- light cone: the shaft the core is projected through -----------
    this.coneMaterial = new THREE.ShaderMaterial({
      vertexShader: CONE_VERT,
      fragmentShader: CONE_FRAG,
      transparent: true,
      depthWrite: false,
      side: THREE.DoubleSide,
      blending: THREE.AdditiveBlending,
      uniforms: {
        uColor: { value: amber.clone() },
        uIntensity: { value: 0.22 },
        uTime: { value: 0 },
        uScan: { value: 0 },
      },
    });
    const cone = new THREE.Mesh(
      new THREE.CylinderGeometry(0.18, 1.0, 1.6, 48, 1, true),
      this.coneMaterial,
    );
    cone.position.y = -0.80;
    cone.renderOrder = -2;
    this.cone = cone;

    // --- emitter ring where the cone meets the floor --------------------
    this.ringMaterial = new THREE.ShaderMaterial({
      vertexShader: RING_VERT,
      fragmentShader: RING_FRAG,
      transparent: true,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
      uniforms: {
        uColor: { value: amber.clone() },
        uTime: { value: 0 },
        uIntensity: { value: 0.8 },
        uScan: { value: 0 },
      },
    });
    const ring = new THREE.Mesh(
      new THREE.TorusGeometry(0.92, 0.014, 8, 72),
      this.ringMaterial,
    );
    ring.rotation.x = -Math.PI / 2;
    ring.position.y = -1.58;
    this.ring = ring;

    // --- floating holographic debris inside the cone --------------------
    this.dustMaterial = new THREE.ShaderMaterial({
      vertexShader: DUST_VERT,
      fragmentShader: DUST_FRAG,
      transparent: true,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
      uniforms: {
        uColor: { value: amber.clone() },
        uTime: { value: 0 },
        uPixelRatio: { value: this.dotMaterial.uniforms.uPixelRatio.value },
      },
    });
    const pos = new Float32Array(DUST_COUNT * 3);
    const seed = new Float32Array(DUST_COUNT);
    const scale = new Float32Array(DUST_COUNT);
    for (let i = 0; i < DUST_COUNT; i++) {
      const r = Math.random() * 0.92;
      const a = Math.random() * Math.PI * 2;
      const y = -1.55 + Math.random() * 1.5;
      const taper = 0.16 + (0.84 * (y + 1.55) / 1.5);
      pos[i * 3] = Math.cos(a) * r * taper;
      pos[i * 3 + 1] = y;
      pos[i * 3 + 2] = Math.sin(a) * r * taper;
      seed[i] = Math.random();
      scale[i] = 1.5 + Math.random() * 3.0;
    }
    const dustGeo = new THREE.BufferGeometry();
    dustGeo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
    dustGeo.setAttribute('aSeed', new THREE.Float32BufferAttribute(seed, 1));
    dustGeo.setAttribute('aScale', new THREE.Float32BufferAttribute(scale, 1));
    const dust = new THREE.Points(dustGeo, this.dustMaterial);
    dust.renderOrder = 2;
    this.dust = dust;

    this.baseLight = new THREE.PointLight(amber, 0.4, 8, 2);
    this.baseLight.position.y = -1.58;

    this.group.add(this.cone, this.ring, this.dust, this.baseLight);
  }

  // ----------------------------------------------------------------- inputs
  setState(name) {
    const profile = STATE_PROFILES[name] || STATE_PROFILES.IDLE;
    this.state = STATE_PROFILES[name] ? name : 'IDLE';
    this._target = profile;
  }

  /** Parameters produced by AudioReactiveController (already smoothed). */
  setAudio({ displace = 0, scaleBoost = 0, glowBoost = 0, rms = 0, bands = [0, 0, 0] } = {}) {
    this._audio = { displace, scaleBoost, glowBoost, rms };
    this.dotMaterial.uniforms.uAudioRms.value = rms;
    this.dotMaterial.uniforms.uBands.value.set(bands[0] || 0, bands[1] || 0, bands[2] || 0);
    this.lineMaterial.uniforms.uAudioRms.value = rms;
    this.glassMaterial.uniforms.uAudioRms.value = rms;
    if (this.ghostMaterial) this.ghostMaterial.uniforms.uAudioRms.value = rms;
    this.fillMaterial.uniforms.uAudioRms.value = rms;
  }

  // ----------------------------------------------------------------- update
  update(dt, elapsed, camera) {
    const cur = this._current;
    const tgt = this._target;
    const k = 1 - Math.exp(-3.0 * dt);   // frame-rate independent lerp

    cur.scale += ((tgt.scale + this._audio.scaleBoost) - cur.scale) * k;
    cur.turbulence += (tgt.turbulence - cur.turbulence) * k;
    cur.swirl += (tgt.swirl - cur.swirl) * k;
    cur.expansion += (tgt.expansion - cur.expansion) * k;
    cur.pulse += (tgt.pulse - cur.pulse) * k;
    cur.jitter += (tgt.jitter - cur.jitter) * k;
    cur.size += (tgt.size - cur.size) * k;
    cur.glow += ((tgt.glow + this._audio.glowBoost) - cur.glow) * k;
    cur.flow += (tgt.flow - cur.flow) * k;
    cur.lineOpacity += (tgt.lineOpacity - cur.lineOpacity) * k;
    cur.scan += (tgt.scan - cur.scan) * k;
    for (let i = 0; i < 3; i++) {
      cur.hue[i] += (tgt.hue[i] - cur.hue[i]) * k;
      cur.hue2[i] += (tgt.hue2[i] - cur.hue2[i]) * k;
    }

    // rolling projector refresh beam
    this._scan = (this._scan + dt * cur.scan) % 1.0;

    const d = this.dotMaterial.uniforms;
    d.uTime.value = elapsed;
    d.uScale.value = cur.scale;
    d.uDisplace.value = this._audio.displace;
    d.uTurbulence.value = cur.turbulence;
    d.uSwirl.value = cur.swirl;
    d.uExpansion.value = cur.expansion;
    d.uPulse.value = cur.pulse;
    d.uJitter.value = cur.jitter;
    d.uSize.value = cur.size;
    d.uColor.value.setRGB(cur.hue[0], cur.hue[1], cur.hue[2]);
    d.uColor2.value.setRGB(cur.hue2[0], cur.hue2[1], cur.hue2[2]);
    d.uScan.value = this._scan;
    d.uScanSpeed.value = cur.scan;

    const l = this.lineMaterial.uniforms;
    l.uTime.value = elapsed;
    l.uScale.value = cur.scale;
    l.uDisplace.value = this._audio.displace;
    l.uTurbulence.value = cur.turbulence;
    l.uSwirl.value = cur.swirl;
    l.uExpansion.value = cur.expansion;
    l.uPulse.value = cur.pulse;
    l.uJitter.value = cur.jitter;
    l.uFlow.value = cur.flow;
    l.uLineOpacity.value = cur.lineOpacity;
    l.uLineColor.value.setRGB(cur.hue[0], cur.hue[1], cur.hue[2]);
    l.uScan.value = this._scan;
    l.uScanSpeed.value = cur.scan;

    this.glassMaterial.uniforms.uTime.value = elapsed;
    this.glassMaterial.uniforms.uColor.value.setRGB(cur.hue[0], cur.hue[1], cur.hue[2]);
    this.glassMaterial.uniforms.uOpacity.value = 0.30 + cur.glow * 0.10;
    this.glassMaterial.uniforms.uScan.value = this._scan;
    this.glassMaterial.uniforms.uScanSpeed.value = cur.scan;

    this.ghostMaterial.uniforms.uTime.value = elapsed;
    this.ghostMaterial.uniforms.uColor.value.setRGB(cur.hue[0], cur.hue[1], cur.hue[2]);
    this.ghostMaterial.uniforms.uScan.value = this._scan;
    this.ghostMaterial.uniforms.uScanSpeed.value = cur.scan;

    this.glowMaterial.uniforms.uTime.value = elapsed;
    this.glowMaterial.uniforms.uIntensity.value = cur.glow * 0.6;
    this.glowMaterial.uniforms.uColor.value.setRGB(cur.hue[0], cur.hue[1], cur.hue[2]);

    this.fillMaterial.uniforms.uTime.value = elapsed;
    this.fillMaterial.uniforms.uOpacity.value = 0.34 + cur.glow * 0.10;
    this.fillMaterial.uniforms.uScan.value = this._scan;
    this.fillMaterial.uniforms.uScanSpeed.value = cur.scan;
    this.fillMaterial.uniforms.uColor.value.setRGB(cur.hue[0], cur.hue[1], cur.hue[2]);

    this.coneMaterial.uniforms.uTime.value = elapsed;
    this.coneMaterial.uniforms.uScan.value = this._scan;
    this.coneMaterial.uniforms.uIntensity.value = 0.16 + cur.glow * 0.10;
    this.coneMaterial.uniforms.uColor.value.setRGB(cur.hue[0], cur.hue[1], cur.hue[2]);

    this.ringMaterial.uniforms.uTime.value = elapsed;
    this.ringMaterial.uniforms.uScan.value = this._scan;
    this.ringMaterial.uniforms.uIntensity.value = 0.30 + cur.glow * 0.30;
    this.ringMaterial.uniforms.uColor.value.setRGB(cur.hue[0], cur.hue[1], cur.hue[2]);

    this.dustMaterial.uniforms.uTime.value = elapsed;
    this.dustMaterial.uniforms.uColor.value.setRGB(cur.hue[0], cur.hue[1], cur.hue[2]);

    this.baseLight.color.setRGB(cur.hue[0], cur.hue[1], cur.hue[2]);
    this.baseLight.intensity = 0.6 + cur.glow * 0.6;

    if (camera) this.glow.quaternion.copy(camera.quaternion);   // billboard

    this.glass.rotation.y += dt * 0.15;
    this.glass.rotation.x += dt * 0.05;
    this.ghost.rotation.y -= dt * 0.09;
    this.ghost.rotation.x += dt * 0.03;
  }

  dispose() {
    this.dots.geometry.dispose();
    this.dotMaterial.dispose();
    this.lines.geometry.dispose();
    this.lineMaterial.dispose();
    this.glass.geometry.dispose();
    this.glassMaterial.dispose();
    this.ghost.geometry.dispose();
    this.ghostMaterial.dispose();
    this.glow.geometry.dispose();
    this.glowMaterial.dispose();
    this.fill.geometry.dispose();
    this.fillMaterial.dispose();
    this.cone.geometry.dispose();
    this.coneMaterial.dispose();
    this.ring.geometry.dispose();
    this.ringMaterial.dispose();
    this.dust.geometry.dispose();
    this.dustMaterial.dispose();
  }
}