import { puzzle as P, tasks } from './data.js';

const $ = id => document.getElementById(id);
const canvas = $('window'), g = canvas.getContext('2d'), W = 800, H = 640, SIZE = 13;
const ink = { red: [205, 45, 50], blue: [45, 85, 200], green: [35, 145, 80], purple: [135, 60, 165], dark: [50, 48, 56], gold: [225, 160, 20] };
const still = matchMedia('(prefers-reduced-motion: reduce)');
const lerp = (a, b, t) => a + (b - a) * t;
const through = (M, x, y) => { const w = M[2][0] * x + M[2][1] * y + M[2][2]; return [(M[0][0] * x + M[0][1] * y + M[0][2]) / w, (M[1][0] * x + M[1][1] * y + M[1][2]) / w]; };

// The second photo is the first one mirrored, turned, shrunk and slanted. `sim` holds the first three, so lining
// it up can look like turning the glass over; the slant that is left fades out on the way.
const [x1, y1, x2, y2, scale, turn] = P.sim;
function place(x, y, t) {
  if (t === 1) return through(P.H1, x, y);
  const b = through(P.H2, x, y);
  if (t === 0) return b;
  const a = through(P.H1, x, y), dx = (b[0] - x2) / scale, dy = (b[1] - y2) / scale, c = Math.cos(turn), s = Math.sin(turn);
  const u = lerp(-(dx * c + dy * s), a[0] - x1, t) * -Math.cos(Math.PI * t), v = lerp(-dx * s + dy * c, a[1] - y1, t);
  const r = turn * (1 - t), z = lerp(scale, 1, t);
  return [lerp(x2, x1, t) + z * (u * Math.cos(r) - v * Math.sin(r)), lerp(y2, y1, t) + z * (u * Math.sin(r) + v * Math.cos(r))];
}

const changed = Object.keys(P.b).map(Number), found = new Set();
let after = false, t = 0, misses = [], running = 0, lined = false, flick = 0, done = false;
const sticker = i => after && i in P.b ? P.b[i] : P.a[i];

function draw() {
  const dpr = Math.min(3, devicePixelRatio || 1), w = Math.round(canvas.clientWidth * dpr), h = Math.round(w * H / W);
  if (canvas.width !== w) { canvas.width = w; canvas.height = h; }
  g.setTransform(w / W, 0, 0, w / W, 0, 0);
  const view = after ? t : 1, glass = [[196, 214, 176], [216, 220, 223]], back = [0, 1, 2].map(i => lerp(glass[0][i], glass[1][i], view));
  const shade = g.createLinearGradient(0, 0, W, H);
  shade.addColorStop(0, `rgb(${back.map(v => v * 1.07)})`); shade.addColorStop(1, `rgb(${back.map(v => v * .91)})`);
  g.fillStyle = shade; g.fillRect(0, 0, W, H);
  for (let i = 0; i < P.a.length; i++) {
    const s = sticker(i);
    if (!s) continue;
    const [x, y, shape, th, colour] = s, c = Math.cos(th) * SIZE, n = Math.sin(th) * SIZE;
    g.beginPath();
    for (const [u, v] of P.shapes[shape]) g.lineTo(...place(x + u * c - v * n, y + u * n + v * c, view));
    g.closePath();
    g.fillStyle = `rgb(${ink[colour].map((v, k) => v * back[k] / 255)})`; g.fill();
  }
  const ring = (i, colour, wide) => { const [x, y] = place(P.a[i][0], P.a[i][1], view), r = lerp(wide * .8, wide, view); g.beginPath(); g.arc(x, y, r, 0, 7); g.lineWidth = 3.5; g.strokeStyle = colour; g.stroke(); };
  for (const i of found) ring(i, i === P.missed ? '#e8761c' : '#23272e', i === P.missed ? 27 : 24);
  for (const i of misses) { const [x, y] = place(P.a[i][0], P.a[i][1], view); g.beginPath(); g.moveTo(x - 9, y - 9); g.lineTo(x + 9, y + 9); g.moveTo(x + 9, y - 9); g.lineTo(x - 9, y + 9); g.lineWidth = 3; g.strokeStyle = '#fff'; g.stroke(); }
}

