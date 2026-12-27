// The 3D board. It only draws what engine.js decides: give it a level and states, and it animates between them.
import * as T from '/vendor/three-0.188.js';

const UP = new T.Vector3(0, 1, 0), X = new T.Vector3(1, 0, 0), Z = new T.Vector3(0, 0, 1);
const AXIS = { U: [X, -1], D: [X, 1], L: [Z, 1], R: [Z, -1] };
const STEP = { U: [0, -1], D: [0, 1], L: [-1, 0], R: [1, 0] };
const LINKS = ['#0c9c8c', '#d62f7c', '#4a55e8', '#4f9a1d', '#0c86cc', '#a33fe0', '#c23b22', '#b59a10'];
const PURPLE = '#8443f5', GOAL = '#12c985';
const same = (p, q) => p[0] === q[0] && p[1] === q[1];
const smooth = t => t * t * (3 - 2 * t);
const calm = matchMedia('(prefers-reduced-motion: reduce)');

// ---- Textures, drawn once and shared ----

function noise(size, seed) {
  // Tileable value noise with several octaves, 0 to 1.
  let a = seed; const rand = () => { a = (a * 1664525 + 1013904223) >>> 0; return a / 4294967296; };
  return (fx, fy, octaves) => {
    const out = new Float32Array(size * size); let amp = 1, sum = 0;
    for (let o = 0; o < octaves; o++, amp *= 0.55) {
      const nx = fx << o, ny = fy << o, g = Float32Array.from({ length: nx * ny }, rand);
      for (let y = 0, i = 0; y < size; y++) {
        const v = y * ny / size, y0 = v | 0, ty = smooth(v - y0), r0 = y0 * nx, r1 = ((y0 + 1) % ny) * nx;
        for (let x = 0; x < size; x++, i++) {
          const u = x * nx / size, x0 = u | 0, x1 = (x0 + 1) % nx, tx = smooth(u - x0);
          out[i] += amp * ((g[r0 + x0] * (1 - tx) + g[r0 + x1] * tx) * (1 - ty) + (g[r1 + x0] * (1 - tx) + g[r1 + x1] * tx) * ty);
        }
      }
      sum += amp;
    }
    return out.map(v => v / sum);
  };
}
function texture(size, fn, srgb) {
  const c = document.createElement('canvas'); c.width = c.height = size;
  const g = c.getContext('2d'), d = g.createImageData(size, size);
  for (let i = 0; i < size * size; i++) { const v = Math.max(0, Math.min(255, fn(i) * 255)); d.data[i * 4] = d.data[i * 4 + 1] = d.data[i * 4 + 2] = v; d.data[i * 4 + 3] = 255; }
  g.putImageData(d, 0, 0);
  const t = new T.CanvasTexture(c); t.wrapS = t.wrapT = T.RepeatWrapping; t.anisotropy = 8;
  if (srgb) t.colorSpace = T.SRGBColorSpace;
  return t;
}
let maps;
function textures() {
  if (maps) return maps;
  const n = noise(256, 7), soft = n(4, 4, 5), grit = n(48, 48, 2), brush = n(3, 96, 2), wear = n(5, 5, 4);
  const pit = i => grit[i] < 0.27 ? (0.27 - grit[i]) * 3 : 0;
  maps = {
    stone: texture(256, i => 0.80 + (soft[i] - 0.5) * 0.42 + (grit[i] - 0.5) * 0.12 - pit(i) * 0.5, true),
    stoneRough: texture(256, i => 0.72 + (soft[i] - 0.5) * 0.5),
    stoneBump: texture(256, i => 0.6 + (soft[i] - 0.5) * 0.35 + (grit[i] - 0.5) * 0.25 - pit(i)),
    metal: texture(256, i => 0.86 + (wear[i] - 0.5) * 0.18 + (brush[i] - 0.5) * 0.12, true),
    metalRough: texture(256, i => 0.5 + (brush[i] - 0.5) * 0.5 + (wear[i] - 0.5) * 0.35),
    metalBump: texture(256, i => 0.5 + (brush[i] - 0.5) * 0.6),
  };
  const c = document.createElement('canvas'); c.width = c.height = 128;
  const g = c.getContext('2d'), r = g.createRadialGradient(64, 64, 20, 64, 64, 64);
  r.addColorStop(0, 'rgba(255,255,255,.75)'); r.addColorStop(0.5, 'rgba(255,255,255,.22)'); r.addColorStop(1, 'rgba(255,255,255,0)');
  g.fillStyle = r; g.fillRect(0, 0, 128, 128); maps.glow = new T.CanvasTexture(c);
  return maps;
}

