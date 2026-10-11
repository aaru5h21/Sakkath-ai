/**
 * Panels — floating translucent holographic panels with live canvas content.
 *
 * Functional, not decorative: each panel renders real data (system status,
 * transcript, tool states, gesture telemetry) into a CanvasTexture.
 *
 * Interaction (driven by GestureUIBridge):
 *   open palm   → enable/disable interaction
 *   swipe       → rotate the carousel to the next panel group
 *   pinch+drag  → move a panel
 *   fist        → cancel drag / snap everything back
 */
import * as THREE from 'three';

const PANEL_VERT = /* glsl */ `
varying vec2 vUv;
void main() {
  vUv = uv;
  gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
}
`;

const PANEL_FRAG = /* glsl */ `
precision highp float;
uniform sampler2D uContent;
uniform vec3 uColor;
uniform float uTime;
uniform float uOpacity;
uniform float uHighlight;
uniform float uVisible;
varying vec2 vUv;

void main() {
  vec2 uv = vUv;
  vec4 content = texture2D(uContent, uv);

  // frame: distance to the nearest edge (0 at border, 0.5 at centre)
  vec2 e = min(uv, 1.0 - uv);
  float edgeDist = min(e.x, e.y);
  float frame = smoothstep(0.014, 0.0, edgeDist);
  float corner = smoothstep(0.09, 0.0, edgeDist);

  float scan = 0.5 + 0.5 * sin(uv.y * 220.0 - uTime * 2.4);
  float sweep = smoothstep(0.0, 0.06, abs(fract(uv.y - uTime * 0.11) - 0.5));

  vec3 base = uColor * 0.055;
  vec3 text = content.rgb * content.a * 1.35;
  vec3 border = uColor * frame * (0.9 + uHighlight * 1.4);
  vec3 glow = uColor * corner * 0.35;
  vec3 scanCol = uColor * scan * 0.035;
  vec3 sweepCol = uColor * (1.0 - sweep) * 0.05;

  vec3 col = base + text + border + glow + scanCol + sweepCol + uColor * uHighlight * 0.12;
  float alpha = (0.10 + content.a * 0.95 + frame * 0.8 + corner * 0.3)
                * uOpacity * uVisible;
  gl_FragColor = vec4(col, clamp(alpha, 0.0, 1.0));
}
`;

const PANEL_DEFS = [
  { id: 'chat',    title: 'COMM',    size: [1.9, 1.35], y:  0.75, color: new THREE.Color(0x5cffb1) },
  { id: 'gestures',title: 'TRACK',   size: [1.9, 1.15], y: -0.75, color: new THREE.Color(0xa97bff) },
];

export class Panels {
  constructor(state, radius = 3.6) {
    this.state = state;
    this.radius = radius;
    this.group = new THREE.Group();
    this.panels = [];
    this.interactionEnabled = true;
    this.carouselTarget = 0;
    this.carousel = 0;
    this.activeIndex = 0;
    this._drag = null;
    this._providers = buildProviders(state);

    PANEL_DEFS.forEach((def, i) => {
      const panel = this._buildPanel(def, i);
      this.panels.push(panel);
      this.group.add(panel.mesh);
    });
  }

  _buildPanel(def, index) {
    const [w, h] = def.size;
    const canvas = document.createElement('canvas');
    canvas.width = 512;
    canvas.height = Math.round(512 * (h / w));
    const ctx = canvas.getContext('2d');
    const texture = new THREE.CanvasTexture(canvas);
    texture.anisotropy = 4;
    texture.colorSpace = THREE.SRGBColorSpace;

    const material = new THREE.ShaderMaterial({
      vertexShader: PANEL_VERT,
      fragmentShader: PANEL_FRAG,
      transparent: true,
      depthWrite: false,
      side: THREE.DoubleSide,
      uniforms: {
        uContent: { value: texture },
        uColor: { value: def.color.clone() },
        uTime: { value: 0 },
        uOpacity: { value: 0.9 },
        uHighlight: { value: 0 },
        uVisible: { value: 1 },
      },
    });

    const mesh = new THREE.Mesh(new THREE.PlaneGeometry(w, h), material);
    const angle = (index / PANEL_DEFS.length) * Math.PI * 2;
    const base = new THREE.Vector3(Math.sin(angle) * this.radius, def.y, Math.cos(angle) * this.radius);
    mesh.position.copy(base);
    mesh.rotation.y = angle;                       // face outward → camera sees front panel
    mesh.userData.panelIndex = index;

    return {
      mesh, material, canvas, ctx, texture, def, angle, base,
      offset: new THREE.Vector3(),
      highlight: 0,
      highlightTarget: 0,
      lastDraw: 0,
      visible: index === 0 ? 1 : 0.18,
      visibleTarget: index === 0 ? 1 : 0.18,
    };
  }

