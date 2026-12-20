(() => {
  const link = document.querySelector('[data-count-url]');
  if (!link || window.self !== window.top) return;
  let busy = false;
  async function refresh() {
    if (document.hidden || busy) return;
    busy = true;
    try {
      const response = await fetch(link.dataset.countUrl);
      if (!response.ok) return;
      const {unread} = await response.json();
      for (const badge of document.querySelectorAll('[data-count-url]')) {
        badge.hidden = !unread;
        badge.textContent = unread > 99 ? '99+' : String(unread);
      }
    } catch { /* Preserve the last count while offline. */ }
    finally { busy = false; }
  }
  document.addEventListener('visibilitychange', refresh);
  setInterval(refresh, 60000);
  refresh();
})();