// ---- Stage ----

export class Stage {
  constructor(canvas) {
    this.canvas = canvas;
    const r = this.renderer = new T.WebGLRenderer({ canvas, antialias: true, alpha: true, powerPreference: 'high-performance' });
    r.shadowMap.enabled = true; r.shadowMap.type = T.PCFShadowMap;
    r.toneMapping = T.ACESFilmicToneMapping;
    this.ratio = Math.min(devicePixelRatio || 1, 2);
    this.scene = new T.Scene(); this.camera = new T.PerspectiveCamera(26, 1, 0.5, 200);
    const pm = new T.PMREMGenerator(r); this.scene.environment = pm.fromScene(new T.RoomEnvironment(), 0.03).texture; pm.dispose();

    this.key = new T.DirectionalLight('#fff3e2', 2.6); this.key.castShadow = true;
    this.key.shadow.mapSize.set(2048, 2048); this.key.shadow.bias = -0.0004; this.key.shadow.normalBias = 0.025; this.key.shadow.radius = 7;
    this.fill = new T.HemisphereLight('#dfeaff', '#80766c', 0.5);
    this.ground = new T.Mesh(new T.PlaneGeometry(200, 200), new T.ShadowMaterial({ opacity: 0.2, depthWrite: false }));
    this.ground.rotation.x = -Math.PI / 2; this.ground.position.y = -1.1; this.ground.receiveShadow = true;
    this.scene.add(this.key, this.key.target, this.fill, this.ground);

    const m = textures(), metal = { map: m.metal, roughnessMap: m.metalRough, bumpMap: m.metalBump, bumpScale: 0.6 };
    this.tileGeo = [0, 1, 2, 3].map(k => {
      const g = new T.RoundedBoxGeometry(0.965, 0.24, 0.965, 3, 0.04), uv = g.attributes.uv;
      for (let i = 0; i < uv.count; i++) uv.setXY(i, uv.getX(i) * 0.5 + (k & 1) * 0.5, uv.getY(i) * 0.5 + (k >> 1) * 0.5);
      return g;
    });
    this.mat = {
      stone: new T.MeshStandardMaterial({ map: m.stone, roughnessMap: m.stoneRough, bumpMap: m.stoneBump, bumpScale: 1.4, metalness: 0 }),
      glass: new T.MeshPhysicalMaterial({ color: '#e87a00', roughness: 0.12, metalness: 0, transparent: true, opacity: 0.74, clearcoat: 1, clearcoatRoughness: 0.08 }),
      dark: new T.MeshStandardMaterial({ color: '#0a0d10', roughness: 0.6, side: T.BackSide }),
      block: new T.MeshPhysicalMaterial({ ...metal, color: '#b5321b', metalness: 0.4, roughness: 0.62, clearcoat: 0.7, clearcoatRoughness: 0.22 }),
      idle: new T.MeshPhysicalMaterial({ ...metal, color: '#8f6a62', metalness: 0.45, roughness: 0.75, clearcoat: 0.3 }),
    };
    this.metal = metal;
    this.block = new T.Mesh(new T.RoundedBoxGeometry(0.97, 1.98, 0.97, 5, 0.07), this.mat.block);
    const cube = new T.RoundedBoxGeometry(0.95, 0.98, 0.95, 5, 0.07);
    this.halves = [new T.Mesh(cube, this.mat.block), new T.Mesh(cube, this.mat.block)];
    for (const o of [this.block, ...this.halves]) { o.castShadow = o.receiveShadow = true; this.scene.add(o); }

    this.yaw = 0.22; this.pitch = 0.88; this.queue = []; this.tweens = new Set(); this.slow = 0; this.last = 0;
    this.tick = this.tick.bind(this);
    this.theme = () => this.paint(); addEventListener('themechange', this.theme);
    new ResizeObserver(() => this.resize()).observe(canvas);
    this.orbit(); this.paint();
  }

