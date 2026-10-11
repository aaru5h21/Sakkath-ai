/**
 * ParticleField — background starfield + procedural particle streams.
 *
 * Everything is GPU-driven: the star buffer is static (twinkle in the shader)
 * and stream particles flow along helical arms computed in the vertex shader
 * from a per-particle phase. Audio modulates stream speed/brightness.
 */
import * as THREE from 'three';

const STAR_VERT = /* glsl */ `
attribute float aSeed;
uniform float uTime;
uniform float uPixelRatio;
varying float vTwinkle;
varying float vDepth;
void main() {
  vec4 mv = modelViewMatrix * vec4(position, 1.0);
  gl_Position = projectionMatrix * mv;
  float tw = 0.55 + 0.45 * sin(uTime * (0.6 + aSeed * 2.4) + aSeed * 40.0);
  vTwinkle = tw;
  vDepth = clamp(-mv.z / 40.0, 0.0, 1.0);
  gl_PointSize = (0.7 + aSeed * 1.8) * uPixelRatio * (120.0 / max(0.001, -mv.z));
}
`;

const STAR_FRAG = /* glsl */ `
precision highp float;
varying float vTwinkle;
varying float vDepth;
void main() {
  vec2 uv = gl_PointCoord - 0.5;
  float d = length(uv);
  if (d > 0.5) discard;
  float a = smoothstep(0.5, 0.0, d) * vTwinkle * (0.35 + 0.65 * (1.0 - vDepth));
  vec3 col = mix(vec3(0.55, 0.82, 1.0), vec3(1.0, 0.95, 0.85), vTwinkle * 0.5);
  gl_FragColor = vec4(col, a * 0.7);
}
`;

const STREAM_VERT = /* glsl */ `
attribute float aT;        // 0..1 position along the arm
attribute float aArm;      // arm index
attribute float aRadius;   // base radius
attribute float aSeed;
uniform float uTime;
uniform float uSpeed;
uniform float uPixelRatio;
varying float vFade;

void main() {
  float t = fract(aT + uTime * uSpeed * (0.6 + aSeed * 0.8));
  float angle = aArm * 2.0944 + t * 6.2831 * 2.0;
  float radius = aRadius * (0.8 + t * 0.9);
  float y = (t - 0.5) * 5.2 * (aSeed > 0.5 ? 1.0 : -1.0) * 0.35;

  vec3 pos = vec3(cos(angle) * radius, y, sin(angle) * radius);
  vec4 mv = modelViewMatrix * vec4(pos, 1.0);
  gl_Position = projectionMatrix * mv;

  vFade = smoothstep(0.0, 0.12, t) * (1.0 - smoothstep(0.82, 1.0, t));
  gl_PointSize = (1.2 + aSeed * 2.0) * uPixelRatio * (40.0 / max(0.001, -mv.z));
}
`;

const STREAM_FRAG = /* glsl */ `
precision highp float;
uniform vec3 uColor;
uniform float uBrightness;
varying float vFade;
void main() {
  vec2 uv = gl_PointCoord - 0.5;
  float d = length(uv);
  if (d > 0.5) discard;
  float a = smoothstep(0.5, 0.0, d) * vFade * uBrightness;
  gl_FragColor = vec4(uColor * (0.5 + vFade), a);
}
`;

export class ParticleField {
  constructor() {
    this.group = new THREE.Group();
    this._audio = { speed: 0, brightness: 0 };
    this.stars = this._buildStars();
    this.streams = this._buildStreams();
    this.group.add(this.stars, this.streams);
  }

  _buildStars() {
    const count = 3000;
    const pos = new Float32Array(count * 3);
    const seed = new Float32Array(count);
    for (let i = 0; i < count; i++) {
      // uniform-ish distribution inside a spherical shell (no center clump)
      const r = 16 + Math.random() * 34;
      const u = Math.random() * 2 - 1;
      const theta = Math.random() * Math.PI * 2;
      const s = Math.sqrt(1 - u * u);
      pos[i * 3] = r * s * Math.cos(theta);
      pos[i * 3 + 1] = r * u;
      pos[i * 3 + 2] = r * s * Math.sin(theta);
      seed[i] = Math.random();
    }
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
    geo.setAttribute('aSeed', new THREE.BufferAttribute(seed, 1));
    geo.boundingSphere = new THREE.Sphere(new THREE.Vector3(), 60);
    this.starMaterial = new THREE.ShaderMaterial({
      vertexShader: STAR_VERT, fragmentShader: STAR_FRAG,
      transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
      uniforms: {
        uTime: { value: 0 },
        uPixelRatio: { value: Math.min(window.devicePixelRatio || 1, 2) },
      },
    });
    return new THREE.Points(geo, this.starMaterial);
  }

  _buildStreams() {
    const perArm = 240;
    const arms = 3;
    const count = perArm * arms;
    const aT = new Float32Array(count);
    const aArm = new Float32Array(count);
    const aRadius = new Float32Array(count);
    const aSeed = new Float32Array(count);
    const pos = new Float32Array(count * 3);   // unused placeholder (shader computes)
    let i = 0;
    for (let arm = 0; arm < arms; arm++) {
      for (let k = 0; k < perArm; k++, i++) {
        aT[i] = k / perArm;
        aArm[i] = arm;
        aRadius[i] = 2.6 + Math.random() * 0.9;
        aSeed[i] = Math.random();
      }
    }
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
    geo.setAttribute('aT', new THREE.BufferAttribute(aT, 1));
    geo.setAttribute('aArm', new THREE.BufferAttribute(aArm, 1));
    geo.setAttribute('aRadius', new THREE.BufferAttribute(aRadius, 1));
    geo.setAttribute('aSeed', new THREE.BufferAttribute(aSeed, 1));
    geo.boundingSphere = new THREE.Sphere(new THREE.Vector3(), 12);

    this.streamMaterial = new THREE.ShaderMaterial({
      vertexShader: STREAM_VERT, fragmentShader: STREAM_FRAG,
      transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
      uniforms: {
        uTime: { value: 0 },
        uSpeed: { value: 0.05 },
        uBrightness: { value: 0.18 },
        uColor: { value: new THREE.Color(0x2fb6e8) },
        uPixelRatio: { value: Math.min(window.devicePixelRatio || 1, 2) },
      },
    });
    return new THREE.Points(geo, this.streamMaterial);
  }

  setAudio({ speed = 0, brightness = 0 } = {}) {
    this._audio = { speed, brightness };
  }

  update(dt, elapsed, stateRingSpeed = 1) {
    this.starMaterial.uniforms.uTime.value = elapsed;
    this.streamMaterial.uniforms.uTime.value = elapsed;
    this.streamMaterial.uniforms.uSpeed.value = 0.05 * stateRingSpeed + this._audio.speed * 0.25;
    const target = 0.18 + this._audio.brightness * 0.55;
    const cur = this.streamMaterial.uniforms.uBrightness.value;
    this.streamMaterial.uniforms.uBrightness.value = cur + (target - cur) * Math.min(1, dt * 5);
  }

  dispose() {
    this.stars.geometry.dispose(); this.starMaterial.dispose();
    this.streams.geometry.dispose(); this.streamMaterial.dispose();
  }
}
