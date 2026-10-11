/**
 * GLSL for the central AI hologram — an "ultra realistic" projection.
 *
 * Realism cues layered on the same shared displacement so every part stays
 * welded in space:
 *   - a rolling REFRESH BEAM (uScan) sweeping the surface top→bottom, like a
 *     projector rasterizing the volume,
 *   - fine SCANLINES along latitude,
 *   - CHROMATIC FRINGING on rims (R/B channels shear near silhouettes),
 *   - a faint INSTABILITY jitter + fresnel, so it reads as projected light
 *     rather than a solid object,
 *   - a base EMITTER: light cone + ring + floating dust beneath the core.
 *
 * Everything is uniform-driven (state lerp or live audio) — never random
 * animation pretending to be signal.
 */

/**
 * Shared GLSL: rotation, deterministic per-vertex seed from the unit
 * direction (dots and the lines meeting them share the value), and the
 * displacement applied to every vertex.
 */
/* Uniform-free helpers — safe to inject into vertex AND fragment shaders. */
const HOLO_UTIL = /* glsl */ `
mat3 holoRotY(float a) {
  float c = cos(a), s = sin(a);
  return mat3(c, 0.0, -s, 0.0, 1.0, 0.0, s, 0.0, c);
}

float holoSeed(vec3 dir) {
  return fract(sin(dot(dir, vec3(12.9898, 78.233, 37.719))) * 43758.5453);
}

/* Rolling refresh beam: bright horizontal band whose latitude is uScan
   (0 = bottom, 1 = top). Returns 0..1 glow boost. */
float holoBeam(vec3 dir, float scan, float speed) {
  float bandY = mix(1.0, -1.0, fract(scan + dir.x * 0.075));
  float d = (dir.y - bandY) * 5.5;
  return exp(-d * d) * (0.65 + 0.35 * speed);
}

/* Fine holographic scanlines along latitude. */
float holoRaster(vec3 dir) {
  return 0.5 + 0.5 * sin(dir.y * 96.0);
}
`;

/* Displacement references uniforms, so it is only injected into vertex shaders. */
const HOLO_COMMON = HOLO_UTIL + /* glsl */ `
vec3 holoDisplace(vec3 base, float t, float seed) {
  vec3 dir = holoRotY(uSwirl * t) * normalize(base);

  float n = sin(dir.x * 5.3 + t * 1.7)
          * sin(dir.y * 4.1 - t * 1.3)
          * sin(dir.z * 6.7 + t * 0.9);

  float breath = uExpansion * sin(t * uPulse + seed * 6.2831);
  float audio = uDisplace * (0.6 + uAudioRms * 1.4);

  float radius = uScale * (1.0 + n * uTurbulence + breath + audio);
  vec3 pos = dir * radius;

  if (uJitter > 0.0001) {
    pos += vec3(
      sin(t * 41.0 + seed * 91.0),
      sin(t * 37.0 + seed * 77.0),
      sin(t * 43.0 + seed * 53.0)
    ) * uJitter * 0.6;
  }
  return pos;
}
`;