  paint() {
    const dark = document.documentElement.dataset.theme === 'dark';
    this.mat.stone.color.set(dark ? '#858d9b' : '#bdb7ac');
    this.key.intensity = dark ? 2.2 : 2.3; this.fill.intensity = dark ? 0.2 : 0.35;
    this.scene.environmentIntensity = dark ? 0.34 : 0.42;
    this.ground.material.opacity = dark ? 0.5 : 0.26;
    this.renderer.toneMappingExposure = dark ? 0.92 : 0.9;
    this.wake();
  }

  // ---- Building a level ----

  build(lv) {
    if (this.board) { this.scene.remove(this.board); for (const d of this.trash) d.dispose(); }
    this.lv = lv; this.trash = []; this.bridges = []; this.buttons = new Map(); this.weak = new Map();
    const board = this.board = new T.Group(), groups = {}, plain = [[], [], [], []];
    const own = x => (this.trash.push(x), x);
    const color = g => LINKS[(groups[g] ??= Object.keys(groups).length) % LINKS.length];
    for (const tile of lv.grid.values()) for (const [, g] of tile.effects) color(g);
    const add = (geo, mat, x, y, z, parent = board, cast = true) => { const o = new T.Mesh(geo, mat); o.position.set(x, y, z); o.castShadow = cast; o.receiveShadow = true; parent.add(o); return o; };
    const lit = (c, power = 0.3) => own(new T.MeshStandardMaterial({ color: c, emissive: c, emissiveIntensity: power, roughness: 0.35, metalness: 0.1 }));
    const glow = (c, x, z, size = 2) => {
      const o = add(own(new T.PlaneGeometry(size, size)), own(new T.MeshBasicMaterial({ map: textures().glow, color: c, transparent: true, opacity: 0.38, depthWrite: false, toneMapped: false })), x, 0.012, z, board, false);
      o.rotation.x = -Math.PI / 2; o.receiveShadow = false; o.renderOrder = 2; return o;
    };
    const bar = own(new T.RoundedBoxGeometry(0.62, 0.07, 0.17, 2, 0.025)), puck = own(new T.CylinderGeometry(0.27, 0.3, 0.07, 40)), ring = own(new T.TorusGeometry(0.33, 0.035, 12, 48));
    for (const [k, tile] of lv.grid) {
      const r = k >> 6, c = k & 63, v = (r * 7 + c * 13 + r * c) & 3;
      if (tile.type === 'e') { this.goal(own, add, lit, c, r); this.goalGlow = glow(GOAL, c, r, 2.3); continue; }
      if (tile.type === 'w') { this.weak.set(k, add(this.tileGeo[v], this.mat.glass, c, -0.12, r)); continue; }
      if (tile.group && (tile.group[0] === 'x' || groups[tile.group] !== undefined) && !tile.effects.length && !tile.targets.length) {
        const col = groups[tile.group] === undefined ? '#8a8f98' : color(tile.group), hinge = new T.Group();
        hinge.position.set(c, 0, r); board.add(hinge);
        const body = own(new T.MeshStandardMaterial({ ...this.metal, color: '#b9c0c9', metalness: 0.75, roughness: 0.55 }));
        add(this.tileGeo[v], body, 0, -0.12, 0, hinge);
        for (const z of [-0.36, 0.36]) add(own(new T.BoxGeometry(0.72, 0.012, 0.055)), lit(col), 0, 0.004, z, hinge, false);
        const h = 0.44, line = new T.LineLoop(own(new T.BufferGeometry().setAttribute('position', new T.BufferAttribute(new Float32Array([-h, 0, -h, h, 0, -h, h, 0, h, -h, 0, h]), 3))), own(new T.LineDashedMaterial({ color: col, dashSize: 0.11, gapSize: 0.08 })));
        line.computeLineDistances(); line.position.set(c, 0, r); board.add(line);
        this.bridges.push({ tile, hinge, line, open: null });
        continue;
      }
      plain[v].push([c, r]);
      if (tile.type === 'S' || tile.type === 'W') {
        const col = tile.effects.length ? color(tile.effects[0][1]) : '#8a8f98', b = new T.Group(), mat = lit(col, 0.22);
        b.position.set(c, 0.02, r); board.add(b); this.buttons.set(k, b);
        if (tile.type === 'W') add(puck, mat, 0, 0, 0, b);
        else for (const a of [Math.PI / 4, -Math.PI / 4]) add(bar, mat, 0, 0, 0, b).rotation.y = a;
      }
      if (tile.type === 't') { add(ring, lit(PURPLE, 0.7), c, 0.01, r, board, false).rotation.x = Math.PI / 2; glow(PURPLE, c, r, 1.3); for (const [y, x] of tile.targets) glow(PURPLE, x, y, 1.1); }
    }
    const o = new T.Object3D(), tint = new T.Color();
    plain.forEach((list, v) => {
      if (!list.length) return;
      const mesh = own(new T.InstancedMesh(this.tileGeo[v], this.mat.stone, list.length));
      list.forEach(([c, r], i) => { o.position.set(c, -0.12, r); o.updateMatrix(); mesh.setMatrixAt(i, o.matrix); mesh.setColorAt(i, tint.setScalar(0.93 + ((c * 31 + r * 17) % 7) * 0.02)); });
      mesh.castShadow = mesh.receiveShadow = true; board.add(mesh);
    });
    this.scene.add(board);
    const cells = [...lv.grid.keys()], rs = cells.map(k => k >> 6), cs = cells.map(k => k & 63);
    this.box = [Math.min(...cs) - 0.5, Math.max(...cs) + 0.5, Math.min(...rs) - 0.5, Math.max(...rs) + 0.5];
    const [x0, x1, z0, z1] = this.box, rad = Math.hypot(x1 - x0, z1 - z0) / 2 + 2, cam = this.key.shadow.camera;
    this.mid = new T.Vector3((x0 + x1) / 2, 0, (z0 + z1) / 2);
    this.key.target.position.copy(this.mid); this.key.position.copy(this.mid).add(new T.Vector3(-0.55, 1.25, 0.5).multiplyScalar(rad * 1.6));
    Object.assign(cam, { left: -rad, right: rad, top: rad, bottom: -rad, near: 0.5, far: rad * 5 }); cam.updateProjectionMatrix();
    this.frame();
  }
  goal(own, add, lit, c, r) {
    // A square shaft with a lit rim that the block drops into.
    const rim = lit(GOAL, 0.8), h = own(new T.BoxGeometry(0.965, 0.05, 0.05)), v = own(new T.BoxGeometry(0.05, 0.05, 0.965));
    for (const s of [-0.457, 0.457]) { add(h, rim, c, -0.02, r + s, this.board, false); add(v, rim, c + s, -0.02, r, this.board, false); }
    const wall = own(new T.MeshStandardMaterial({ color: '#2a3038', roughness: 0.6 }));
    for (const s of [-0.47, 0.47]) { add(own(new T.BoxGeometry(0.965, 0.6, 0.03)), wall, c, -0.33, r + s); add(own(new T.BoxGeometry(0.03, 0.6, 0.965)), wall, c + s, -0.33, r); }
    add(own(new T.BoxGeometry(0.93, 0.6, 0.93)), this.mat.dark, c, -0.33, r, this.board, false);
  }

