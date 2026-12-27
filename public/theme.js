// Dark mode and link colour, shared by every page. Loaded in <head> so the page never flashes the wrong theme.
(() => {
  const root = document.documentElement, dark = matchMedia('(prefers-color-scheme: dark)');
  const get = k => { try { return localStorage.getItem(k); } catch { return null; } };
  const set = (k, v) => { try { v === null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch {} };
  let theme = get('theme'), hue = get('hue') === null ? null : Number(get('hue'));
  if (!Number.isFinite(hue)) hue = null;
  const isDark = () => theme ? theme === 'dark' : dark.matches;

  function apply() {
    root.dataset.theme = isDark() ? 'dark' : 'light';
    // Same hue in both themes; only the lightness moves, so links stay readable on either background.
    if (hue === null) root.style.removeProperty('--link');
    else root.style.setProperty('--link', isDark() ? `oklch(0.79 0.13 ${hue})` : `oklch(0.49 0.17 ${hue})`);
    dispatchEvent(new Event('themechange'));
  }
  apply();
  dark.addEventListener('change', apply);

  addEventListener('DOMContentLoaded', () => {
    const btn = document.createElement('button');
    btn.id = 'theme'; btn.type = 'button';
    const label = () => { btn.setAttribute('aria-label', isDark() ? 'Light mode' : 'Dark mode'); btn.title = btn.getAttribute('aria-label'); };
    btn.innerHTML = '<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path class="moon" d="M20 14.5A8.5 8.5 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5z"/><g class="sun"><circle cx="12" cy="12" r="4"/><path d="M12 2.5v2.5M12 19v2.5M2.5 12H5M19 12h2.5M5.3 5.3l1.800 1.800M16.900 16.900l1.800 1.800M18.700 5.3l-1.800 1.800M7.100 16.900l-1.800 1.800"/></g></svg>';
    btn.onclick = () => { theme = isDark() ? 'light' : 'dark'; set('theme', theme); apply(); label(); };
    label(); dark.addEventListener('change', label);

    const wheel = document.createElement('div'), dot = document.createElement('i');
    wheel.id = 'wheel'; wheel.tabIndex = 0; wheel.title = 'Link colour. Double-click to reset';
    for (const [k, v] of Object.entries({ role: 'slider', 'aria-label': 'Link colour', 'aria-valuemin': 0, 'aria-valuemax': 359 })) wheel.setAttribute(k, v);
    wheel.append(dot);
    const show = () => { const h = hue ?? 255; dot.style.transform = `rotate(${h}deg) translateY(calc(var(--size) * -0.36))`; wheel.setAttribute('aria-valuenow', Math.round(h)); };
    const pick = h => { hue = h === null ? null : (Math.round(h) + 360) % 360; set('hue', hue); apply(); show(); };
    const at = e => { const r = wheel.getBoundingClientRect(); return Math.atan2(e.clientX - r.left - r.width / 2, r.top + r.height / 2 - e.clientY) * 180 / Math.PI; };
    let drag = false;
    wheel.onpointerdown = e => {
      if (!wheel.classList.contains('open')) { wheel.classList.add('open'); return; }
      drag = true; wheel.setPointerCapture(e.pointerId); pick(at(e));
    };
    wheel.onpointermove = e => { if (drag) pick(at(e)); };
    wheel.onpointerup = wheel.onpointercancel = () => { drag = false; };
    wheel.ondblclick = () => pick(null);
    wheel.onkeydown = e => {
      const d = { ArrowRight: 5, ArrowUp: 5, ArrowLeft: -5, ArrowDown: -5 }[e.key];
      if (d) { e.preventDefault(); e.stopPropagation(); wheel.classList.add('open'); pick((hue ?? 255) + d); }
      if (e.key === 'Escape') wheel.classList.remove('open');
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); wheel.classList.toggle('open'); }
    };
    addEventListener('pointerdown', e => { if (!wheel.contains(e.target)) wheel.classList.remove('open'); });
    show();
    document.body.append(btn, wheel);
  });
})();
