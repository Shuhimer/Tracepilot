(() => {
  const palette = document.querySelector('#command-palette');
  const trigger = document.querySelector('#command-open');
  const query = palette.querySelector('input');
  const list = palette.querySelector('[role=listbox]');
  const options = [...list.children];
  let visible = [];
  let selected;
  options.forEach((option, index) => option.id = 'palette-option-' + index);

  function choose(option) {
    selected?.setAttribute('aria-selected', 'false');
    selected = option;
    if (!selected) {
      query.removeAttribute('aria-activedescendant');
      return;
    }
    selected.setAttribute('aria-selected', 'true');
    query.setAttribute('aria-activedescendant', selected.id);
    selected.scrollIntoView({block:'nearest'});
  }

  function filter() {
    const words = query.value.trim().toLocaleLowerCase().split(/\s+/);
    visible = options.filter(option => {
      const label = option.textContent.toLocaleLowerCase();
      option.hidden = !words.every(word => label.includes(word));
      return !option.hidden;
    });
    list.scrollTop = 0;
    palette.querySelector('[role=status]').hidden = visible.length > 0;
    choose(visible[0]);
  }

  function open() {
    query.value = '';
    palette.showModal();
    query.focus();
    filter();
  }

  function activate(option) {
    if (!option || option.hidden) return;
    palette.close();
    if (option.dataset.action) {
      document.getElementById(option.dataset.action)?.click();
      return;
    }
    const draft = document.querySelector('#compose textarea')?.value;
    if (draft || document.body.classList.contains('split-host') || window !== window.top) {
      window.open(option.dataset.url, '_blank', 'noopener');
    } else {
      document.dispatchEvent(new Event('command-navigation'));
      location.assign(option.dataset.url);
    }
  }

  if (/Mac|iPhone|iPad/.test(navigator.platform)) trigger.querySelector('kbd').textContent = '⌘ ⇧ P';
  trigger.title += ' · ' + trigger.querySelector('kbd').textContent;
  trigger.addEventListener('click', open);
  document.addEventListener('keydown', event => {
    if (event.defaultPrevented || event.isComposing || event.altKey || event.repeat ||
        !event.shiftKey || !(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== 'p' ||
        document.querySelector('dialog[open]')) return;
    event.preventDefault();
    open();
  });
  query.addEventListener('input', filter);
  query.addEventListener('keydown', event => {
    if (event.isComposing) return;
    if (event.key === 'Enter') {
      event.preventDefault();
      activate(selected);
    } else if (['ArrowDown', 'ArrowUp'].includes(event.key)) {
      event.preventDefault();
      const step = event.key === 'ArrowDown' ? 1 : -1;
      if (visible.length) choose(visible[(visible.indexOf(selected)+step+visible.length)%visible.length]);
    }
  });
  list.addEventListener('click', event => activate(event.target.closest('[role=option]')));
  document.querySelector('[data-start-upload]')?.addEventListener('click', () => {
    document.querySelector('#show-upload').click();
  });
  const sample = document.querySelector('[data-start-example]');
  const prompt = document.querySelector('#compose textarea');
  if (sample && prompt) {
    const sync = () => sample.disabled = !!prompt.value.trim();
    sample.addEventListener('click', () => {
      if (!prompt.value.trim()) {
        prompt.value = sample.dataset.prompt;
        prompt.dispatchEvent(new Event('input', {bubbles:true}));
      }
      prompt.focus();
    });
    prompt.addEventListener('input', sync);
    sync();
  }
})();
