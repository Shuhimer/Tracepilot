(() => {
  const field = document.querySelector('#chat-query');
  const nav = document.querySelector('.nav-chats');
  if (!field && !nav) return;
  const shortcut = /Mac|iPhone|iPad/.test(navigator.platform) ? '⌘ K' : 'Ctrl + K';
  if (nav) {
    nav.title = nav.textContent.trim() + ' · ' + shortcut;
    nav.setAttribute('aria-keyshortcuts', 'Control+k Meta+k');
  }
  const key = document.querySelector('#chat-search-shortcut');
  if (key) key.textContent = shortcut;
  const focus = () => {
    field.focus();
    field.select();
  };
  if (field && location.hash === '#chat-query') focus();
  document.addEventListener('keydown', event => {
    if (event.defaultPrevented || event.isComposing || event.altKey || event.shiftKey ||
        !(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== 'k' ||
        document.querySelector('dialog[open]')) return;
    event.preventDefault();
    if (field) return focus();
    // Preserve any draft in this tab or another pane.
    const url = nav.href + '#chat-query';
    if (window.parent !== window || document.body.classList.contains('split-host') ||
        document.querySelector('#compose textarea')?.value) {
      window.open(url, '_blank', 'noopener');
    } else {
      location.assign(url);
    }
  });
})();
