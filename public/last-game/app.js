import { parseLevel, solve, freshLevel, initial, step, isOpen, stateKey, replay, scoreRun, duel, cleanMoves, TRIES } from './engine.js';

const $ = id => document.getElementById(id);
const el = (tag, props = {}, ...kids) => { const n = Object.assign(document.createElement(tag), props); n.append(...kids); return n; };
const REPO = 'https://github.com/fluxlabsinc/humanitys-last-game';
const PROVIDERS = {
  openai: ['OpenAI', 'https://api.openai.com/v1'],
  anthropic: ['Anthropic', 'https://api.anthropic.com/v1'],
  openrouter: ['OpenRouter', 'https://openrouter.ai/api/v1'],
  local: ['Local or other (OpenAI format)', 'http://localhost:8080/v1'],
};
const KINDS = { human: 'Me, with the keyboard', api: 'My model, by API key', paste: 'Any chat, by copy and paste', none: 'Nobody' };
const WHY = { fell: 'fell off', broke: 'stood on a weak tile and broke it', dead: 'reached a position with no way to win', short: 'ran out of moves before the goal', win: 'won' };

const classic = await (await fetch('/last-game/levels.json')).json();
const ROUND = ['easy-r1a', 'easy-r1x7', 'medium-r1a', 'medium-r1b', 'hard-r1x12'];
const cache = Object.create(null);
function getLevel(id) {
  if (cache[id]) return cache[id];
  const m = /^(easy|medium|hard)-([a-z0-9]{1,12})$/.exec(id);
  if (m) return cache[id] = freshLevel(m[1], m[2]);
  if (!Object.hasOwn(classic, id)) return null;
  const lv = parseLevel(id, classic[id]);
  lv.sol = solve(lv);
  return cache[id] = lv;
}
const matchIds = v => v === 'round1' ? ROUND : [v];
const nice = v => v === 'round1' ? 'Round 1' : v.startsWith('level') ? `Level ${v.slice(5)}` : v === 'easy-start' ? 'Starter level' : `${v[0].toUpperCase()}${v.slice(1).replace('-', ' level ')}`;
const count = n => `${n} move${n === 1 ? '' : 's'}`;
const pct = x => `${Math.round(x * 1000) / 10}%`;

// ---- Links. A link holds only the level and the moves; scores are always worked out again here. ----

