/**
 * OrbitalRings — multiple concentric orbital structures around the core.
 *
 * Each ring has its own radius, tilt and speed; audio increases speed,
 * opacity and a small radial pulse. Procedural only: torus geometry, dashed
 * line loops and travelling nodes.
 */
import * as THREE from 'three';

const RING_DEFS = [
  { radius: 1.62, tube: 0.006, y:  0.42, tilt: [0.55, 0.30, 0.00], speed: 0.20, color: 0x37c8ff, opacity: 0.16, segments: 160 },
  { radius: 2.00, tube: 0.004, y: -0.55, tilt: [1.20, 0.45, 0.00], speed: -0.15, color: 0x6fe0ff, opacity: 0.12, segments: 180 },
  { radius: 2.45, tube: 0.006, y:  0.80, tilt: [0.35, 0.95, 0.00], speed: 0.10, color: 0x1fa8f0, opacity: 0.10, segments: 192 },
  { radius: 2.90, tube: 0.003, y: -0.90, tilt: [1.55, 0.20, 0.00], speed: -0.07, color: 0xa8eeff, opacity: 0.08, segments: 220 },
  { radius: 1.95, tube: 0.002, y:  0.05, tilt: [1.30, 1.25, 0.00], speed: 0.05, color: 0x37c8ff, opacity: 0.06, segments: 256 },
];

const NODE_COUNT_PER_RING = 3;

export class OrbitalRings {
  constructor() {
    this.group = new THREE.Group();
    this.rings = [];
    this._audio = { speedBoost: 0, radiusBoost: 0, opacityBoost: 0 };
    this._stateSpeed = 1.0;
    this._tint = new THREE.Color(0x37c8ff);   // leans to the active state hue

    for (const def of RING_DEFS) {
      const ring = this._buildRing(def);
      this.rings.push(ring);
      this.group.add(ring.pivot);
    }
  }

  _buildRing(def) {
    const pivot = new THREE.Group();
    pivot.rotation.set(...def.tilt);
    pivot.position.y = def.y ?? 0;

    const mesh = new THREE.Mesh(
      new THREE.TorusGeometry(def.radius, def.tube, 8, def.segments),
      new THREE.MeshBasicMaterial({
        color: def.color,
        transparent: true,
        opacity: def.opacity,
        blending: THREE.AdditiveBlending,
        depthWrite: false,
      }),
    );
    mesh.rotation.x = Math.PI / 2;      // torus lies in XZ after this
    pivot.add(mesh);

    const baseColor = new THREE.Color(def.color);

    // dashed technical circle (adds the "instrument" look)
    const dashed = this._dashedCircle(def.radius * 1.045, def.color);
    dashed.rotation.x = Math.PI / 2;
    pivot.add(dashed);

    // travelling nodes
    const nodes = [];
    for (let i = 0; i < NODE_COUNT_PER_RING; i++) {
      const node = new THREE.Mesh(
        new THREE.SphereGeometry(def.tube * 3.4 + 0.012, 8, 8),
        new THREE.MeshBasicMaterial({
          color: def.color, transparent: true, opacity: 0.95,
          blending: THREE.AdditiveBlending, depthWrite: false,
        }),
      );
      pivot.add(node);
      nodes.push({ mesh: node, phase: (i / NODE_COUNT_PER_RING) * Math.PI * 2 });
    }

    return { pivot, mesh, dashed, nodes, def, baseRadius: def.radius, baseColor };
  }

  _dashedCircle(radius, color) {
    const segments = 96;
    const points = [];
    for (let i = 0; i < segments; i++) {
      if (i % 3 === 2) continue;   // dash gap
      const a0 = (i / segments) * Math.PI * 2;
      const a1 = ((i + 1) / segments) * Math.PI * 2;
      points.push(new THREE.Vector3(Math.cos(a0) * radius, 0, Math.sin(a0) * radius));
      points.push(new THREE.Vector3(Math.cos(a1) * radius, 0, Math.sin(a1) * radius));
    }
    const geo = new THREE.BufferGeometry().setFromPoints(points);
    return new THREE.LineSegments(geo, new THREE.LineBasicMaterial({
      color, transparent: true, opacity: 0.14,
      blending: THREE.AdditiveBlending, depthWrite: false,
    }));
  }

  setStateSpeed(multiplier) { this._stateSpeed = multiplier; }

  /** Tint rings toward the active state hue (smoothly lerped in update). */
  setStateColor(r, g, b) { this._tint.setRGB(r, g, b); }

  setAudio({ speedBoost = 0, radiusBoost = 0, opacityBoost = 0 } = {}) {
    this._audio = { speedBoost, radiusBoost, opacityBoost };
  }

  update(dt, elapsed) {
    const speedFactor = this._stateSpeed + this._audio.speedBoost;
    for (const ring of this.rings) {
      const { def, mesh, nodes, baseRadius } = ring;
      ring.pivot.rotation.z += def.speed * speedFactor * dt;

      const scale = 1 + this._audio.radiusBoost;
      ring.pivot.scale.setScalar(scale);

      const targetOpacity = Math.min(1, def.opacity * (1 + this._audio.opacityBoost * 1.6));
      mesh.material.opacity += (targetOpacity - mesh.material.opacity) * Math.min(1, dt * 6);

      // drift each ring's colour toward (base → state tint) blend
      const targetColor = ring.baseColor.clone().lerp(this._tint, 0.55);
      const ck = Math.min(1, dt * 3);
      mesh.material.color.lerp(targetColor, ck);
      ring.dashed.material.color.lerp(targetColor, ck);
      for (const node of nodes) {
        node.mesh.material.color.lerp(targetColor, ck);
      }

      const nodeSpeed = 0.7 * speedFactor * Math.sign(def.speed || 1);
      for (const node of nodes) {
        const a = node.phase + elapsed * nodeSpeed;
        node.mesh.position.set(Math.cos(a) * baseRadius, 0, Math.sin(a) * baseRadius);
        node.mesh.material.opacity = 0.55 + 0.45 * Math.sin(a * 3 + elapsed);
      }
    }
  }

  dispose() {
    for (const ring of this.rings) {
      ring.mesh.geometry.dispose();
      ring.mesh.material.dispose();
      ring.dashed.geometry.dispose();
      ring.dashed.material.dispose();
      for (const node of ring.nodes) {
        node.mesh.geometry.dispose();
        node.mesh.material.dispose();
      }
    }
  }
}
