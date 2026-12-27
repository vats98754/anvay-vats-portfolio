// Dark mode, shared by every page. Loaded in <head> so the page never flashes the wrong theme.
(() => {
  const root = document.documentElement, dark = matchMedia('(prefers-color-scheme: dark)');
  const get = k => { try { return localStorage.getItem(k); } catch { return null; } };
  const set = (k, v) => { try { v === null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch {} };
  let theme = get('theme');
  const isDark = () => theme ? theme === 'dark' : dark.matches;

  function apply() {
    root.dataset.theme = isDark() ? 'dark' : 'light';
    dispatchEvent(new Event('themechange'));
  }
  apply();
  dark.addEventListener('change', apply);

  addEventListener('DOMContentLoaded', () => {
    const btn = document.createElement('button');
    btn.id = 'theme'; btn.type = 'button';
    const label = () => { btn.setAttribute('aria-label', isDark() ? 'Light mode' : 'Dark mode'); };
    btn.innerHTML = '<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path class="moon" d="M20 14.5A8.5 8.5 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5z"/><g class="sun"><circle cx="12" cy="12" r="4"/><path d="M12 2.5v2.5M12 19v2.5M2.5 12H5M19 12h2.5M5.3 5.3l1.800 1.800M16.900 16.900l1.800 1.800M18.700 5.3l-1.800 1.800M7.100 16.900l-1.800 1.800"/></g></svg>';
    btn.onclick = () => { theme = isDark() ? 'light' : 'dark'; set('theme', theme); apply(); label(); };
    label(); dark.addEventListener('change', label);

    document.body.append(btn);
  });
})();