/** Hologram dot lattice — glowing cyan points on the geodesic vertices. */
export const HOLO_DOT_VERT = /* glsl */ `
precision highp float;

uniform float uTime;
uniform float uScale;
uniform float uDisplace;
uniform float uTurbulence;
uniform float uSwirl;
uniform float uExpansion;
uniform float uPulse;
uniform float uJitter;
uniform float uSize;
uniform float uPixelRatio;
uniform float uAudioRms;
uniform float uScan;
uniform float uScanSpeed;
uniform vec3  uBands;
uniform vec3  uColor;
uniform vec3  uColor2;

varying vec3  vColor;
varying float vAlpha;
varying float vRim;
varying float vY;

${HOLO_COMMON}

void main() {
  float t = uTime;
  vec3 base = position;
  vec3 dir = normalize(base);
  float seed = holoSeed(dir);
  vec3 pos = holoDisplace(base, t, seed);

  vec4 mv = modelViewMatrix * vec4(pos, 1.0);
  gl_Position = projectionMatrix * mv;

  vec3 vNormal = normalize(normalMatrix * dir);
  vec3 vView = normalize(-mv.xyz);
  float fres = pow(1.0 - abs(dot(vNormal, vView)), 1.6);
  vRim = fres;

  float twinkle = 0.55 + 0.45 * sin(t * 2.4 + seed * 6.2831);
  float energy = clamp(uAudioRms * 0.8 + uBands.y * 0.4, 0.0, 1.0);
  float beam = holoBeam(dir, uScan, uScanSpeed);

  float size = uSize * (0.75 + seed * 0.5) * (0.90 + energy * 0.60)
             * (0.88 + twinkle * 0.24) * (1.0 + beam * 0.5);
  gl_PointSize = size * uPixelRatio * (30.0 / max(0.001, -mv.z));

  vColor = mix(uColor, uColor2, fract(seed * 7.0));
  vAlpha = (0.20 + 0.64 * fres) * (0.45 + 0.55 * twinkle)
         + energy * 0.15
         + beam * 0.50;
  vY = dir.y;
}
`;

export const HOLO_DOT_FRAG = /* glsl */ `
precision highp float;

varying vec3  vColor;
varying float vAlpha;
varying float vRim;
varying float vY;

void main() {
  vec2 uv = gl_PointCoord - 0.5;
  float d = length(uv);
  if (d > 0.5) discard;

  /* raster aperture the sprite is drawn behind */
  float raster = 0.82 + 0.18 * sin(vY * 96.0 + uv.x * 400.0);

  float core = pow(1.0 - d * 2.0, 2.6);
  float halo = smoothstep(0.5, 0.0, d);

  /* chromatic shearing toward the rim: blue fringes blue, red fringes red */
  vec3 fringe = vColor;
  fringe.r *= 0.96 + 0.10 * vRim * 0.5;
  fringe.b *= 1.04 - 0.10 * vRim * 0.5;

  float a = (core * 0.72 + halo * 0.16) * vAlpha * raster;
  gl_FragColor = vec4(fringe * (0.42 + core * 0.92), a);
}
`;

/** Hologram line mesh — thin additive edges with drifting energy bands. */
export const HOLO_LINE_VERT = /* glsl */ `
precision highp float;

uniform float uTime;
uniform float uScale;
uniform float uDisplace;
uniform float uTurbulence;
uniform float uSwirl;
uniform float uExpansion;
uniform float uPulse;
uniform float uJitter;
uniform float uAudioRms;
uniform float uScan;
uniform float uScanSpeed;

varying float vRim;
varying float vY;
varying vec3  vDir;

${HOLO_COMMON}

void main() {
  float t = uTime;
  vec3 base = position;
  vec3 dir = normalize(base);
  float seed = holoSeed(dir);
  vec3 pos = holoDisplace(base, t, seed);

  vec4 mv = modelViewMatrix * vec4(pos, 1.0);
  gl_Position = projectionMatrix * mv;

  vec3 vNormal = normalize(normalMatrix * dir);
  vec3 vView = normalize(-mv.xyz);
  vRim = pow(1.0 - abs(dot(vNormal, vView)), 1.4);
  vY = dir.y;
  vDir = dir;
}
`;

export const HOLO_LINE_FRAG = /* glsl */ `
precision highp float;

uniform vec3  uLineColor;
uniform float uTime;
uniform float uLineOpacity;
uniform float uFlow;
uniform float uAudioRms;
uniform float uScan;
uniform float uScanSpeed;

varying float vRim;
varying float vY;
varying vec3  vDir;

${HOLO_UTIL}

void main() {
  /* energy bands drifting along latitude + a slower secondary ripple */
  float bands = 0.5 + 0.5 * sin(vY * 46.0 - uTime * 3.0 * uFlow);
  float ripple = 0.5 + 0.5 * sin(vY * 9.0 + uTime * 1.4 * uFlow);
  float raster = holoRaster(vDir);
  float beam = holoBeam(vDir, uScan, uScanSpeed);

  float glow = 0.32 + 0.60 * vRim;
  float a = uLineOpacity * glow * (0.18 + 0.40 * bands + 0.10 * ripple)
          * (0.86 + 0.14 * raster)
          + beam * 0.34 * glow;
  a += uAudioRms * 0.12 * glow;

  vec3 col = uLineColor * (0.52 + 0.72 * vRim + bands * 0.28)
           + vec3(0.08, 0.04, 0.02) * beam;
  col.r *= 0.96 + 0.08 * vRim;
  col.b *= 1.04 - 0.08 * vRim;

  gl_FragColor = vec4(col, clamp(a, 0.0, 1.0));
}
`;

