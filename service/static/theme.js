if (window.parent !== window) document.documentElement.classList.add('framed');
const themeKey = 'workspace.theme';
function applyTheme(value) {
  const theme = ['dark', 'light'].includes(value) ? value : 'system';
  document.documentElement.dataset.theme = theme;
  const picker = document.querySelector('#theme');
  if (picker) picker.value = theme;
}
try { applyTheme(localStorage.getItem(themeKey)); } catch { applyTheme('system'); }
document.addEventListener('DOMContentLoaded', () => {
  const picker = document.querySelector('#theme');
  picker.value = document.documentElement.dataset.theme;
  picker.addEventListener('change', () => {
    applyTheme(picker.value);
    try { localStorage.setItem(themeKey, picker.value); } catch {}
  });
});
window.addEventListener('storage', event => {
  if (event.key === themeKey || event.key === null) applyTheme(event.newValue);
});

document.addEventListener('DOMContentLoaded', () => {
  const dialog = document.querySelector('#mobile-navigation');
  const nav = document.querySelector('.app-nav');
  const toggle = document.querySelector('#nav-toggle');
  const layout = nav.parentNode;
  const mobile = matchMedia('(max-width:720px)');
  toggle.onclick = () => {
    dialog.append(nav);
    dialog.showModal();
    toggle.setAttribute('aria-expanded','true');
  };
  dialog.querySelector('#nav-close').onclick = () => dialog.close();
  dialog.addEventListener('close', () => {
    layout.prepend(nav);
    toggle.setAttribute('aria-expanded','false');
    if (mobile.matches) toggle.focus();
  });
  mobile.addEventListener('change', () => {
    if (!mobile.matches && dialog.open) dialog.close();
  });
});

document.addEventListener('DOMContentLoaded', () => {
  const nav = document.querySelector('#desktop-nav');
  const layout = nav.parentElement;
  const divider = document.querySelector('#sidebar-divider');
  const toggle = document.querySelector('#sidebar-toggle');
  const key = 'workspace.sidebar';
  const minimum = 180;
  const maximum = () => Math.min(400, Math.floor(window.innerWidth * 0.4));
  let width;
  let collapsed = false;
  try {
    const saved = JSON.parse(localStorage.getItem(key));
    if (Number.isInteger(saved?.width) && saved.width >= minimum && saved.width <= 400) {
      width = saved.width;
      layout.style.setProperty('--sidebar-width', width + 'px');
    }
    collapsed = saved?.collapsed === true;
  } catch {}
  function save() {
    try { localStorage.setItem(key, JSON.stringify({width, collapsed})); } catch {}
  }
  function updateToggle() {
    layout.toggleAttribute('data-nav-collapsed', collapsed);
    toggle.setAttribute('aria-expanded', String(!collapsed));
    toggle.title = collapsed ? window.tpText("Expand navigation panel") : window.tpText("Collapse navigation panel");
    toggle.setAttribute('aria-label', toggle.title);
  }
  updateToggle();
  toggle.addEventListener('click', () => {
    collapsed = !collapsed;
    updateToggle();
    save();
  });
  function setWidth(value) {
    width = Math.max(minimum, Math.min(maximum(), Math.round(value)));
    layout.style.setProperty('--sidebar-width', width + 'px');
  }
  new ResizeObserver(() => {
    if (!divider.getClientRects().length) return;
    const actual = Math.round(nav.getBoundingClientRect().width);
    divider.setAttribute('aria-valuenow', actual);
    divider.setAttribute('aria-valuetext', actual + 'px');
    divider.setAttribute('aria-valuemax', maximum());
  }).observe(nav);
  let offset = 0;
  divider.addEventListener('pointerdown', event => {
    if (!event.isPrimary || event.button !== 0) return;
    offset = event.clientX - nav.getBoundingClientRect().width;
    divider.setPointerCapture(event.pointerId);
  });
  divider.addEventListener('pointermove', event => {
    if (divider.hasPointerCapture(event.pointerId)) setWidth(event.clientX - offset);
  });
  divider.addEventListener('lostpointercapture', save);
  divider.addEventListener('keydown', event => {
    const actual = nav.getBoundingClientRect().width;
    switch (event.key) {
      case 'ArrowLeft': setWidth(actual - 10); break;
      case 'ArrowRight': setWidth(actual + 10); break;
      case 'Home': setWidth(minimum); break;
      case 'End': setWidth(maximum()); break;
      default: return;
    }
    event.preventDefault();
    save();
  });
});

document.addEventListener('DOMContentLoaded', () => {
  const panel = document.querySelector('#account-panel');
  const menu = document.querySelector('#mobile-navigation');
  function openSettings() {
    if (menu.open) menu.close();
    panel.showModal();
  }
  document.querySelector('#account-open').onclick = openSettings;
  document.querySelector('#account-nav')?.addEventListener('click', openSettings);
});

// Remember only work routes in this tab. Never restore another account's destination.
document.addEventListener('DOMContentLoaded', () => {
  if (window !== window.top) return;
  const key = 'tracepilot.return.' + document.querySelector('#account-open .account-id').textContent;
  const isWork = path => path === '/' || /^\/(sessions|storage)\/[a-f0-9-]{36}$/.test(path);
  if (document.body.dataset.area === 'work') {
    function rememberWork() {
      const destination = isWork(location.pathname) ? location.pathname + location.search : '/';
      try { sessionStorage.setItem(key, destination); } catch {}
    }
    document.addEventListener('command-navigation', rememberWork);
    document.addEventListener('click', event => {
      if (event.target.closest('#account-panel a, #admin-console')) rememberWork();
    });
    return;
  }
  try {
    const saved = sessionStorage.getItem(key);
    if (!saved) return;
    const destination = new URL(saved, location.origin);
    if (destination.origin === location.origin && isWork(destination.pathname)) {
      document.querySelector('.return-work').href = destination.href;
    }
  } catch {}
});