  // ---- State ----

  pose(o, a, b, tall = 2) {
    const up = same(a, b); o.scale.setScalar(1); o.visible = true;
    o.position.set((a[1] + b[1]) / 2, up ? tall / 2 : 0.5, (a[0] + b[0]) / 2);
    if (up) o.quaternion.identity(); else o.quaternion.setFromAxisAngle(a[0] === b[0] ? Z : X, Math.PI / 2);
  }
  place(s) {
    const sp = s.split; this.block.visible = !sp; this.halves.forEach(h => { h.visible = !!sp; });
    if (sp) {
      this.pose(this.halves[0], sp.p, sp.p, 1); this.pose(this.halves[1], sp.q, sp.q, 1);
      this.halves.forEach((h, i) => { h.material = i === sp.active ? this.mat.block : this.mat.idle; });
    } else this.pose(this.block, s.a, s.b);
  }
  // Bridges swing up from below or drop away. Buttons sink under the block.
  settle(s, quick) {
    for (const b of this.bridges) {
      const g = b.tile.group, open = g in s.t ? s.t[g] : this.lv.open[g];
      if (b.open === open) continue;
      b.open = open; b.line.visible = !open; b.hinge.visible = true;
      const at = t => { b.hinge.rotation.x = (1 - t) * 1.9; b.hinge.position.y = (t - 1) * 0.8; b.hinge.scale.setScalar(0.4 + 0.6 * t); };
      b.tween && this.tweens.delete(b.tween);
      if (quick) { at(open ? 1 : 0); b.hinge.visible = open; } else b.tween = this.tween(260, t => at(open ? smooth(t) : 1 - smooth(t)), () => { b.hinge.visible = open; });
    }
    const on = new Set((s.split ? [s.split.p, s.split.q] : [s.a, s.b]).map(([r, c]) => r * 64 + c));
    for (const [k, b] of this.buttons) b.position.y = on.has(k) ? -0.025 : 0.02;
  }
  // Shows a state straight away. With `drop`, the block falls in from above.
  set(lv, s, drop) {
    this.flush();
    if (this.lv !== lv) this.build(lv);
    for (const [k, w] of this.weak) { w.visible = true; w.rotation.set(0, 0, 0); w.position.set(k & 63, -0.12, k >> 6); }
    this.place(s); this.settle(s, true);
    if (drop && !calm.matches && !s.split) {
      const y = this.block.position.y;
      this.tween(420, t => { const u = t < 0.7 ? 1 - (t / 0.7) ** 2 : 0.05 * Math.sin((t - 0.7) / 0.3 * Math.PI); this.block.position.y = y + u * 5; });
    }
    this.wake();
  }
  get busy() { return this.queue.length; }
  // Plays one move from `prev` to `next`. Resolves when the block has landed, fallen or won.
  play(prev, next, m, end, ms = 165) {
    if (calm.matches || document.hidden) { this.flush(); this.place(next); this.settle(next, true); if (end) this.block.visible = false; this.wake(); return Promise.resolve(); }
    return new Promise(done => { this.queue.push({ prev, next, m, end, ms, done, t: 0, phase: 0 }); this.wake(); });
  }
  flush() {
    const q = this.queue; this.queue = [];
    for (const t of this.tweens) { t.fn(1); t.done?.(); } this.tweens.clear();
    if (q.length) { this.place(q.at(-1).next); this.settle(q.at(-1).next, true); }
    for (const j of q) j.done();
  }
  tween(ms, fn, done) { const w = { ms, fn, done, t: 0 }; fn(0); this.tweens.add(w); this.wake(); return w; }