/** Fresnel "glass" shell around the core — translucent, edge-lit. */
export const GLASS_VERT = /* glsl */ `
varying vec3 vNormal;
varying vec3 vView;
void main() {
  vNormal = normalize(normalMatrix * normal);
  vec4 mv = modelViewMatrix * vec4(position, 1.0);
  vView = normalize(-mv.xyz);
  gl_Position = projectionMatrix * mv;
}
`;

export const GLASS_FRAG = /* glsl */ `
precision highp float;
uniform vec3 uColor;
uniform float uTime;
uniform float uOpacity;
uniform float uAudioRms;
uniform float uScan;
uniform float uScanSpeed;
varying vec3 vNormal;
varying vec3 vView;

float glassBeam(vec3 n, float scan, float speed) {
  float bandY = mix(1.0, -1.0, fract(scan));
  float d = (n.y - bandY) * 4.0;
  return exp(-d * d) * (0.6 + 0.4 * speed);
}

void main() {
  vec3 n = normalize(vNormal);
  float fres = pow(1.0 - abs(dot(n, normalize(vView))), 2.2);
  float raster = 0.5 + 0.5 * sin(n.y * 160.0 + uTime * 0.8);
  float beam = glassBeam(n, uScan, uScanSpeed);
  vec3 col = uColor * (0.20 + fres * 2.2 + raster * 0.04 + beam * 0.45 + uAudioRms * 0.3);
  col = mix(col, vec3(1.10), fres * 0.42);          // near-white rim, like the reference
  col.r *= 0.97 + 0.05 * fres;
  col.b *= 1.03 - 0.05 * fres;
  float a = clamp(fres * 0.85 + 0.05 + uAudioRms * 0.12 + beam * 0.20, 0.0, 1.0) * uOpacity;
  gl_FragColor = vec4(col, a);
}
`;

/** Volumetric-looking billboard glow (additive halo behind the core). */
export const GLOW_VERT = /* glsl */ `
varying vec2 vUv;
void main() {
  vUv = uv;
  gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
}
`;

export const GLOW_FRAG = /* glsl */ `
precision highp float;
uniform vec3 uColor;
uniform float uIntensity;
uniform float uTime;
varying vec2 vUv;

void main() {
  float d = length(vUv - 0.5) * 2.0;
  if (d > 1.0) discard;
  float g = pow(1.0 - d, 3.0);
  float flicker = 0.94 + 0.06 * sin(uTime * 3.1) * sin(uTime * 1.7);
  gl_FragColor = vec4(uColor * g * uIntensity * flicker * 0.28, g * uIntensity * 0.28);
}
`;

/** Luminous volume fill inside the lattice — reads as solid projected light
    (the interior between dots/edges glows rather than showing empty space). */
export const FILL_VERT = /* glsl */ `
varying vec3 vNormal;
varying vec3 vView;
varying vec3 vDir;
void main() {
  vDir = normalize(position);
  vNormal = normalize(normalMatrix * vDir);
  vec4 mv = modelViewMatrix * vec4(position, 1.0);
  vView = normalize(-mv.xyz);
  gl_Position = projectionMatrix * mv;
}
`;

