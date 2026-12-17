// Update running work without disturbing the new-storage form.
let refreshing = false;
async function refreshActivity() {
  if (refreshing || document.hidden) return;
  refreshing = true;
  try {
    const response = await fetch(location.href);
    if (!response.ok) return;
    const page = new DOMParser().parseFromString(await response.text(), 'text/html');
    for (const id of ['pending-questions', 'session-list', 'job-list']) {
      const previous = document.getElementById(id);
      const next = page.getElementById(id);
      if (!previous || !next) continue;
      window.tpFormatTimes(next);
      if (previous.isEqualNode(next)) continue;
      const focused = previous.contains(document.activeElement) && document.activeElement.href;
      previous.replaceWith(next);
      if (focused) Array.from(next.querySelectorAll('a')).find(link => link.href === focused)?.focus();
    }
  } catch {
    // The next visible refresh can recover from a temporary disconnection.
  } finally {
    refreshing = false;
  }
}
document.addEventListener('visibilitychange', refreshActivity);
setInterval(() => {
  if (document.querySelector('[data-status="queued"], [data-status="running"]')) refreshActivity();
}, 5000);
