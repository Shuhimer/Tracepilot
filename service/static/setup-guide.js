(() => {
  for (const button of document.querySelectorAll('.guide-toggle')) {
    const guide = document.getElementById(button.getAttribute('aria-controls'));
    const host = button.closest('dialog');
    const close = guide.querySelector('.guide-close');
    const copy = guide.querySelector('#copy-example');
    const status = guide.querySelector('.copy-state');
    const wide = matchMedia('(min-width:1240px)');
    // Reserve the panel width (390px), the gap (16px) and outer margins.
    const requiredSpace = 390 + 16 + 2 * 16;

    function show() {
      const side = wide.matches && (!host || host.offsetWidth + requiredSpace <= innerWidth);
      host?.classList.toggle('guide-beside', side);
      if (side && host) guide.style.left = (host.getBoundingClientRect().right + 16) + 'px';
      else guide.style.removeProperty('left');
      if (guide.open && guide.matches(':modal') === !side) return;
      const scroll = guide.open ? guide.scrollTop : 0;
      if (guide.open) guide.close();
      guide.classList.toggle('guide-side', side);
      if (side) guide.show();
      else guide.showModal();
      guide.scrollTop = scroll;
      button.setAttribute('aria-expanded', 'true');
      close.focus({preventScroll:true});
    }
    function dismiss(restore = true) {
      guide.close();
      host?.classList.remove('guide-beside');
      button.setAttribute('aria-expanded', 'false');
      if (status) status.textContent = '';
      if (restore) button.focus();
    }
    button.onclick = () => guide.open ? dismiss() : show();
    close.onclick = () => dismiss();
    guide.oncancel = event => {event.preventDefault(); dismiss();};
    host?.addEventListener('close', () => {if (guide.open) dismiss(false);});
    // A non-modal guide also closes first when focus is in the editor.
    document.addEventListener('keydown', event => {
      if (event.key !== 'Escape' || !guide.open || event.isComposing) return;
      if (guide.matches(':modal')) return; // Native cancel handles just the top dialog.
      if (event.target.closest('dialog:modal') !== host) return;
      event.preventDefault();
      event.stopPropagation();
      dismiss();
    }, true);
    window.addEventListener('resize', () => {if (guide.open) show();});

    if (copy) copy.onclick = async () => {
      const sample = guide.querySelector('pre code');
      try {
        await navigator.clipboard.writeText(sample.textContent.trim());
        status.textContent = window.tpText('Copied');
      } catch {
        // Some intranet deployments have no Clipboard API.
        sample.tabIndex = -1;
        sample.focus();
        const selection = window.getSelection();
        selection.selectAllChildren(sample);
        status.textContent = window.tpText('Select and copy the example manually.');
      }
    };
  }
})();
