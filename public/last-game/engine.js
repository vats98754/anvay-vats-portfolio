// Block-rolling puzzle engine. A port of engine/*.py in fluxlabsinc/humanitys-last-game.
// Positions are [row, col], row 0 at the top. No dependencies; runs in the browser and in Node.

const key = (r, c) => r * 64 + c;
const DELTA = { U: [-1, 0], D: [1, 0], L: [0, -1], R: [0, 1] };
export const MOVES = ['U', 'D', 'L', 'R', 'S'];
export const TRIES = 5;

export function parseLevel(id, text) {
  const [gridText, wires = ''] = text.split(/-{3,}/, 2);
  const grid = new Map(), groups = {}, open = {}, first = {};
  const lines = gridText.split('\n').map(l => l.trim()).filter(Boolean);
  let start, end, cols = 0;
  const tokens = lines.map(l => l.split(/\s+/));
  tokens.forEach((row, r) => {
    cols = Math.max(cols, row.length);
    row.forEach((tok, c) => {
      const type = { l: 'p' }[tok[0]] || tok[0], group = tok.length > 1 ? tok : null;
      if (type === 'x' && !group) return;
      const tile = { type, group, effects: [], targets: [] };
      grid.set(key(r, c), tile);
      if (group) {
        (groups[group] ||= []).push([r, c]);
        open[group] = tok[0] !== 'x';
        first[group] ||= tile;
      }
      if (type === 's') start = [r, c];
      if (type === 'e') end = [r, c];
    });
  });
  for (const line of wires.split('\n')) {
    const [src, verb, ...rest] = line.trim().split(/\s+/);
    const tile = first[src];
    if (!tile || !rest.length) continue;
    for (const t of rest.map(x => x.replace(/,+$/, '')).filter(Boolean)) {
      if (verb === 'teleports') tile.targets.push(...(groups[t] || []));
      else if (['toggles', 'opens', 'closes'].includes(verb)) tile.effects.push([verb, t]);
    }
  }
  return { id, text, grid, open, start, end, rows: tokens.length, cols, tokens, wires: wires.trim() };
}

export const initial = lv => ({ a: lv.start, b: lv.start, t: {}, split: null });

export const isOpen = (lv, s, tile) => !tile.group || (tile.group in s.t ? s.t[tile.group] : lv.open[tile.group]);
function tileAt(lv, s, [r, c]) {
  if (r < 0 || c < 0 || c > 63) return null;
  const tile = lv.grid.get(key(r, c));
  return tile && isOpen(lv, s, tile) ? tile : null;
}

function roll(a, b, m) {
  const [r1, c1] = a, [r2, c2] = b;
  if (r1 === r2 && c1 === c2) return {
    U: [[r1 - 2, c1], [r1 - 1, c1]], D: [[r1 + 1, c1], [r1 + 2, c1]],
    L: [[r1, c1 - 2], [r1, c1 - 1]], R: [[r1, c1 + 1], [r1, c1 + 2]] }[m];
  if (c1 === c2) return {
    U: [[r1 - 1, c1], [r1 - 1, c1]], D: [[r2 + 1, c1], [r2 + 1, c1]],
    L: [[r1, c1 - 1], [r2, c2 - 1]], R: [[r1, c1 + 1], [r2, c2 + 1]] }[m];
  return {
    U: [[r1 - 1, c1], [r1 - 1, c2]], D: [[r1 + 1, c1], [r1 + 1, c2]],
    L: [[r1, c1 - 1], [r1, c1 - 1]], R: [[r1, c2 + 1], [r1, c2 + 1]] }[m];
}

const same = (p, q) => p[0] === q[0] && p[1] === q[1];
function fire(lv, s, tile) {
  for (const [verb, g] of tile.effects) {
    const now = g in s.t ? s.t[g] : (g in lv.open ? lv.open[g] : true);
    s.t[g] = verb === 'toggles' ? !now : verb === 'opens';
  }
}
function merge(p, q) {
  const dr = Math.abs(p[0] - q[0]), dc = Math.abs(p[1] - q[1]);
  if (dr + dc > 1) return null;
  return p[0] < q[0] || p[1] < q[1] ? [p, q] : [q, p];
}

