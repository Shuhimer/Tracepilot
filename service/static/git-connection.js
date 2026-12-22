(() => {
  const copy = document.querySelector('#copy-public-key');
  if (copy) copy.onclick = async () => {
    const key = document.querySelector('#public-key'), status = document.querySelector('.copy-state');
    try {
      await navigator.clipboard.writeText(key.value);
      status.textContent = window.tpText('Copied');
    } catch {
      // Some intranet deployments have no Clipboard API.
      key.focus();
      key.select();
      status.textContent = window.tpText('Select and copy the key manually.');
    }
  };
  // The Git process answers within seconds. Do not interrupt someone who is typing.
  const busy = document.querySelector('[data-git-busy]');
  let edited = false;
  document.addEventListener('input', () => { edited = true; });
  if (busy) setInterval(() => {
    if (!edited && !busy.closest('.system-panel')?.hidden && !document.activeElement?.matches('input, textarea') && !document.querySelector('dialog[open]')) location.reload();
  }, 3000);
})();
