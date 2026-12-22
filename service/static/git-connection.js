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
  if (document.querySelector('[data-git-busy]')) setInterval(() => {
    if (!document.activeElement?.matches('input, textarea') && !document.querySelector('dialog[open]')) location.reload();
  }, 3000);
})();