// Returns { s, end } where end is null, 'win', 'fell' or 'broke'.
export function step(lv, prev, m) {
  const s = { a: prev.a, b: prev.b, t: { ...prev.t }, split: prev.split && { ...prev.split } };
  if (s.split) {
    const sp = s.split;
    if (m === 'S') { sp.active = 1 - sp.active; return { s, end: null }; }
    const me = sp.active ? 'q' : 'p', other = sp.active ? sp.p : sp.q;
    const to = [sp[me][0] + DELTA[m][0], sp[me][1] + DELTA[m][1]];
    const tile = tileAt(lv, s, to), joined = merge(to, other);
    if (joined) {
      if (!same(to, other)) {
        if (!tile) { sp[me] = to; return { s, end: 'fell' }; }
        if (tile.type === 'w') { sp[me] = to; return { s, end: 'broke' }; }
      }
      s.split = null; [s.a, s.b] = joined;
      return { s, end: same(s.a, s.b) && same(s.a, lv.end) ? 'win' : null };
    }
    sp[me] = to;
    if (!tile) return { s, end: 'fell' };
    if (tile.type === 'W') fire(lv, s, tile);
    else if (tile.type === 't' && tile.targets.length === 1) sp[me] = tile.targets[0];
    return { s, end: null };
  }
  if (m === 'S') return { s, end: null };
  [s.a, s.b] = roll(s.a, s.b, m);
  const upright = same(s.a, s.b), cells = upright ? [s.a] : [s.a, s.b];
  for (const p of cells) {
    const tile = tileAt(lv, s, p);
    if (!tile) return { s, end: 'fell' };
    if (tile.type === 'w' && upright) return { s, end: 'broke' };
  }
  if (upright && same(s.a, lv.end)) return { s, end: 'win' };
  for (const p of cells) {
    const tile = lv.grid.get(key(...p));
    if (tile.type === 'W' || (tile.type === 'S' && upright)) fire(lv, s, tile);
    else if (tile.type === 't' && upright && tile.targets.length === 1) s.a = s.b = tile.targets[0];
    else if (tile.type === 't' && upright && tile.targets.length === 2) {
      s.split = { p: tile.targets[0], q: tile.targets[1], active: 0 };
      s.a = s.b = tile.targets[0];
    }
  }
  return { s, end: null };
}

export function stateKey(s) {
  const t = Object.keys(s.t).sort().map(k => k + (s.t[k] ? 1 : 0)).join();
  return (s.split ? `${s.split.p}|${s.split.q}|${s.split.active}` : `${s.a}|${s.b}`) + '/' + t;
}

// Explores every reachable state. Gives the shortest solution and the states no win can follow.
export function solve(lv, cap = 200000) {
  const s0 = initial(lv), k0 = stateKey(s0);
  const seen = new Map([[k0, { s: s0, from: null, m: '' }]]), back = new Map(), alive = [];
  const queue = [k0];
  let best = null;
  for (let i = 0; i < queue.length; i++) {
    if (seen.size > cap) return null;
    const k = queue[i], { s } = seen.get(k);
    for (const m of MOVES) {
      if (m === 'S' && !s.split) continue;
      const { s: n, end } = step(lv, s, m);
      if (end === 'win') {
        alive.push(k);
        if (best === null) { best = m; for (let j = k; j !== k0; j = seen.get(j).from) best = seen.get(j).m + best; }
      }
      if (end) continue;
      const nk = stateKey(n);
      if (!back.has(nk)) back.set(nk, []);
      back.get(nk).push(k);
      if (!seen.has(nk)) { seen.set(nk, { s: n, from: k, m }); queue.push(nk); }
    }
  }
  const live = new Set(alive);
  for (let i = 0; i < alive.length; i++)
    for (const p of back.get(alive[i]) || []) if (!live.has(p)) { live.add(p); alive.push(p); }
  const dead = new Set([...seen.keys()].filter(k => !live.has(k)));
  return { best, dead, states: seen.size };
}

// ---- Fresh levels from a seed ----

