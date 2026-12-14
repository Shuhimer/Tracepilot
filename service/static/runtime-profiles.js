(() => {
  const t = window.tpText;
  const choice = document.querySelector('#runtime-choice');
  if (choice) {
    const select = choice.querySelector('select');
    const composer = choice.closest('form');
    let revision = 0;
    async function refreshChoices() {
      const current = ++revision;
      const storage = composer.dataset.space;
      const url = '/runtime-profiles' + (storage ? '?storage=' + encodeURIComponent(storage) : '');
      try {
        const response = await fetch(url);
        if (!response.ok) throw new Error();
        const {profiles} = await response.json();
        if (current !== revision) return;
        const selected = select.value;
        select.replaceChildren(select.options[0]);
        for (const profile of profiles) select.add(new Option(profile.name, profile.id));
        if (selected && !profiles.some(profile => profile.id === selected)) {
          select.add(new Option(t('Unavailable runtime profile'), selected));
        }
        select.value = selected;
        choice.hidden = !profiles.length && !selected;
      } catch {
        if (current === revision) choice.hidden = false;
      }
    }
    new MutationObserver(refreshChoices).observe(composer, {attributeFilter:['data-space']});
    refreshChoices();
  }
  const region = document.querySelector('#runtime-profiles');
  if (!region) return;
  const list = region.querySelector('#profile-list');
  const status = region.querySelector('#profile-status');
  const dialog = region.querySelector('#profile-dialog');
  const form = region.querySelector('#profile-form');
  const error = region.querySelector('#profile-error');
  let profiles = [];
  const picker = region.querySelector('#profile-workspace-picker');
  const search = region.querySelector('#profile-workspace-search');
  const results = region.querySelector('#profile-workspace-results');
  const chosen = region.querySelector('#profile-workspace-selected');
  let selectedSpaces = new Map(), searchTimer, searchSequence = 0;
  function renderSelected() {
    chosen.replaceChildren();
    if (!selectedSpaces.size) {chosen.textContent = t('No workspaces selected'); return;}
    for (const [id, label] of selectedSpaces) {
      const item = document.createElement('div'); item.className = 'profile-workspace-item';
      const name = document.createElement('span'); name.textContent = label;
      item.append(name, button('Remove', () => {selectedSpaces.delete(id); renderSelected();})); chosen.append(item);
    }
  }
  async function findSpaces() {
    const seq = ++searchSequence;
    try {
      const response = await fetch('/admin/runtime-profile-workspaces?' + new URLSearchParams({q:search.value}));
      if (!response.ok) throw new Error();
      const data = await response.json(); if (seq !== searchSequence) return;
      results.replaceChildren();
      for (const space of data.workspaces) {
        const label = `${space.name} · ${space.owner_id}`;
        if (selectedSpaces.has(String(space.id))) {selectedSpaces.set(String(space.id), label); continue;}
        results.append(button(label, () => {selectedSpaces.set(String(space.id), label); renderSelected(); findSpaces();}));
      }
      renderSelected();
      if (!results.childNodes.length) results.textContent = t('No matching workspaces.');
    } catch {if (seq === searchSequence) results.textContent = t('Could not load workspaces.');}
  }
  form.addEventListener('change', event => {
    if (event.target.name !== 'workspace_scope') return;
    picker.hidden = form.elements.workspace_scope.value !== 'selected';
    if (!picker.hidden) findSpaces();
  });
  search.addEventListener('input', () => {clearTimeout(searchTimer); searchTimer = setTimeout(findSpaces, 200);});
  const button = (label, action) => {
    const element = document.createElement('button');
    element.type = 'button'; element.textContent = t(label); element.addEventListener('click', action);
    return element;
  };
  function edit(profile) {
    form.reset(); error.textContent = '';
    const values = profile || {id:'', name:'', cpu_millis:1000, memory_mib:1024, temporary_mib:2048, timeout_seconds:900, is_default:false};
    for (const key of ['id','name','cpu_millis','memory_mib','temporary_mib','timeout_seconds']) form.elements[key].value = values[key];
    selectedSpaces = new Map((values.workspace_ids || []).map(id => [String(id), String(id)]));
    form.elements.workspace_scope.value = values.restricted || selectedSpaces.size ? 'selected' : 'all';
    picker.hidden = form.elements.workspace_scope.value !== 'selected'; search.value = ''; results.replaceChildren(); renderSelected();
    if (!picker.hidden) findSpaces();
    form.elements.id.readOnly = Boolean(profile);
    form.elements.is_default.checked = values.is_default;
    dialog.showModal();
  }
  async function remove(profile) {
    if (!window.confirm(t('Delete runtime profile?'))) return;
    status.textContent = '';
    try {
      const response = await fetch('/admin/runtime-profiles/' + encodeURIComponent(profile.id), {method:'DELETE'});
      if (!response.ok) throw new Error();
      await load(); status.textContent = t('Profile deleted.');
    } catch {status.textContent = t('Could not delete the runtime profile.');}
  }
  function render() {
    list.replaceChildren();
    if (!profiles.length) {list.textContent = t('No runtime profiles configured.'); return;}
    for (const profile of profiles) {
      const card = document.createElement('article'); card.className = 'runtime-profile-card';
      const body = document.createElement('div');
      const name = document.createElement('strong'); name.textContent = profile.name;
      const details = document.createElement('p');
      details.textContent = `${profile.id} · ${profile.cpu_millis} mCPU · ${profile.memory_mib} MiB · ${profile.temporary_mib} MiB · ${profile.timeout_seconds} s`;
      body.append(name);
      if (profile.is_default) {const badge = document.createElement('small'); badge.textContent = ' · ' + t('Default'); body.append(badge);}
      body.append(details);
      const actions = document.createElement('div'); actions.className = 'runtime-profile-actions';
      actions.append(button('Edit', () => edit(profile)), button('Delete', () => remove(profile)));
      card.append(body, actions); list.append(card);
    }
  }
  async function load() {
    const response = await fetch('/admin/runtime-profiles');
    if (!response.ok) throw new Error();
    profiles = (await response.json()).profiles;
    const diagnosticSelect = document.querySelector('#runtime-diagnostics select[name=profile_id]');
    const previousProfile = diagnosticSelect.value;
    diagnosticSelect.replaceChildren(diagnosticSelect.options[0]);
    for (const profile of profiles) {
      const option = document.createElement('option'); option.value = profile.id; option.textContent = profile.name;
      diagnosticSelect.append(option);
    }
    diagnosticSelect.value = [...diagnosticSelect.options].some(option => option.value === previousProfile) ? previousProfile : '';
    render();
  }
  region.querySelector('#profile-add').addEventListener('click', () => edit(null));
  region.querySelector('#profile-cancel').addEventListener('click', () => dialog.close());
  form.addEventListener('submit', async event => {
    event.preventDefault(); error.textContent = '';
    const profile = {id:form.elements.id.value, name:form.elements.name.value, is_default:form.elements.is_default.checked};
    for (const key of ['cpu_millis','memory_mib','temporary_mib','timeout_seconds']) profile[key] = Number(form.elements[key].value);
    profile.workspace_ids = form.elements.workspace_scope.value === 'selected' ? [...selectedSpaces.keys()] : [];
    if (form.elements.workspace_scope.value === 'selected' && !profile.workspace_ids.length) {error.textContent = t('Select at least one workspace.'); return;}
    const save = form.querySelector('[type=submit]'); save.disabled = true;
    try {
      const response = await fetch('/admin/runtime-profiles', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(profile)});
      if (!response.ok) throw new Error();
      dialog.close(); await load(); status.textContent = t('Profile saved.');
    } catch {error.textContent = t('Could not save the runtime profile. Check the values and try again.');}
    finally {save.disabled = false;}
  });
  load().catch(() => { status.textContent = t('Could not load runtime profiles.'); });
  const usage = document.querySelector('#runtime-usage');
  const usageStatus = usage.querySelector('#runtime-usage-status');
  const usageRows = usage.querySelector('#runtime-usage-rows');
  const metricsStatus = usage.querySelector('#runtime-metrics-status');
  const refreshUsage = usage.querySelector('#runtime-usage-refresh');
  async function loadUsage() {
    refreshUsage.disabled = true; usageStatus.textContent = t('Loading runtime usage…');
    try {
      const response = await fetch('/admin/runtime-usage');
      if (!response.ok) throw new Error();
      const data = await response.json();
      usageRows.replaceChildren();
      for (const profile of data.profiles) {
        const row = document.createElement('tr');
        if (profile.metrics_sampled_at) row.title = t('Oldest sample') + ' · ' + new Date(profile.metrics_sampled_at).toLocaleString();
        const values = [profile.name || profile.id || t('Default runtime'), profile.queued, profile.running,
          profile.succeeded, profile.failed, profile.canceled,
          `${Math.round(profile.run_seconds)} s (${profile.completed_samples})`,
          `${profile.active_cpu_limit_millis} mCPU`, `${profile.active_memory_limit_mib} MiB`,
          profile.actual_cpu_millis == null ? '—' : `${profile.actual_cpu_millis} mCPU`,
          profile.actual_memory_mib == null ? '—' : `${profile.actual_memory_mib} MiB`, profile.metrics_samples == null ? '—' : `${profile.metrics_samples} / ${profile.running}`];
        values.forEach((value, index) => {
          const cell = document.createElement(index ? 'td' : 'th');
          if (!index) cell.scope = 'row';
          cell.textContent = value; row.append(cell);
        });
        usageRows.append(row);
      }
      const metrics = data.metrics || {status:'disabled'};
      const states = {available:t('Metrics available'), unavailable:t('Metrics unavailable'), disabled:t('Metrics collection disabled'), stale:t('Metrics are stale')};
      metricsStatus.textContent = states[metrics.status] || t('Metrics unavailable');
      if (metrics.checked_at) metricsStatus.textContent += ' · ' + new Date(metrics.checked_at).toLocaleString();
      usageStatus.textContent = data.profiles.length ? t('Completed runtime shows total seconds and measured run count.') : t('No runtime usage yet.');
    } catch {usageStatus.textContent = t('Could not load runtime usage.'); metricsStatus.textContent = '';}
    finally {refreshUsage.disabled = false;}
  }
  refreshUsage.addEventListener('click', loadUsage); loadUsage();
  const diagnostic = document.querySelector('#runtime-diagnostics');
  const diagnosticStatus = document.querySelector('#runtime-diagnostics-status');
  const diagnosticStages = document.querySelector('#runtime-diagnostics-stages');
  function renderStages(stages = {}) {
    diagnosticStages.replaceChildren();
    const labels = {environment:t('Runtime environment'), python:t('Python registry'), npm:t('npm registry')};
    const states = {running:t('Running'), passed:t('Passed'), failed:t('Failed'), timeout:t('Timed out')};
    for (const [key,label] of Object.entries(labels)) {
      if (!stages[key]) continue;
      const item = document.createElement('li'); item.textContent = label + ' · ' + (states[stages[key]] || stages[key]);
      diagnosticStages.append(item);
    }
  }
  diagnostic.addEventListener('submit', async event => {
    event.preventDefault();
    const payload = {pip_package:diagnostic.elements.pip_package.value.trim(), npm_package:diagnostic.elements.npm_package.value.trim(), profile_id:diagnostic.elements.profile_id.value || null};
    if (!payload.pip_package && !payload.npm_package) {diagnosticStatus.textContent = t('Enter at least one package name.'); return;}
    const send = diagnostic.querySelector('button'); send.disabled = true;
    diagnosticStatus.textContent = t('Starting test…'); renderStages();
    try {
      const response = await fetch('/admin/runtime/diagnostics', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
      if (!response.ok) throw new Error();
      const probe = await response.json();
      let state = probe.status; renderStages(probe.stages);
      while (state === 'queued' || state === 'running') {
        diagnosticStatus.textContent = state === 'queued' ? t('Waiting for a test worker…') : t('Testing package registries…');
        await new Promise(resolve => setTimeout(resolve, 1500));
        const result = await fetch('/admin/runtime/diagnostics/' + encodeURIComponent(probe.id));
        if (!result.ok) throw new Error();
        const update = await result.json(); state = update.status; renderStages(update.stages);
      }
      diagnosticStatus.textContent = state === 'passed' ? t('Package registry test passed.') : t('Package registry test failed. Check worker logs and network settings.');
    } catch {diagnosticStatus.textContent = t('Could not complete the package registry test.');}
    finally {send.disabled = false;}
  });
})();