const b64 = s => btoa(String.fromCharCode(...new TextEncoder().encode(s))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
const unb64 = s => new TextDecoder().decode(Uint8Array.from(atob(s.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0)));
const makeLink = run => `${location.origin}/last-game/#c=${b64(JSON.stringify(run))}`;
function readRun(raw) {
  const r = typeof raw === 'string' ? JSON.parse(unb64(raw)) : raw;
  const ids = matchIds(String(r.l));
  if (!ids.every(getLevel) || !Array.isArray(r.t)) throw new Error('bad run');
  const tries = ids.map((_, i) => (Array.isArray(r.t[i]) ? r.t[i] : []).slice(0, TRIES).map(m => cleanMoves(m).slice(0, 2000)));
  return { l: String(r.l), n: String(r.n || 'Someone').slice(0, 40), k: String(r.k || '').slice(0, 60), t: tries, result: scoreRun(ids.map(getLevel), tries) };
}

// ---- Flat drawing, for browsers without WebGL ----

const COLOR = { p: '#dcdcd6', s: '#dcdcd6', e: '#111', w: '#f3c27b', S: '#9bbce0', W: '#9bbce0', t: '#cdb4e6' };
function draw(canvas, lv, s) {
  const w = canvas.clientWidth || 270, q = Math.min(w / lv.cols, 30), d = devicePixelRatio || 1;
  canvas.width = w * d; canvas.height = q * lv.rows * d; canvas.style.height = `${q * lv.rows}px`;
  const g = canvas.getContext('2d'); g.scale(d, d); g.textAlign = 'center'; g.textBaseline = 'middle'; g.font = `${q * 0.45}px sans-serif`;
  for (const [k, tile] of lv.grid) {
    const r = k >> 6, c = k & 63, open = isOpen(lv, s, tile), type = tile.type === 'x' ? 'p' : tile.type;
    if (open) { g.fillStyle = COLOR[type]; g.fillRect(c * q + 0.5, r * q + 0.5, q - 1, q - 1); }
    else { g.strokeStyle = '#bbb'; g.setLineDash([2, 2]); g.strokeRect(c * q + 2, r * q + 2, q - 4, q - 4); g.setLineDash([]); }
    if ('SWt'.includes(tile.type)) { g.fillStyle = '#111'; g.fillText(tile.type === 'W' ? 'o' : tile.type === 'S' ? 'x' : '*', c * q + q / 2, r * q + q / 2); }
  }
  const cube = ([r, c], col, pad) => { g.fillStyle = col; g.fillRect(c * q + pad, r * q + pad, q - 2 * pad, q - 2 * pad); };
  if (s.split) { cube(s.split.p, s.split.active ? '#dfa09a' : '#c0392b', q * 0.2); cube(s.split.q, s.split.active ? '#c0392b' : '#dfa09a', q * 0.2); }
  else {
    const [r1, c1] = s.a, [r2, c2] = s.b, up = r1 === r2 && c1 === c2, p = q * (up ? 0.08 : 0.18);
    g.fillStyle = up ? '#8e2318' : '#c0392b';
    g.fillRect(c1 * q + p, r1 * q + p, (c2 - c1 + 1) * q - 2 * p, (r2 - r1 + 1) * q - 2 * p);
  }
}

// ---- 3D view. One per player; falls back to the flat drawing. ----

const lib = import('./stage.js').then(m => m.Stage, () => null);
class View {
  constructor(canvas) { this.canvas = canvas; }
  async ready() { const Stage = await lib; if (!this.stage && !this.failed) try { this.stage = Stage && new Stage(this.canvas); } catch { this.failed = true; } if (this.now) this.set(...this.now); }
  set(lv, s, drop) { this.now = [lv, s]; if (this.stage) this.stage.set(lv, s, drop); else if (this.failed) draw(this.canvas, lv, s); }
  async play(lv, prev, next, m, end, ms) { this.now = [lv, next]; if (this.stage) return this.stage.play(prev, next, m, end, ms); if (this.failed) draw(this.canvas, lv, next); }
  get busy() { return this.stage ? this.stage.busy : 0; }
}

// ---- Prompt ----

function prompt(lv, past) {
  const grid = lv.tokens.map((row, r) => `row ${String(r).padStart(2)}: ${row.map(t => t.padEnd(2)).join(' ')}`).join('\n');
  const head = `        ${Array.from({ length: lv.cols }, (_, c) => String(c).padEnd(2)).join(' ')}`;
  const log = past.map((p, i) => `Try ${i + 1}: ${p.used || '(no moves)'}\n  The block ${WHY[p.end]} after move ${p.used.length}.`).join('\n');
  return `You are playing a block-rolling puzzle. A 1x1x2 block starts standing up on "s". Roll it so that it ends standing up exactly on "e".

Moves: U (row - 1), D (row + 1), L (col - 1), R (col + 1).
Rolling: a standing block at (r,c) rolled R lies on (r,c+1) and (r,c+2). A block lying across (r,c),(r,c+1) rolled R stands on (r,c+2); rolled L it stands on (r,c-1); rolled U or D it keeps lying, one row over. Up and down work the same way with rows.

Tiles:
x empty, p floor, s start, e goal
w weak floor: breaks if the block stands up on it, fine if it lies on it
S1, S2... heavy switch: works only when the block stands up on it
W1, W2... light switch: works whenever any part of the block lands on it
x1, x2... bridge that starts closed (empty). A tile like p1 is a bridge that starts open
t1... teleport: works only when the block stands up on it. l1... is where it lands
If a teleport has two landing tiles the block splits into two halves. Then U D L R move the active half by one tile, and S swaps the active half. The halves join again when they are next to each other.

Falling off, breaking a weak tile, or reaching a position you can no longer win from ends the try.

Grid (row 0 is the top):
${head}
${grid}
${lv.wires ? `\nSwitches:\n${lv.wires}\n` : ''}
${log ? `Your earlier tries, each from the start:\n${log}\n\n` : ''}This is try ${past.length + 1} of ${TRIES}. Use as few moves as you can. Work out the full plan, then end your answer with one line in exactly this form:
MOVES: RRDL`;
}
export function readMoves(text) {
  const all = [...String(text).matchAll(/MOVES\W*?\s*([UDLRS][UDLRS ,]*)/gi)];
  return all.length ? cleanMoves(all.at(-1)[1]) : '';
}

async function ask(cfg, text, signal) {
  const anth = cfg.provider === 'anthropic', url = cfg.url.replace(/\/+$/, '') + (anth ? '/messages' : '/chat/completions');
  const headers = { 'content-type': 'application/json' };
  if (anth) Object.assign(headers, { 'x-api-key': cfg.key, 'anthropic-version': '2023-06-01', 'anthropic-dangerous-direct-browser-access': 'true' });
  else if (cfg.key) headers.authorization = `Bearer ${cfg.key}`;
  const body = { model: cfg.model, messages: [{ role: 'user', content: text }] };
  if (anth) body.max_tokens = 16000;
  let res;
  try { res = await fetch(url, { method: 'POST', headers, body: JSON.stringify(body), signal }); }
  catch (e) {
    if (e.name === 'AbortError') throw e;
    throw new Error(`Couldn't reach ${new URL(url).host}. It may be down, or it may not allow calls from web pages.`);
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(`${res.status}: ${data.error?.message || res.statusText || 'request refused'}`);
  const out = anth ? (data.content || []).map(b => b.text || '').join('\n') : data.choices?.[0]?.message?.content;
  return typeof out === 'string' ? out : (out || []).map(b => b.text || '').join('\n');
}

// ---- Seats ----

const seats = [0, 1].map(i => {
  const s = { i, kind: i ? 'none' : 'human', tries: [], done: false };
  s.root = el('div', { className: 'seat' });
  s.title = el('b', { textContent: `Player ${i + 1}` });
  s.pick = el('select');
  for (const [k, v] of Object.entries(KINDS)) if (i || k !== 'none') s.pick.append(el('option', { value: k, textContent: v }));
  s.pick.value = s.kind;
  s.name = el('input', { maxLength: 40, placeholder: 'Name', autocomplete: 'off' });
  s.prov = el('select', {}, ...Object.entries(PROVIDERS).map(([k, v]) => el('option', { value: k, textContent: v[0] })));
  s.url = el('input', { value: PROVIDERS.openai[1], spellcheck: false });
  s.model = el('input', { placeholder: 'Model ID', spellcheck: false, autocomplete: 'off' });
  s.key = el('input', { type: 'password', placeholder: 'API key', autocomplete: 'off' });
  s.api = el('div', {}, el('label', {}, 'Provider', s.prov), el('label', {}, 'Address', s.url), el('label', {}, 'Model', s.model), el('label', {}, 'API key', s.key));
  s.nameRow = el('label', {}, 'Name on the board', s.name);
  s.setup = el('div', {}, el('label', {}, `Player ${i + 1}`, s.pick), s.nameRow, s.api);
  s.canvas = el('canvas'); s.canvas.setAttribute('role', 'img');
  s.status = el('span'); s.status.setAttribute('aria-live', 'polite');
  s.veil = el('div', { className: 'veil', hidden: true });
  s.box = el('div', { className: 'view' }, s.canvas, s.veil); s.view = new View(s.canvas);
  s.control = el('div'); s.log = el('ol', { className: 'log' });
  s.root.append(el('div', { className: 'head' }, s.title, s.status), s.box, s.control, s.log);
  s.prov.onchange = () => { s.url.value = PROVIDERS[s.prov.value][1]; };
  s.pick.onchange = () => { s.kind = s.pick.value; layout(); };
  $('seats').append(s.root); $('setup').append(s.setup);
  return s;
});
let match = 'easy-start', levels = [], rival = null, running = null;

function layout() {
  for (const s of seats) {
    const ghost = s.i === 1 && rival;
    s.setup.hidden = !!ghost; s.setup.inert = !!running;
    s.title.textContent = ghost ? `${rival.n}${rival.k ? ` (${rival.k})` : ''}` : running && s.kind !== 'none' ? who(s) : `Player ${s.i + 1}`;
    s.api.hidden = s.kind !== 'api'; s.nameRow.hidden = s.kind === 'none';
    s.root.hidden = !ghost && s.kind === 'none';
    s.root.classList.toggle('playing', !!running && s.kind === 'human' && !ghost);
    if (!s.root.hidden && levels[0]) { if (!running) s.view.set(levels[0], initial(levels[0])); s.canvas.setAttribute('aria-label', `Board for ${nice(match)}`); }
  }
  $('seats').classList.toggle('solo', seats[1].root.hidden);
  const mine = seats[0].kind === 'human' && !running;
  seats[0].veil.hidden = !mine; seats[0].veil.textContent = matchMedia('(pointer: coarse)').matches ? 'Swipe to play' : 'Press an arrow key to play';
  $('start').hidden = !!running; $('stop').hidden = !running;
  $('level').disabled = $('fresh').disabled = !!running || !!rival;
}
const who = s => s.name.value.trim() || (s.kind === 'api' ? s.model.value.trim() : '') || (s.kind === 'human' ? 'Me' : `Player ${s.i + 1}`);

function setMatch(v) {
  match = v; levels = matchIds(v).map(getLevel);
  if (![...$('level').options].some(o => o.value === v)) $('level').prepend(el('option', { value: v, textContent: nice(v) }));
  $('level').value = v;
  const n = levels.map(l => l.sol.best.length);
  $('levelinfo').textContent = levels.length > 1 ? `Five levels, the same for everyone. Shortest solutions: ${n.join(', ')} moves.`
    : `Shortest solution: ${n[0]} moves. ${levels[0].sol.states.toLocaleString()} positions, ${levels[0].sol.dead.size.toLocaleString()} of them traps.`;
  const has = c => levels.some(l => [...l.grid.values()].some(x => x.type === c)), key = [];
  if (has('S')) key.push('Cross: press it standing up'); if (has('W')) key.push('Round button: any touch presses it');
  if (has('w')) key.push('Amber glass: breaks if you stand on it'); if (levels.some(l => l.wires.match(/toggles|opens|closes/))) key.push('Dashed outline: closed bridge');
  if (has('t')) key.push('Purple ring: teleports you when standing');
  $('legend').replaceChildren(...key.map(x => el('span', { textContent: x })));
  layout();
}

const sleep = (ms, signal) => new Promise((ok, no) => { const t = setTimeout(ok, ms); signal?.addEventListener('abort', () => { clearTimeout(t); no(new DOMException('Stopped', 'AbortError')); }, { once: true }); });
async function animate(s, lv, r, signal) {
  const n = r.used.length, ms = Math.max(60, Math.min(190, 7000 / (n || 1)));
  s.view.set(lv, r.frames[0]);
  for (let i = 0; i < n; i++) {
    if (signal.aborted) throw new DOMException('Stopped', 'AbortError');
    await s.view.play(lv, r.frames[i], r.frames[i + 1], r.used[i], i === n - 1 && ['win', 'fell', 'broke'].includes(r.end) ? r.end : null, ms);
  }
  if (!matchMedia('(prefers-reduced-motion: reduce)').matches) await sleep(300, signal);
}
const wait = (signal, bind) => new Promise((ok, no) => { signal.addEventListener('abort', () => no(new DOMException('Stopped', 'AbortError')), { once: true }); bind(ok); });

// A person plays live: keys, swipes or buttons move the block, and a try ends when it falls, wins or gets trapped.
let firstKey = '';
const ARROWS = { ArrowUp: 'U', ArrowDown: 'D', ArrowLeft: 'L', ArrowRight: 'R', ' ': 'S' }, WASD = { w: 'U', s: 'D', a: 'L', d: 'R', q: 'S' };
const typing = e => /INPUT|TEXTAREA|SELECT|BUTTON/.test(e.target.tagName) && !(e.target.tagName === 'BUTTON' && e.key.startsWith('Arrow'));
function humanTry(s, lv, signal, tag) {
  return wait(signal, ok => {
    let st = initial(lv), used = '', over = false, touch = null;
    const split = lv.wires.includes('teleports'), off = new AbortController(), on = { signal: off.signal };
    signal.addEventListener('abort', () => off.abort(), { once: true });
    const say = () => { s.status.textContent = `${tag} \u00b7 ${count(used.length)} \u00b7 best possible ${lv.sol.best.length}`; };
    const stop = async last => {
      over = true; off.abort(); s.control.replaceChildren();
      await last; if (!signal.aborted) ok(used);
    };
    const move = m => {
      if (over || (m === 'S' && !st.split)) return;
      const r = step(lv, st, m), done = s.view.play(lv, st, r.s, m, r.end);
      st = r.s; used += m; say();
      if (r.end || used.length >= 2000) stop(done);
      else if (lv.sol.dead.has(stateKey(st))) { s.veil.textContent = 'No way to win from here'; s.veil.hidden = false; stop(done.then(() => sleep(1100))); }
    };
    const map = s.i ? WASD : seats[1].kind === 'human' && !rival ? ARROWS : { ...ARROWS, ...WASD };
    addEventListener('keydown', e => {
      if (e.ctrlKey || e.metaKey || e.altKey || typing(e)) return;
      const m = map[e.key.length === 1 ? e.key.toLowerCase() : e.key];
      if (!m) return;
      e.preventDefault(); if (!(e.repeat && s.view.busy > 1)) move(m);
    }, on);
    s.canvas.addEventListener('pointerdown', e => { if (e.pointerType !== 'mouse') touch = [e.clientX, e.clientY]; }, on);
    s.canvas.addEventListener('pointermove', e => {
      if (!touch || e.pointerType === 'mouse') return;
      const x = e.clientX - touch[0], y = e.clientY - touch[1];
      if (Math.max(Math.abs(x), Math.abs(y)) < 34) return;
      touch = [e.clientX, e.clientY]; if (s.view.busy < 2) move(Math.abs(x) > Math.abs(y) ? (x > 0 ? 'R' : 'L') : y > 0 ? 'D' : 'U');
    }, on);
    for (const n of ['pointerup', 'pointercancel']) s.canvas.addEventListener(n, () => { touch = null; }, on);
    const pad = el('div', { className: 'pad' });
    for (const [m, t, l] of [['L', '\u2190', 'Left'], ['U', '\u2191', 'Up'], ['D', '\u2193', 'Down'], ['R', '\u2192', 'Right'], ...(split ? [['S', 'Swap halves', 'Swap halves']] : [])]) {
      const b = el('button', { type: 'button', textContent: t, onclick: () => move(m) }); b.setAttribute('aria-label', l); pad.append(b);
    }
    pad.append(el('button', { type: 'button', textContent: 'Restart', title: 'Uses up a try', onclick: () => { if (used && !over) stop(); } }));
    s.control.replaceChildren(pad); s.veil.hidden = true; s.view.set(lv, st, true); say();
    if (!s.i) s.box.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    if (document.activeElement?.tagName !== 'BODY') document.activeElement.blur();
    if (firstKey && !s.i) { const m = firstKey; firstKey = ''; move(m); }
  });
}
function pasteTry(s, text, signal) {
  return wait(signal, ok => {
    const box = el('textarea', { placeholder: "Paste the chat's answer here" }); box.setAttribute('aria-label', 'Answer');
    const copy = el('button', { type: 'button', textContent: 'Copy the prompt' });
    copy.onclick = async () => { try { await navigator.clipboard.writeText(text); copy.textContent = 'Copied'; } catch { box.value = text; box.select(); s.status.textContent = 'Copy this text, then replace it with the answer.'; } };
    const go = el('button', { type: 'button', textContent: 'Play it' });
    go.onclick = () => { const m = readMoves(box.value); if (!m || box.value === text) { s.status.textContent = 'No "MOVES:" line in that answer.'; return; } s.control.replaceChildren(); ok(m); };
    s.control.replaceChildren(copy, box, go); s.status.textContent = 'Send the prompt to any chat, then paste back the answer.';
  });
}

async function play(s, signal) {
  const cfg = { provider: s.prov.value, url: s.url.value.trim(), model: s.model.value.trim(), key: s.key.value.trim() };
  s.tries = levels.map(() => []);
  for (let li = 0; li < levels.length; li++) {
    const lv = levels[li], past = [];
    for (let t = 0; t < TRIES; t++) {
      let moves;
      const tag = levels.length > 1 ? `Level ${li + 1} of ${levels.length}, try ${t + 1}` : `Try ${t + 1}`;
      if (s.kind !== 'human') s.view.set(lv, initial(lv), true);
      if (s.kind === 'human') moves = await humanTry(s, lv, signal, tag);
      else if (s.kind === 'paste') moves = await pasteTry(s, prompt(lv, past), signal);
      else { s.status.textContent = `${tag}. Thinking...`; moves = readMoves(await ask(cfg, prompt(lv, past), signal)); }
      const r = replay(lv, moves.slice(0, 2000));
      s.tries[li].push(r.used); past.push(r);
      if (s.kind !== 'human') await animate(s, lv, r, signal);
      s.log.append(el('li', { textContent: `${tag}: ${r.used ? `${WHY[r.end]} after ${count(r.used.length)}` : 'gave no moves'}.` }));
      if (s.kind === 'human' && r.end !== 'win') await sleep(350, signal);
      if (r.end === 'win') break;
    }
  }
  s.status.textContent = '';
}
async function ghost(s, signal) {
  s.status.textContent = 'Their run is hidden until you finish.';
  await sleep(0, signal);
}

$('start').onclick = async () => {
  const active = seats.filter(s => !(s.i === 1 && rival) && s.kind !== 'none');
  $('result').hidden = true;
  for (const s of active) if (s.kind === 'api') {
    let ok = !!s.model.value.trim(); try { new URL(s.url.value.trim()); } catch { ok = false; }
    if (!ok) { s.status.textContent = 'Add a model ID and an address first.'; s.model.focus(); return; }
  }
  running = new AbortController(); const { signal } = running;
  for (const s of seats) { s.log.replaceChildren(); s.status.textContent = ''; s.failed = false; }
  layout();
  if (rival) ghost(seats[1], signal).catch(() => {});
  const out = await Promise.all(active.map(s => play(s, signal).then(() => true, e => {
    s.failed = true; s.control.replaceChildren(); s.status.textContent = e.name === 'AbortError' ? 'Stopped.' : e.message; return false;
  })));
  if (rival && out.every(Boolean)) {
    const s = seats[1]; s.status.textContent = '';
    try { for (let i = 0; i < levels.length; i++) for (const t of rival.t[i]) { const r = replay(levels[i], t); await animate(s, levels[i], r, signal); s.log.append(el('li', { textContent: `${levels.length > 1 ? `Level ${i + 1}: ` : ''}${WHY[r.end]} after ${count(r.used.length)}.` })); } } catch {}
  }
  running = null;
  finish(active.filter(s => !s.failed));
  layout(); seats[0].veil.hidden = true;
};
$('stop').onclick = () => running?.abort();

function finish(done) {
  if (!done.length) return;
  const box = $('result'); box.replaceChildren(); box.hidden = false;
  const runs = done.map(s => ({ run: { l: match, n: who(s), k: s.kind === 'api' ? s.model.value.trim() : s.kind === 'human' ? 'human' : 'pasted from a chat', t: s.tries }, result: scoreRun(levels, s.tries) }));
  const all = [...runs, ...(rival ? [{ run: rival, result: rival.result }] : [])];
  if (all.length === 2) {
    const d = duel(all[0].result, all[1].result);
    box.append(el('p', {}, el('b', { textContent: d ? `${all[d > 0 ? 0 : 1].run.n} wins.` : 'A draw.' })));
  }
  for (const { run, result } of all) box.append(el('p', { textContent: `${run.n}: ${pct(result.score)}, ${result.won} of ${levels.length} solved in ${result.tries} ${result.tries === 1 ? 'try' : 'tries'}.` }));
  for (const { run } of runs) {
    const link = makeLink(run), b = el('button', { type: 'button', textContent: `Copy ${runs.length > 1 ? `${run.n}'s` : 'a'} challenge link` });
    b.onclick = async () => { try { await navigator.clipboard.writeText(link); b.textContent = 'Copied. Send it to someone'; } catch { b.replaceWith(el('input', { value: link, readOnly: true })); } };
    const sub = el('a', { textContent: 'Submit to the board', target: '_blank', rel: 'noopener',
      href: `${REPO}/issues/new?title=${encodeURIComponent(`Board: ${run.n} on ${nice(match)}`)}&body=${encodeURIComponent(link)}` });
    box.append(el('p', {}, b, ' ', ...(match === 'round1' && link.length < 6000 ? [sub] : [])));
  }
  if (runs.length === 1 && !rival && done[0].kind === 'human') box.append(el('p', {}, el('button', { type: 'button', className: 'main', textContent: runs[0].result.won ? 'Next level' : 'Try again', onclick: () => { if (runs[0].result.won) { const i = /^level(\d+)$/.exec(match); if (i && i[1] < 33) setMatch(`level${+i[1] + 1}`); else $('fresh').click(); } $('start').click(); } })));
  if (match !== 'round1') box.append(el('p', { className: 'dim', textContent: 'Only Round 1 runs go on the board, so everyone is scored on the same levels.' }));
  box.scrollIntoView({ block: 'nearest' });
}

// ---- Start-up ----

const sel = $('level');
sel.append(el('option', { value: 'round1', textContent: 'Round 1 (five new levels, counts for the board)' }));
const group = el('optgroup', { label: 'Original 33 levels (answers are public)' });
for (let i = 1; i <= 33; i++) group.append(el('option', { value: `level${i}`, textContent: `Level ${i}` }));
sel.append(group);
sel.onchange = () => setMatch(sel.value);
let turn = 0;
$('fresh').onclick = () => {
  const seed = [...crypto.getRandomValues(new Uint8Array(6))].map(b => (b % 36).toString(36)).join('');
  setMatch(`${['easy', 'medium', 'hard'][turn++ % 3]}-${seed}`);
};
addEventListener('resize', () => { if (!running && seats.some(s => s.view.failed)) layout(); });
// An arrow key or a tap on the board starts the game, so nobody has to find the button.
const canBegin = () => !running && seats[0].kind === 'human' && !seats[0].veil.hidden;
addEventListener('keydown', e => { if (canBegin() && ARROWS[e.key] && e.key !== ' ' && !typing(e)) { e.preventDefault(); e.stopImmediatePropagation(); firstKey = ARROWS[e.key]; $('start').click(); } });
seats[0].canvas.addEventListener('pointerup', e => { if (e.pointerType !== 'mouse' && canBegin()) $('start').click(); });

function load() {
  rival = null; $('challenge').hidden = true;
  const m = /^#c=([\w-]{1,20000})$/.exec(location.hash);
  if (m) {
    try {
      rival = readRun(m[1]);
      $('challenge').replaceChildren(el('p', { textContent: `${rival.n}${rival.k ? ` (${rival.k})` : ''} challenges you on ${nice(rival.l)}: ${pct(rival.result.score)}, ${rival.result.won} of ${rival.t.length} solved in ${rival.result.tries} ${rival.result.tries === 1 ? 'try' : 'tries'}. Beat it.` }),
        el('p', {}, el('a', { href: '/last-game/', textContent: 'Start fresh instead', onclick: e => { e.preventDefault(); history.replaceState(null, '', '/last-game/'); load(); } })));
      $('challenge').hidden = false;
    } catch { $('challenge').replaceChildren(el('p', { textContent: "That challenge link is broken, so I've started a new level." })); $('challenge').hidden = false; }
  }
  setMatch(rival ? rival.l : 'easy-start');
}
addEventListener('hashchange', () => { if (!running) load(); });
load();
for (const s of seats) s.view.ready();

try {
  const rows = (await (await fetch('/last-game/board.json')).json()).map(r => { try { return readRun(r); } catch { return null; } }).filter(r => r && r.l === 'round1');
  rows.sort((a, b) => -duel(a.result, b.result));
  if (!rows.length) $('board').append(el('p', { textContent: 'Nobody yet. Play Round 1 to be first.' }));
  else {
    const t = el('table', {}, el('tr', {}, ...['Name', 'Model', 'Score', 'Solved', 'Tries', ''].map(x => el('th', { textContent: x }))));
    for (const r of rows) t.append(el('tr', {}, ...[r.n, r.k, pct(r.result.score), `${r.result.won} of 5`, r.result.tries].map(x => el('td', { textContent: x })),
      el('td', {}, el('a', { href: `#c=${b64(JSON.stringify({ l: r.l, n: r.n, k: r.k, t: r.t }))}`, textContent: 'race it' }))));
    $('board').append(t);
  }
} catch { $('board').append(el('p', { textContent: "The board didn't load." })); }