export const FILL_FRAG = /* glsl */ `
precision highp float;
uniform vec3  uColor;
uniform float uTime;
uniform float uOpacity;
uniform float uAudioRms;
uniform float uScan;
uniform float uScanSpeed;
varying vec3 vNormal;
varying vec3 vView;
varying vec3 vDir;

void main() {
  vec3 n = normalize(vNormal);
  float fres = pow(1.0 - abs(dot(n, normalize(vView))), 2.2);
  float bandY = mix(1.0, -1.0, fract(uScan + vDir.x * 0.075));
  float d = (vDir.y - bandY) * 5.5;
  float beam = exp(-d * d) * (0.65 + 0.35 * uScanSpeed);
  vec3 col = uColor * (0.32 + fres * 1.35 + beam * 0.5 + uAudioRms * 0.25);
  col.r *= 0.97 + 0.05 * fres;
  col.b *= 1.03 - 0.05 * fres;
  float a = clamp(uOpacity * (0.85 + 0.15 * fres) + beam * 0.16 + uAudioRms * 0.05, 0.0, 1.0);
  gl_FragColor = vec4(col, a);
}
`;

/** Base light cone — the shaft the core is projected through. */
export const CONE_VERT = /* glsl */ `
varying vec2 vUv;
void main() {
  vUv = uv;
  gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
}
`;

export const CONE_FRAG = /* glsl */ `
precision highp float;
uniform vec3  uColor;
uniform float uIntensity;
uniform float uTime;
uniform float uScan;
varying vec2 vUv;

void main() {
  /* stronger where the emitter sits (bottom), fading toward the core */
  float p = pow(1.0 - vUv.y, 2.4);
  float shimmer = 0.82 + 0.18 * sin(vUv.x * 24.0 - uTime * 1.4)
                            * sin(vUv.y * 14.0 + uTime * 0.9);
  float pulse = 0.75 + 0.25 * sin(uTime * (2.0 + uScan * 2.0));
  float a = p * shimmer * pulse * uIntensity;
  gl_FragColor = vec4(uColor * a * 0.34, a);
}
`;

/** Emitter ring at the base of the cone. */
export const RING_VERT = /* glsl */ `
varying vec3 vNormal;
varying vec3 vView;
void main() {
  vNormal = normalize(normalMatrix * normal);
  vec4 mv = modelViewMatrix * vec4(position, 1.0);
  vView = normalize(-mv.xyz);
  gl_Position = projectionMatrix * mv;
}
`;

export const RING_FRAG = /* glsl */ `
precision highp float;
uniform vec3 uColor;
uniform float uTime;
uniform float uIntensity;
uniform float uScan;
varying vec3 vNormal;
varying vec3 vView;

void main() {
  float fres = pow(1.0 - abs(dot(normalize(vNormal), normalize(vView))), 1.8);
  float pulse = 0.55 + 0.45 * sin(uTime * 2.4 + uScan * 6.2831);
  float a = clamp(0.16 + fres * 0.8, 0.0, 1.0) * pulse * uIntensity;
  gl_FragColor = vec4(uColor * a * 1.0, a);
}
`;

/** Holographic debris — motes of dust drifting through the projection. */
export const DUST_VERT = /* glsl */ `
precision highp float;
attribute float aSeed;
attribute float aScale;
uniform float uTime;
uniform float uPixelRatio;
varying float vSeed;

void main() {
  vec3 p = position;
  p.y += 0.012 * sin(uTime * 0.5 + aSeed * 40.0);
  vec4 mv = modelViewMatrix * vec4(p, 1.0);
  gl_Position = projectionMatrix * mv;
  gl_PointSize = aScale * uPixelRatio * (140.0 / max(0.001, -mv.z));
  vSeed = aSeed;
}
`;

export const DUST_FRAG = /* glsl */ `
precision highp float;
uniform vec3 uColor;
uniform float uTime;
varying float vSeed;

void main() {
  vec2 uv = gl_PointCoord - 0.5;
  float d = length(uv);
  if (d > 0.5) discard;
  float a = (1.0 - d * 2.0);
  float tw = 0.40 + 0.60 * sin(uTime * 1.8 + vSeed * 6.2831);
  gl_FragColor = vec4(uColor, a * a * tw * 0.45);
}
`;