  // ------------------------------------------------------------- interaction
  setInteractionEnabled(on) {
    this.interactionEnabled = on;
    if (!on) this.cancelDrag();
  }

  /** Raycast helper: NDC → first panel hit. */
  pick(ndc, camera) {
    if (!this.interactionEnabled) return null;
    const raycaster = new THREE.Raycaster();
    raycaster.setFromCamera(ndc, camera);
    const hits = raycaster.intersectObjects(this.panels.map((p) => p.mesh), false);
    if (!hits.length) return null;
    const panel = this.panels[hits[0].object.userData.panelIndex];
    return { panel, point: hits[0].point };
  }

  startDrag(panel, point) {
    this._drag = {
      panel,
      startPoint: point.clone(),
      startOffset: panel.offset.clone(),
      plane: new THREE.Plane().setFromNormalAndCoplanarPoint(
        panel.mesh.getWorldQuaternion(new THREE.Quaternion()).multiply(
          new THREE.Vector3(0, 0, 1)),
        point,
      ),
    };
    panel.highlightTarget = 1;
  }

  dragTo(ndc, camera) {
    if (!this._drag) return false;
    const raycaster = new THREE.Raycaster();
    raycaster.setFromCamera(ndc, camera);
    const hit = new THREE.Vector3();
    if (!raycaster.ray.intersectPlane(this._drag.plane, hit)) return false;
    const delta = hit.sub(this._drag.startPoint);
    // convert world delta into the panel's local frame (rotation only)
    const q = this._drag.panel.mesh.getWorldQuaternion(new THREE.Quaternion()).invert();
    delta.applyQuaternion(q);
    const next = this._drag.startOffset.clone().add(delta);
    next.x = THREE.MathUtils.clamp(next.x, -2.4, 2.4);
    next.y = THREE.MathUtils.clamp(next.y, -1.6, 1.6);
    next.z = 0;
    this._drag.panel.offset.copy(next);
    return true;
  }

  endDrag() {
    if (!this._drag) return;
    this._drag.panel.highlightTarget = 0.35;
    this._drag = null;
  }

  cancelDrag() {
    if (this._drag) {
      this._drag.panel.offset.set(0, 0, 0);
      this._drag.panel.highlightTarget = 0;
      this._drag = null;
    }
    for (const p of this.panels) {
      p.offset.multiplyScalar(0.2);
      p.highlightTarget = 0;
    }
  }

  /** Swipe → move the carousel by one panel. direction: +1 right, -1 left. */
  nudge(direction) {
    if (!this.interactionEnabled) return null;
    const count = PANEL_DEFS.length;
    this.activeIndex = (this.activeIndex + (direction > 0 ? 1 : -1) + count) % count;
    this.carouselTarget = -(this.activeIndex / count) * Math.PI * 2;
    return PANEL_DEFS[this.activeIndex].id;
  }

  reset() {
    this.activeIndex = 0;
    this.carouselTarget = 0;
    this.cancelDrag();
  }

  // ----------------------------------------------------------------- update
  update(dt, elapsed, camera) {
    const k = Math.min(1, dt * 4.5);
    this.carousel += (this.carouselTarget - this.carousel) * k;
    this.group.rotation.y = this.carousel;

    this.panels.forEach((panel, i) => {
      const isActive = i === this.activeIndex;
      panel.visible += ((isActive ? 1 : 0.16) - panel.visible) * k;
      panel.highlight += (panel.highlightTarget - panel.highlight) * Math.min(1, dt * 6);
      panel.highlightTarget = Math.max(0, panel.highlightTarget - dt * 0.4);

      const bob = Math.sin(elapsed * 0.7 + i * 1.7) * 0.045;
      panel.mesh.position.set(
        panel.base.x + panel.offset.x,
        panel.base.y + bob + panel.offset.y,
        panel.base.z + panel.offset.z,
      );
      panel.material.uniforms.uTime.value = elapsed;
      panel.material.uniforms.uHighlight.value = panel.highlight;
      panel.material.uniforms.uVisible.value = panel.visible;

      if (isActive || panel.highlight > 0.02) this._redraw(panel, elapsed);
    });
  }

