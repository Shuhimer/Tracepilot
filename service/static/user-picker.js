(() => {
  function init(root) {
    if (root.dataset.pickerReady) return;
    root.dataset.pickerReady = 'true';
    const search = root.querySelector('[data-user-search]');
    const department = root.querySelector('[data-user-department]');
    const selected = root.querySelector('.user-picker-selected');
    const results = root.querySelector('[data-user-results]');
    const status = root.querySelector('[data-user-status]');
    const multiple = root.dataset.multiple === 'true';
    let timer, sequence = 0, departments = new Map();
    function display(name, id, departmentId) {
      return (name || id) + (name && name !== id ? ` (${id})` : '') + (departmentId ? ` · ${departments.get(String(departmentId)) || departmentId}` : '');
    }
    function validate() {
      if (!multiple) {
        // A valid selection is represented by a hidden input, not search text.
        search.required = !selected.querySelector('input');
        search.setCustomValidity(selected.querySelector('input') ? '' : root.dataset.required);
      }
    }
    function add(user) {
      if ([...selected.querySelectorAll('[data-user-id]')].some(chip => chip.dataset.userId === String(user.id))) return;
      if (!multiple) selected.replaceChildren();
      const chip = document.createElement('span');
      chip.className = 'user-picker-chip';
      chip.dataset.userId = user.id;
      const label = document.createElement('span');
      label.dataset.userLabel = ''; label.dataset.name = user.name || user.id; label.dataset.department = user.department || '';
      label.textContent = display(user.name, user.id, user.department);
      const input = document.createElement('input');
      input.type = 'hidden'; input.name = root.dataset.name; input.value = user.id;
      const remove = document.createElement('button');
      remove.type = 'button'; remove.dataset.removeUser = '';
      remove.setAttribute('aria-label', root.dataset.remove.replace('{name}', user.name || user.id));
      remove.textContent = '×';
      chip.append(label, input, remove); selected.append(chip);
      ++sequence; clearTimeout(timer); search.value = ''; results.replaceChildren(); status.textContent = '';
      validate(); search.focus();
    }
    selected.addEventListener('click', event => {
      const button = event.target.closest('[data-remove-user]');
      if (button) { button.closest('[data-user-id]').remove(); validate(); search.focus(); }
    });
    async function load() {
      const current = ++sequence;
      const params = new URLSearchParams({q: search.value, department: department.value});
      try {
        const response = await fetch('/directory/users?' + params);
        if (!response.ok) throw new Error('Directory request failed');
        const data = await response.json();
        if (current !== sequence) return;
        departments = new Map(data.departments.map(item => [String(item.id), item.name]));
        root.querySelector('[data-department-control]').hidden = !data.departments.length;
        selected.querySelectorAll('[data-user-label]').forEach(label => {
          label.textContent = display(label.dataset.name, label.closest('[data-user-id]').dataset.userId, label.dataset.department);
        });
        const previous = department.value;
        department.replaceChildren(department.options[0]);
        for (const item of data.departments) {
          const option = document.createElement('option'); option.value = item.id; option.textContent = item.name; department.append(option);
        }
        department.value = previous;
        results.replaceChildren();
        const users = data.users.filter(user => ![...selected.querySelectorAll('[data-user-id]')].some(chip => chip.dataset.userId === String(user.id)));
        for (const user of users) {
          const button = document.createElement('button'); button.type = 'button';
          button.textContent = display(user.name, user.id, user.department);
          button.addEventListener('click', () => add(user)); results.append(button);
        }
        status.textContent = users.length ? '' : root.dataset.empty;
      } catch (_) {
        if (current === sequence) { results.replaceChildren(); status.textContent = root.dataset.error; }
      }
    }
    search.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(load, 180); });
    search.addEventListener('focus', load);
    department.addEventListener('change', load);
    validate();
  }
  customElements.define('user-picker', class extends HTMLElement {
    connectedCallback() { init(this); }
  });
})();