  begin(j) {
    const { prev, m } = j, sp = prev.split;
    this.place(prev);
    if (m === 'S') { j.body = null; return; }
    const a = sp ? (sp.active ? sp.q : sp.p) : prev.a, b = sp ? a : prev.b, [dx, dz] = STEP[m];
    j.body = sp ? this.halves[sp.active] : this.block;
    // Keep the turn it already has, so the grain on the metal doesn't jump between moves.
    if (j.body.userData.q && j.body.userData.at === `${a}|${b}`) j.body.quaternion.copy(j.body.userData.q);
    j.from = j.body.position.clone(); j.turn = j.body.quaternion.clone();
    j.pivot = new T.Vector3(dx ? (dx > 0 ? b[1] + 0.5 : a[1] - 0.5) : j.from.x, 0, dz ? (dz > 0 ? b[0] + 0.5 : a[0] - 0.5) : j.from.z);
    [j.axis, j.sign] = AXIS[m];
  }
  roll(j, t) {
    const q = this.q ||= new T.Quaternion(); q.setFromAxisAngle(j.axis, j.sign * t * Math.PI / 2);
    j.body.position.copy(j.from).sub(j.pivot).applyQuaternion(q).add(j.pivot); j.body.quaternion.copy(q).multiply(j.turn);
  }
  advance(dt) {
    let j = this.queue[0];
    if (!j) return;
    if (!j.started) { j.started = true; this.begin(j); }
    if (j.phase === 0) {
      const ms = (j.body ? j.ms : 90) / (1 + 0.5 * (this.queue.length - 1));
      j.t = Math.min(1, j.t + dt / ms);
      // Ease only at the ends of a run of moves, so held keys roll at a steady speed.
      const t = j.t, more = this.queue.length > 1, e = j.linked ? (more ? t : t * (2 - t)) : more ? t * t * (2 - t) : smooth(t);
      if (j.body) this.roll(j, e);
      if (j.t < 1) return;
      if (j.end) { j.phase = 1; j.t = 0; this.crash(j); return; }
      const q = j.body?.quaternion.clone(), was = j.body, s = j.next;
      this.place(s); this.settle(s);
      const now = s.split ? s.split.active ? s.split.q : s.split.p : s.a, end = s.split ? now : s.b, body = s.split ? this.halves[s.split.active] : this.block;
      if (was === body && q && was.position.distanceTo(this.at(j)) < 0.01) { body.quaternion.copy(q); body.userData = { q, at: `${now}|${end}` }; }
      else { if (j.body) body.userData = {}; if (was === body && j.body) this.arrive(s); }
      if (!!s.split !== !!j.prev.split) this.arrive(s);
      this.queue.shift(); if (this.queue[0]) this.queue[0].linked = true;
      j.done();
    } else {
      j.t = Math.min(1, j.t + dt / j.len); j.anim(j.t);
      if (j.t < 1) return;
      this.queue.shift(); j.done();
    }
  }
  at(j) { const q = new T.Quaternion().setFromAxisAngle(j.axis, j.sign * Math.PI / 2); return j.from.clone().sub(j.pivot).applyQuaternion(q).add(j.pivot); }
  arrive(s) { const list = s.split ? this.halves : [this.block]; this.tween(240, t => list.forEach(o => o.scale.setScalar(0.55 + 0.45 * smooth(t)))); }
  crash(j) {
    const o = j.body, p = o.position.clone(), q = o.quaternion.clone(), spin = new T.Quaternion(), [dx, dz] = STEP[j.m];
    if (j.end === 'win') {
      j.len = 560;
      j.anim = t => { const u = Math.max(0, (t - 0.12) / 0.88), e = u * u; o.position.y = p.y - e * 1.7; o.scale.set(0.93 - 0.35 * e, 1 - 0.75 * e, 0.93 - 0.35 * e); this.goalGlow.material.opacity = 0.38 + 0.55 * Math.sin(t * Math.PI); this.goalGlow.scale.setScalar(1 + 0.9 * Math.sin(t * Math.PI)); if (t === 1) o.visible = false; };
      return;
    }
    j.len = 720;
    const w = j.end === 'broke' && this.weak.get(j.next.split ? -1 : j.next.a[0] * 64 + j.next.a[1]), y = w ? w.position.y : 0;
    j.anim = t => {
      const fall = t * t * 7;
      o.position.set(p.x + (w ? 0 : dx * t * 0.9), p.y - fall, p.z + (w ? 0 : dz * t * 0.9));
      if (!w) o.quaternion.copy(spin.setFromAxisAngle(j.axis, j.sign * t * 2.4)).multiply(q);
      o.scale.setScalar(t < 0.6 ? 1 : 1 - (t - 0.6) / 0.4);
      if (w) { w.position.y = y - fall * 1.05 - t * 0.3; w.rotation.set(t * 1.4, 0, t * 0.9); w.visible = t < 0.85; }
      if (t === 1) o.visible = false;
    };
  }