function buttons() {
  $('flip').textContent = flick ? 'Pause' : lined ? 'Flick between them' : after ? 'Back to the first' : 'See the second photo';
  $('flip').classList.toggle('go', !after && !lined);
  $('line').hidden = lined || !after; $('line').classList.toggle('go', after && !lined);
  $('show').hidden = done;
  $('count').textContent = `${found.size} of 7`;
}
const say = text => { $('say').textContent = text; };

function flicking(on) {
  clearInterval(flick);
  flick = on ? setInterval(() => { after = !after; draw(); }, 700) : 0;
  buttons();
}
$('flip').onclick = () => {
  if (running) return;
  if (lined) return flicking(!flick);
  after = !after; draw(); buttons();
  if (after) say('Same stickers, but mirrored, turned and slanted. Claude got the two photos like this and had to work out how they fit.');
};
$('line').onclick = () => {
  if (running) return;
  const start = performance.now(), long = still.matches ? 1 : 1900;
  const step = now => {
    const k = Math.min(1, Math.max(0, now - start) / long); t = k < .5 ? 4 * k ** 3 : 1 - (2 - 2 * k) ** 3 / 2; draw();
    if (k < 1) { running = requestAnimationFrame(step); return; }
    running = 0; lined = true; t = 1;
    say('Lined up. Claude did this part perfectly. Now flick between them and tap whatever changes.');
    if (still.matches) buttons(); else flicking(true);
  };
  running = requestAnimationFrame(step);
};

const story = 'The one it missed is the black sticker that turned purple. It had matched every sticker, then only looked at the 30 that fitted worst by shape. This one fitted fine, so it came 35th.';
function finish(text) { done = true; say(text); buttons(); draw(); }
function pick(i) {
  if (found.has(i)) return;
  if (!changed.includes(i)) { misses.push(i); draw(); setTimeout(() => { misses.shift(); draw(); }, 700); return; }
  found.add(i); draw(); buttons();
  if (found.size === 7) return finish('All seven, one better than Claude. ' + story);
  if (i === P.missed) say('That\'s the one! ' + story);
}
canvas.onclick = e => {
  if (running) return;
  const b = canvas.getBoundingClientRect(), x = (e.clientX - b.left) * W / b.width, y = (e.clientY - b.top) * H / b.height;
  let best = -1, near = Math.max(26, 20 * W / b.width);
  for (let i = 0; i < P.a.length; i++) for (const s of [P.a[i], P.b[i]]) if (s) {
    const q = place(s[0], s[1], after ? t : 1), d = Math.hypot(q[0] - x, q[1] - y);
    if (d < near) { near = d; best = i; }
  }
  if (best >= 0) pick(best);
};
$('show').onclick = () => { if (running) return; changed.forEach(i => found.add(i)); finish(story); };

// The 160 squares. One tab stop per grid, arrow keys inside it, and you can slide a finger along a row.
const what = (cell, [text, miss]) => {
  document.querySelectorAll('.grid .on').forEach(c => c.classList.remove('on'));
  cell.classList.add('on');
  $('what').textContent = `${text}. ${miss ? 'Missed.' : 'Solved.'}`;
};
for (const set of ['computer', 'head']) {
  const grid = $(set), cells = tasks[set].map((task, i) => {
    const c = document.createElement('button');
    c.type = 'button'; c.tabIndex = i ? -1 : 0; c.className = task[1] ? 'miss' : '';
    c.setAttribute('aria-label', `${task[0]}. ${task[1] ? 'Missed' : 'Solved'}`);
    c.onfocus = c.onclick = c.onmouseenter = () => what(c, task);
    grid.append(c);
    return c;
  });
  grid.onkeydown = e => {
    const i = cells.indexOf(document.activeElement), j = i + ({ ArrowRight: 1, ArrowLeft: -1, ArrowDown: 10, ArrowUp: -10 }[e.key] || 0);
    if (i !== j && cells[j]) { e.preventDefault(); cells[i].tabIndex = -1; cells[j].tabIndex = 0; cells[j].focus(); }
  };
  grid.ontouchstart = grid.ontouchmove = e => {
    const p = e.touches[0], c = document.elementFromPoint(p.clientX, p.clientY), i = cells.indexOf(c);
    if (i >= 0) what(c, tasks[set][i]);
  };
  if (set === 'computer') { const i = tasks[set].findIndex(q => q[1]); what(cells[i], tasks[set][i]); }
}

addEventListener('resize', draw);
buttons(); draw();