function rng(seed) {
  let a = 2166136261;
  for (const ch of String(seed)) a = Math.imul(a ^ ch.charCodeAt(0), 16777619);
  return () => {
    a = (a + 0x6D2B79F5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
export const RANGE = { easy: [7, 12], medium: [14, 22], hard: [24, 45] };
const SIZE = { easy: [6, 9, 16, 2], medium: [8, 12, 34, 5], hard: [10, 15, 70, 9] };

// Rolls a block at random and lays tiles under it, so every level can be solved.
function carve(rand, size) {
  const [H, W, steps, extra] = size, pick = n => Math.floor(rand() * n);
  let a = [pick(H), pick(W)], b = a;
  const start = a, seen = new Map([[key(...a), 0]]), stood = new Map([[key(...a), 0]]);
  let last = '';
  for (let i = 1; i <= steps; i++) {
    const opts = ['U', 'D', 'L', 'R'].filter(m => m !== { U: 'D', D: 'U', L: 'R', R: 'L' }[last]
      && roll(a, b, m).every(([r, c]) => r >= 0 && c >= 0 && r < H && c < W));
    if (!opts.length) { last = ''; continue; }
    last = opts[pick(opts.length)];
    [a, b] = roll(a, b, last);
    for (const p of [a, b]) if (!seen.has(key(...p))) seen.set(key(...p), i);
    if (same(a, b) && !stood.has(key(...a))) stood.set(key(...a), i);
  }
  const far = [...stood.keys()].filter(k => k !== key(...start));
  if (far.length < 3) return null;
  const goal = far[far.length - 1];
  const g = Array.from({ length: H }, () => Array(W).fill('x'));
  const put = (k, v) => { g[k >> 6][k & 63] = v; };
  for (const k of seen.keys()) put(k, 'p');
  for (let i = 0; i < extra; i++) {
    const r = pick(H), c = pick(W);
    if (g[r][c] === 'x') { g[r][c] = rand() < 0.3 ? 'w' : 'p'; }
  }
  for (const k of seen.keys()) if (!stood.has(k) && rand() < 0.35) put(k, 'w');
  const wires = [];
  // A switch opens a bridge made of tiles the walk only reached later.
  const sw = far.filter(k => k !== goal)[pick(Math.max(1, far.length - 2))];
  const later = [...seen].filter(([k, i]) => i > stood.get(sw) && k !== goal && !stood.has(k)).map(([k]) => k);
  if (later.length) {
    const cut = later.slice(0, 1 + pick(2));
    cut.forEach(k => put(k, 'x1')); put(sw, 'S1'); wires.push('S1 opens x1');
    // A trap: touch it and the bridge shuts for good unless the switch is pressed again.
    const spots = [];
    g.forEach((row, r) => row.forEach((t, c) => { if (t === 'p' && key(r, c) !== key(...start) && key(r, c) !== goal) spots.push(key(r, c)); }));
    if (spots.length && rand() < 0.8) { put(spots[pick(spots.length)], 'W2'); wires.push('W2 closes x1'); }
  }
  put(key(...start), 's'); put(goal, 'e');
  return g.map(r => r.join(' ')).join('\n') + '\n--------\n' + wires.join('\n');
}

const made = new Map();
export function freshLevel(size, seed) {
  const id = `${size}-${seed}`;
  if (made.has(id)) return made.get(id);
  const rand = rng(id), [lo, hi] = RANGE[size];
  let best = null, gap = Infinity;
  for (let i = 0; i < 600 && gap > 0; i++) {
    const text = carve(rand, SIZE[size]);
    if (!text) continue;
    const lv = parseLevel(id, text), sol = solve(lv, 20000);
    if (!sol || !sol.best) continue;
    const n = sol.best.length;
    // Past easy, there also has to be a wrong turn that looks fine and can't be undone.
    const d = (n < lo ? lo - n : n > hi ? n - hi : 0) + (size !== 'easy' && !sol.dead.size ? 5 : 0);
    if (d < gap) { gap = d; best = Object.assign(lv, { sol }); }
  }
  made.set(id, best);
  return best;
}

// ---- Runs ----

export const cleanMoves = t => String(t).toUpperCase().replace(/[^UDLRS]/g, '');

// Replays one try. Stops at a win, a fall, a broken tile, or a position nobody can win from.
export function replay(lv, moves) {
  let s = initial(lv), used = '';
  const frames = [s];
  for (const m of moves) {
    const r = step(lv, s, m);
    s = r.s; used += m; frames.push(s);
    if (r.end) return { end: r.end, used, frames };
    if (lv.sol.dead.has(stateKey(s))) return { end: 'dead', used, frames };
  }
  return { end: 'short', used, frames };
}

export function scoreLevel(lv, tries) {
  const list = (tries || []).slice(0, TRIES);
  for (let i = 0; i < list.length; i++) {
    const r = replay(lv, cleanMoves(list[i]).slice(0, 2000));
    if (r.end === 'win') {
      const best = lv.sol.best.length;
      return { won: true, moves: r.used.length, best, tries: i + 1, score: Math.min(1, best / r.used.length) ** 2 };
    }
  }
  return { won: false, moves: null, best: lv.sol.best.length, tries: list.length, score: 0 };
}

export function scoreRun(levels, tries) {
  const rows = levels.map((lv, i) => scoreLevel(lv, tries[i]));
  return { rows, won: rows.filter(r => r.won).length, tries: rows.reduce((n, r) => n + r.tries, 0),
    score: rows.reduce((n, r) => n + r.score, 0) / rows.length };
}
// Higher score wins, then fewer tries. 1 if a wins, -1 if b wins, 0 for a draw.
export const duel = (a, b) => Math.abs(a.score - b.score) > 1e-9 ? Math.sign(a.score - b.score) : Math.sign(b.tries - a.tries);
