(() => {
  const t = window.tpText;
  const url = '/admin/connection-policy';
  const form = document.querySelector('#connection-policy');
  const fields = form.querySelector('fieldset');
  const status = document.querySelector('#policy-status');
  const reload = document.querySelector('#policy-reload');
  const origins = document.querySelector('#policy-origins');
  const empty = document.querySelector('#policy-empty');
  const add = document.querySelector('#policy-add');
  const reset = document.querySelector('#policy-reset');
  const flags = [...fields.querySelectorAll('input[type=checkbox]')];
  let revision;

  async function request(path, data, fallback) {
    const response = await fetch(path, data ? {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)
    } : {cache:'no-store'});
    const result = await response.json().catch(() => null);
    if (!response.ok || !result) throw new Error(result?.message || fallback);
    return result;
  }

  function addOrigin(value) {
    const row = document.querySelector('#origin-template').content.firstElementChild.cloneNode(true);
    const input = row.querySelector('input');
    const test = row.querySelector('.origin-test');
    const result = row.querySelector('small');
    input.value = value;
    input.addEventListener('input', () => {
      result.textContent = '';
      result.className = '';
    });
    test.addEventListener('click', async () => {
      if (!input.reportValidity()) return;
      test.disabled = true;
      input.readOnly = true;
      result.className = '';
      result.textContent = t('Testing connection…');
      const fallback = t('Connection test failed.');
      try {
        const data = await request(url + '/test', {origin:input.value.trim()}, fallback);
        result.textContent = data.message;
      } catch (error) {
        result.className = 'settings-error';
        result.textContent = error.message || fallback;
      } finally {
        test.disabled = false;
        input.readOnly = false;
      }
    });
    row.querySelector('.origin-remove').addEventListener('click', () => {
      row.remove();
      empty.hidden = !!origins.childElementCount;
      add.focus();
      clearStatus();
    });
    origins.append(row);
    empty.hidden = true;
    return input;
  }

  function syncCredentials() {
    const credentials = form.elements.allow_http_credentials;
    credentials.disabled = !form.elements.allow_http.checked;
  }

  async function update(data) {
    fields.disabled = true;
    reload.hidden = true;
    status.className = '';
    status.textContent = t('Loading…');
    const fallback = t('Could not update connection policy.');
    try {
      const policy = await request(url, data, fallback);
      revision = policy.revision;
      document.querySelector('#policy-source').textContent = policy.source === 'environment'
        ? t('Deployment defaults') : t('Saved policy');
      for (const flag of flags) flag.checked = policy[flag.name];
      syncCredentials();
      origins.replaceChildren();
      empty.hidden = false;
      policy.origins.forEach(addOrigin);
      reset.disabled = policy.source === 'environment';
      status.textContent = !data ? '' : data.reset ? t('Deployment defaults restored.') : t('Connection policy saved.');
      if (data) status.className = 'settings-notice';
    } catch (error) {
      status.className = 'settings-error';
      status.textContent = error.message || fallback;
      reload.hidden = false;
    } finally {
      fields.disabled = revision === undefined;
    }
  }

  form.elements.allow_http.addEventListener('change', syncCredentials);
  function clearStatus() {
    status.textContent = '';
    status.className = '';
  }
  form.addEventListener('input', clearStatus);
  form.addEventListener('submit', event => {
    event.preventDefault();
    const data = {revision, origins:[...origins.querySelectorAll('input')].map(input => input.value.trim())};
    for (const flag of flags) data[flag.name] = flag.checked;
    update(data);
  });
  add.addEventListener('click', () => {
    clearStatus();
    addOrigin('').focus();
  });
  reset.addEventListener('click', () => {
    if (confirm(t('Restore deployment defaults for all users and discard unsaved changes?'))) {
      update({revision, reset:true});
    }
  });
  reload.addEventListener('click', () => update());
  update();
})();