  _redraw(panel, elapsed) {
    if (elapsed - panel.lastDraw < 0.25) return;     // 4 Hz is plenty for text
    panel.lastDraw = elapsed;
    const { ctx, canvas, def } = panel;
    const provider = this._providers[def.id];
    const lines = provider ? provider() : [];
    const w = canvas.width;
    const h = canvas.height;

    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = 'rgba(0, 0, 0, 0.0)';
    ctx.fillRect(0, 0, w, h);

    // header
    ctx.font = '600 20px Consolas, monospace';
    ctx.fillStyle = 'rgba(220, 245, 255, 0.95)';
    ctx.fillText(def.title, 18, 34);
    ctx.fillStyle = 'rgba(120, 170, 195, 0.75)';
    ctx.font = '14px Consolas, monospace';
    ctx.fillText(new Date().toLocaleTimeString(), w - 110, 34);
    ctx.strokeStyle = 'rgba(140, 200, 230, 0.35)';
    ctx.beginPath(); ctx.moveTo(16, 46); ctx.lineTo(w - 16, 46); ctx.stroke();

    // body
    ctx.font = '15px Consolas, monospace';
    let y = 72;
    const lineHeight = 20;
    const max = Math.floor((h - 60) / lineHeight);
    for (const line of lines.slice(0, max)) {
      ctx.fillStyle = line.color || 'rgba(180, 220, 240, 0.9)';
      const text = line.text ?? String(line);
      ctx.fillText(fit(ctx, text, w - 36), 18, y);
      y += lineHeight;
    }

    panel.texture.needsUpdate = true;
  }

  dispose() {
    for (const p of this.panels) {
      p.mesh.geometry.dispose();
      p.material.dispose();
      p.texture.dispose();
    }
  }
}

function fit(ctx, text, maxWidth) {
  if (ctx.measureText(text).width <= maxWidth) return text;
  let t = text;
  while (t.length > 1 && ctx.measureText(`${t}…`).width > maxWidth) t = t.slice(0, -1);
  return `${t}…`;
}

function buildProviders(state) {
  const sys = state;
  return {
    system: () => {
      const info = sys.systemInfo;
      if (!info) return [{ text: 'awaiting telemetry…', color: 'rgba(140,180,200,.7)' }];
      const rows = [
        ['host', info.hostname],
        ['os', `${info.system} ${info.release}`],
        ['cpu', info.cpu_percent != null ? `${info.cpu_percent}%  (${info.cpu_count}T)` : '—'],
        ['mem', info.memory ? `${info.memory.percent}%  ${info.memory.available_gb}G free` : '—'],
        ['disk', info.disk ? `${info.disk.percent}%  ${info.disk.free_gb}G free` : '—'],
        ['boot', info.boot_time || '—'],
        ['procs', info.processes ?? '—'],
        ['bat', info.battery ? `${info.battery.percent}% ${info.battery.plugged ? 'AC' : 'DC'}` : '—'],
      ];
      return rows.map(([k, v]) => ({
        text: `${k.padEnd(6)} ${v}`,
        color: 'rgba(150, 230, 255, 0.9)',
      }));
    },
    tools: () => {
      if (!sys.tools.length) return [{ text: 'no tools registered', color: 'rgba(255,198,92,.8)' }];
      return sys.tools.map((t) => ({
        text: `${t.name.padEnd(20)} ${t.permission}`,
        color: t.permission === 'DANGEROUS' ? 'rgba(255,120,140,.9)'
          : t.permission === 'SYSTEM' ? 'rgba(255,198,92,.9)'
            : 'rgba(120,255,190,.9)',
      }));
    },
    chat: () => {
      const items = sys.transcript.slice(-9);
      if (!items.length) return [{ text: 'waiting for input…', color: 'rgba(140,180,200,.7)' }];
      return items.map((m) => ({
        text: `${m.role === 'user' ? 'you' : 'j'}: ${m.text}`,
        color: m.role === 'user' ? 'rgba(120, 235, 255, .95)' : 'rgba(140, 255, 200, .95)',
      }));
    },
    gestures: () => {
      const c = sys.cursor;
      return [
        { text: `state    ${sys.assistantState}`, color: 'rgba(170,230,255,.9)' },
        { text: `gesture  ${sys.gesture}`, color: 'rgba(190,160,255,.95)' },
        { text: `cursor   ${c.visible ? `${c.x.toFixed(2)} , ${c.y.toFixed(2)}` : 'lost'}`,
          color: 'rgba(170,230,255,.9)' },
        { text: `pinch    ${c.pinching ? 'ACTIVE' : '—'}`, color: c.pinching ? 'rgba(255,198,92,.95)' : 'rgba(140,180,200,.7)' },
        { text: `hand     ${sys.handSide || '—'}`, color: 'rgba(170,230,255,.9)' },
        { text: `events   ${sys.eventCount}`, color: 'rgba(140,180,200,.8)' },
        { text: `latency  ${sys.latencyMs != null ? `${sys.latencyMs}ms` : '—'}`,
          color: 'rgba(140,180,200,.8)' },
      ];
    },
  };
}