  // ---- Camera and frame loop ----

  frame() {
    if (!this.box || !this.canvas.clientWidth) return;
    const { camera: cam, yaw, pitch } = this, [x0, x1, z0, z1] = this.box;
    const back = new T.Vector3(Math.sin(yaw) * Math.cos(pitch), Math.sin(pitch), Math.cos(yaw) * Math.cos(pitch));
    const right = new T.Vector3().crossVectors(UP, back).normalize(), up = new T.Vector3().crossVectors(back, right);
    const tv = Math.tan(cam.fov * Math.PI / 360) * 0.94, th = tv * cam.aspect, c = this.mid.clone(), p = new T.Vector3();
    const pts = []; for (const x of [x0, x1]) for (const z of [z0, z1]) for (const y of [-0.3, 1.5]) pts.push([x, y, z]);
    let dist = 0;
    for (let i = 0; i < 6; i++) {
      dist = 0; let l = 9e9, r = -9e9, d = 9e9, u = -9e9;
      for (const q of pts) { p.set(...q).sub(c); const x = p.dot(right), y = p.dot(up), z = p.dot(back); dist = Math.max(dist, z + Math.abs(x) / th, z + Math.abs(y) / tv); }
      for (const q of pts) { p.set(...q).sub(c); const k = dist / (dist - p.dot(back)), x = p.dot(right) * k, y = p.dot(up) * k; l = Math.min(l, x); r = Math.max(r, x); d = Math.min(d, y); u = Math.max(u, y); }
      c.addScaledVector(right, (l + r) / 2).addScaledVector(up, (d + u) / 2);
    }
    cam.position.copy(c).addScaledVector(back, dist); cam.lookAt(c); this.wake();
  }
  resize() {
    const w = this.canvas.clientWidth, h = this.canvas.clientHeight;
    if (!w || !h) return;
    this.renderer.setPixelRatio(this.ratio); this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h; this.camera.updateProjectionMatrix(); this.frame();
    this.renderer.render(this.scene, this.camera);
  }
  orbit() {
    // Drag with a mouse to look around. Touch is left for swiping the block.
    const c = this.canvas; let from = null;
    c.addEventListener('pointerdown', e => { if (e.pointerType === 'mouse' && e.button === 0) { from = [e.clientX, e.clientY, this.yaw, this.pitch]; c.setPointerCapture(e.pointerId); } });
    c.addEventListener('pointermove', e => { if (from) { this.yaw = Math.max(-0.7, Math.min(0.7, from[2] - (e.clientX - from[0]) * 0.005)); this.pitch = Math.max(0.45, Math.min(1.45, from[3] + (e.clientY - from[1]) * 0.005)); this.frame(); } });
    for (const n of ['pointerup', 'pointercancel']) c.addEventListener(n, () => { from = null; });
    c.addEventListener('dblclick', () => { this.yaw = 0.22; this.pitch = 0.88; this.frame(); });
  }
  wake() { if (!this.raf) { this.last = 0; this.raf = requestAnimationFrame(this.tick); } }
  tick(now) {
    this.raf = 0;
    const gap = this.last ? now - this.last : 16.7, dt = Math.min(gap, 50), busy = this.queue.length || this.tweens.size;
    this.last = now;
    for (const w of this.tweens) { w.t = Math.min(1, w.t + dt / w.ms); w.fn(w.t); if (w.t === 1) { this.tweens.delete(w); w.done?.(); } }
    this.advance(dt);
    this.renderer.render(this.scene, this.camera);
    // On a slow machine, trade sharpness for a steady frame rate.
    this.slow = busy && gap > 24 ? this.slow + 1 : Math.max(0, this.slow - 0.25);
    if (this.slow > 14 && this.ratio > 0.75) { this.slow = 0; this.ratio = Math.max(0.75, this.ratio * 0.75); if (this.ratio <= 1 && this.key.shadow.map) { this.key.shadow.mapSize.set(1024, 1024); this.key.shadow.map.dispose(); this.key.shadow.map = null; } this.resize(); }
    if (this.queue.length || this.tweens.size) this.raf = requestAnimationFrame(this.tick); else this.last = 0;
  }
}
