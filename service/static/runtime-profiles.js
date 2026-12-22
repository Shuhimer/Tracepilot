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
  const links = document.querySelectorAll('.system-nav a');
  const panels = document.querySelectorAll('.system-panel');
  function showSettings() {
    const current = Array.from(links).find(link => link.hash === location.hash) || links[0];
    for (const link of links) {
      if (link === current) link.setAttribute('aria-current', 'location');
      else link.removeAttribute('aria-current');
    }
    for (const panel of panels) panel.hidden = panel.id !== current.hash.slice(1);
  }
  window.addEventListener('hashchange', showSettings);
  showSettings();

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
      item.append(name, button('Remove', () => {selectedSpaces.delete(id); renderSelected(); findSpaces();})); chosen.append(item);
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
  const boundsDialog = region.querySelector('#bounds-dialog');
  const boundsForm = region.querySelector('#bounds-form');
  const boundsError = region.querySelector('#bounds-error');
  const rangesButton = region.querySelector('#bounds-open');
  const addButton = region.querySelector('#profile-add');
  const resources = ['cpu_millis','memory_mib','temporary_mib','timeout_seconds'];
  let bounds, hardBounds, registries, editingId;
  const rangeText = ([min,max]) => min.toLocaleString() + ' – ' + max.toLocaleString();
  rangesButton.onclick = () => {
    boundsError.textContent = '';
    for (const key of resources) {
      const [min,max] = hardBounds[key];
      boundsForm.querySelector('[data-range="'+key+'"]').textContent = rangeText(hardBounds[key]);
      bounds[key].forEach((value, index) => Object.assign(boundsForm.elements[key+'_'+index], {min,max,value}));
    }
    boundsDialog.showModal();
  };
  region.querySelector('#bounds-cancel').onclick = () => boundsDialog.close();
  boundsForm.onsubmit = async event => {
    event.preventDefault();
    const values = {};
    boundsError.textContent = '';
    for (const key of resources) {
      const pair = [0,1].map(index => boundsForm.elements[key+'_'+index].valueAsNumber);
      if (pair[0] > pair[1]) {
        boundsError.textContent = t('Minimum cannot exceed maximum.');
        boundsForm.elements[key+'_0'].focus();
        return;
      }
      values[key] = pair;
    }
    const save = boundsForm.querySelector('[type=submit]');
    save.disabled = true;
    try {
      const response = await fetch('/admin/runtime-bounds', {method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(values)});
      const result = await response.json();
      if (response.status === 409 && result.conflicts) {
        boundsError.textContent = t('Adjust these profiles first') + ' · ' + result.conflicts.join(', ');
        return;
      }
      if (!response.ok) throw new Error();
      bounds = result.bounds;
      boundsDialog.close();
      status.textContent = t('Resource ranges saved.');
    } catch { boundsError.textContent = t('Could not save resource ranges.'); }
    finally { save.disabled = false; }
  };
  function edit(profile) {
    clearTimeout(searchTimer); searchSequence++;
    form.reset(); error.textContent = '';
    editingId = profile?.id;
    const values = profile || {name:'', cpu_millis:1000, memory_mib:1024, temporary_mib:2048, timeout_seconds:900, model_call_limit:40, is_default:false};
    region.querySelector('#profile-dialog-title').textContent = t(profile ? 'Edit profile' : 'Add profile');
    const identity = region.querySelector('#profile-id');
    identity.hidden = !profile;
    identity.textContent = profile ? t('Profile ID') + ' · ' + profile.id : '';
    form.elements.name.value = values.name;
    for (const key of resources) {
      const [min,max] = bounds[key];
      Object.assign(form.elements[key], {min,max,value:Math.min(max,Math.max(min,values[key]))});
      form.querySelector('[data-range="'+key+'"]').textContent = rangeText(bounds[key]);
    }
    form.elements.model_call_limit.value = values.model_call_limit;
    for (const kind of ['pip','npm']) {
      const select = form.elements[kind+'_registry'];
      const current = values[kind+'_registry'] || '';
      select.replaceChildren(new Option(t('System default'), ''), new Option(t('Disabled'), '!disabled'));
      for (const alias of registries[kind]) select.add(new Option(alias,alias));
      if (current && current !== '!disabled' && !registries[kind].includes(current)) select.add(new Option(t('Unavailable')+' · '+current,current));
      select.value = current;
      form.elements[kind+'_policy'].value = values[kind+'_policy'] ?? 'standard';
    }
    selectedSpaces = new Map((values.workspace_ids || []).map(id => [String(id), String(id)]));
    form.elements.workspace_scope.value = values.restricted || selectedSpaces.size ? 'selected' : 'all';
    picker.hidden = form.elements.workspace_scope.value !== 'selected'; search.value = ''; results.replaceChildren(); renderSelected();
    if (!picker.hidden) findSpaces();

    form.elements.is_default.checked = values.is_default;
    dialog.showModal();
  }
  async function remove(profile) {
    if (!window.confirm(t('Delete runtime profile?') + ' · ' + profile.name)) return;
    status.textContent = '';
    try {
      const response = await fetch('/admin/runtime-profiles/' + encodeURIComponent(profile.id), {method:'DELETE'});
      if (!response.ok) throw new Error();
      await load(); status.textContent = t('Profile deleted.');
    } catch {status.textContent = t('Could not delete the runtime profile.');}
  }
  const registryLabel = alias => alias === '!disabled' ? t('Disabled') : alias || t('System default');
  const policies = {standard:t('Standard'), safe:t('Safe'), blocked:t('Blocked')};
  function render() {
    list.replaceChildren();
    if (!profiles.length) {list.textContent = t('No runtime profiles configured.'); return;}
    for (const profile of profiles) {
      const card = document.createElement('article'); card.className = 'runtime-profile-card';
      const body = document.createElement('div');
      const name = document.createElement('strong'); name.textContent = profile.name;
      const details = document.createElement('p');
      const mib = n => n % 1024 ? n + ' MiB' : n / 1024 + ' GiB';
      details.textContent = [profile.cpu_millis / 1000 + ' CPU', t('Memory') + ' ' + mib(profile.memory_mib),
        t('Temporary storage') + ' ' + mib(profile.temporary_mib), profile.timeout_seconds + ' s', t('Model calls') + ' ' + profile.model_call_limit].join(' · ');
      const subtitle = document.createElement('small');
      subtitle.textContent = ['PyPI · ' + registryLabel(profile.pip_registry),
        'npm · ' + registryLabel(profile.npm_registry),
        profile.restricted ? t('Selected workspaces') + ' (' + profile.workspace_ids.length + ')' : t('All workspaces')].join('   /   ');
      body.append(name);
      if (profile.is_default) {const badge = document.createElement('small'); badge.textContent = ' · ' + t('Default'); body.append(badge);}
      const installs = document.createElement('small');
      installs.textContent = t('Package installation') + ' · ' + ['pip','npm'].map(kind =>
        kind + ' · ' + policies[profile[kind+'_policy'] ?? 'standard']).join('   /   ');
      body.append(details,subtitle,installs);
      const actions = document.createElement('div'); actions.className = 'runtime-profile-actions';
      actions.append(button('Test', () => {
        location.hash = '#registries';
        showSettings();
        const select = document.querySelector('#runtime-diagnostics select');
        select.value = profile.id;
        select.focus();
        select.scrollIntoView({block:'center'});
      }), button('Edit', () => edit(profile)), button('Delete', () => remove(profile)));
      card.append(body, actions); list.append(card);
    }
  }
  async function load() {
    const response = await fetch('/admin/runtime-profiles');
    if (!response.ok) throw new Error();
    ({profiles,bounds,hard_bounds:hardBounds,registries} = await response.json());
    addButton.disabled = rangesButton.disabled = false;
    const diagnosticSelect = document.querySelector('#runtime-diagnostics select[name=profile_id]');
    const previousProfile = diagnosticSelect.value;
    diagnosticSelect.replaceChildren(diagnosticSelect.options[0]);
    for (const profile of profiles) {
      const option = document.createElement('option'); option.value = profile.id; option.textContent = profile.name;
      diagnosticSelect.append(option);
    }
    diagnosticSelect.value = [...diagnosticSelect.options].some(option => option.value === previousProfile) ? previousProfile : '';
    render();
    await refreshRegistries();
  }
  region.querySelector('#profile-add').addEventListener('click', () => edit(null));
  region.querySelector('#profile-cancel').addEventListener('click', () => dialog.close());
  form.addEventListener('submit', async event => {
    event.preventDefault(); error.textContent = '';
    const profile = {id:editingId, name:form.elements.name.value, is_default:form.elements.is_default.checked};
    for (const key of [...resources,'model_call_limit']) profile[key] = Number(form.elements[key].value);
    profile.workspace_ids = form.elements.workspace_scope.value === 'selected' ? [...selectedSpaces.keys()] : [];
    if (form.elements.workspace_scope.value === 'selected' && !profile.workspace_ids.length) {error.textContent = t('Select at least one workspace.'); return;}
    for (const kind of ['pip','npm']) {
      const alias = form.elements[kind+'_registry'].value;
      profile[kind+'_registry'] = alias;
      profile[kind+'_policy'] = form.elements[kind+'_policy'].value;
      if (alias && alias !== '!disabled' && !registries[kind].includes(alias)) {
        error.textContent = t('Unavailable') + ' · ' + alias;
        form.elements[kind+'_registry'].focus();
        return;
      }
    }
    const save = form.querySelector('[type=submit]'); save.disabled = true;
    try {
      const response = await fetch('/admin/runtime-profiles', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(profile)});
      if (!response.ok) throw new Error();
      dialog.close(); await load(); status.textContent = t('Profile saved.');
    } catch {error.textContent = t('Could not save the runtime profile. Check the values and try again.');}
    finally {save.disabled = false;}
  });
  const registryDialog = document.querySelector('#registry-dialog');
  const editor = document.querySelector('#registry-form');
  const fields = editor.elements;
  const output = editor.querySelector('#registry-result');
  const registryStages = editor.querySelector('#registry-stages');
  const registrySave = editor.querySelector('#registry-save');
  const test = editor.querySelector('#registry-test');
  const file = editor.querySelector('#registry-file');
  const notice = document.querySelector('#registry-status');
  const endpoint = '/admin/runtime-registries';
  const path = entry => endpoint + '/' + entry.kind + '/' + encodeURIComponent(entry.alias);
  const templates = {pip:'[global]\nindex-url = https://packages.example.org/pypi/simple/\ntimeout = 30\n',
                     npm:'registry=https://packages.example.org/npm/\nstrict-ssl=true\n'};
  let entries = [], active, probeId, generation = 0;
  function result(text, error=false) {
    output.textContent = text;
    output.dataset.error = String(error);
  }
  function invalidate() {
    generation++;
    probeId = null;
    registryStages.replaceChildren();
    registrySave.disabled = true;
    test.disabled = false;
    result('');
  }
  const transportWarning = editor.querySelector('#registry-http-warning');
  function updateTransportWarning() {
    if (!transportWarning) return;
    transportWarning.hidden =
      !/^\s*(?:(?:index-url|registry)\s*=\s*)?http:\/\//im.test(fields.content.value);
  }
  fields.content.addEventListener('input', updateTransportWarning);
  function configure(kind, content) {
    fields.kind.value = kind;
    editor.querySelector('#registry-filename').textContent = kind === 'pip' ? 'pip.conf' : '.npmrc';
    editor.querySelector('#registry-options').textContent = kind === 'pip'
      ? '[global] · index-url · trusted-host (HTTP) · timeout · retries · disable-pip-version-check'
      : 'registry · strict-ssl=true · audit · fund · fetch-timeout · fetch-retries';
    fields.content.placeholder = templates[kind];
    fields.content.value = content ?? '';
    updateTransportWarning();
    fields.package.value = kind === 'pip' ? 'requests' : 'lodash';
  }
  function openRegistry(entry) {
    invalidate();
    active = entry;
    editor.reset();
    fields.kind.disabled = fields.alias.readOnly = !!entry;
    fields.alias.value = entry?.alias || '';
    editor.querySelector('h2').textContent = entry ? t('Edit registry') : t('Add registry');
    configure(entry?.kind || 'pip',entry?.content);
    registryDialog.showModal();
    (entry ? fields.content : fields.alias).focus();
  }
  editor.addEventListener('input', invalidate);
  fields.kind.onchange = () => configure(fields.kind.value);
  editor.querySelector('#registry-import').onclick = () => file.click();
  file.onchange = async () => {
    const picked = file.files[0];
    if (!picked) return;
    file.value = '';
    invalidate();
    const seq = generation;
    try {
      if (picked.size > 8192) throw new Error();
      const text = new TextDecoder('utf-8',{fatal:true}).decode(await picked.arrayBuffer());
      if (seq === generation) {
        fields.content.value = text;
        updateTransportWarning();
      }
    } catch {if (seq === generation) result(t('Choose a UTF-8 file up to 8 KiB.'),true);}
  };
  editor.querySelector('#registry-cancel').onclick = () => registryDialog.close();
  registryDialog.onclose = () => {invalidate(); editor.reset();};
  document.querySelector('#registry-add').onclick = () => openRegistry(null);
  document.querySelector('#profile-add-registry').onclick = () => openRegistry(null);
  const entryValue = () => ({kind:fields.kind.value,alias:fields.alias.value.trim(),content:fields.content.value});
  async function refreshRegistries() {
    const list = document.querySelector('#registry-list');
    try {
      const response = await fetch(endpoint);
      if (!response.ok) throw new Error();
      entries = (await response.json()).registries;
      list.replaceChildren();
      if (!entries.length) list.textContent = t('No registries added. Profiles can use system defaults.');
      for (const entry of entries) {
        const card = document.createElement('article');
        const body = document.createElement('div');
        const title = document.createElement('strong');
        title.textContent = (entry.kind === 'pip' ? 'PyPI' : 'npm') + ' · ' + entry.alias;
        const detail = document.createElement('small');
        detail.textContent = entry.used_by.length ? t('Used by')+' · '+entry.used_by.join(', ') : t('Not in use');
        body.append(title,detail);
        const actions = document.createElement('div');
        actions.className = 'runtime-profile-actions';
        if (entry.conflict) actions.textContent = t('Alias conflict. Contact the operator.');
        else if (entry.managed) actions.textContent = t('Managed by operator');
        else {
          const del = button('Delete',async () => {
            if (!confirm(t('Delete registry?') + ' · ' + entry.alias)) return;
            try {
              const response = await fetch(path(entry),{method:'DELETE'});
              if (!response.ok) throw new Error();
              await load();
              notice.textContent = t('Registry deleted.');
            } catch { notice.textContent = t('Could not delete the registry. Check linked profiles.'); }
          });
          del.disabled = entry.used_by.length > 0;
          actions.append(button('Edit',()=>openRegistry(entry)),del);
        }
        card.append(body,actions);
        list.append(card);
      }
    } catch {notice.textContent = t('Could not load registries.');}
  }
  const failures = {
    tls: t('TLS verification failed. Check the registry hostname and runtime CA bundle.'),
    dns: t('The runtime could not resolve the registry hostname. Check DNS.'),
    network: t('Cannot reach the registry. Check the runtime NetworkPolicy and gateway.'),
    access: t('Access denied. Check the package gateway permissions.'),
    missing: t('Check the registry path and package name. PyPI tests require a compatible wheel.'),
    timeout: t('Test timed out. Check runtime egress and the sandbox test deadline.')
  };
  const metadataTimeouts = {
    timeout: t('Socket timed out'),
    http408: t('HTTP 408 Request Timeout'),
    http504: t('HTTP 504 Gateway Timeout')
  };
  function renderRegistryStages(probe, kind) {
    const labels = {environment:t('Runtime environment'), registry:t('Package metadata (HTTP)')};
    if (kind === 'pip') labels.python = t('pip installation');
    else labels.npm = t('npm installation');
    const states = {running:t('Running'), passed:t('Passed'), timeout:t('Timed out'), deadline:t('Timed out')};
    const active = ['queued','running'].includes(probe.status);
    const items = Object.entries(labels).map(([key,label]) => {
      const status = probe.stages?.[key];
      const item = document.createElement('li');
      const advisory = key === 'registry' && metadataTimeouts[status];
      const state = advisory ? advisory + ' · ' + t('The installation determines the test result.')
        : status ? states[status] || t('Failed') : active ? t('Pending') : '—';
      item.textContent = label + ' · ' + state;
      if (!advisory && status && !['running','passed'].includes(status)) item.dataset.error = 'true';
      return item;
    });
    registryStages.replaceChildren(...items);
  }
  function failureMessage(stages = {}) {
    if (stages.job === 'deadline') return t('Kubernetes stopped the test at the Job deadline. Check Pod startup, registry access and the sandbox test deadline.');
    if (stages.registry === 'missing') return t('Package metadata not found (HTTP 404). Check the registry path and package name.');
    if (stages.registry === 'failed') return t('Could not retrieve package metadata. Check the registry URL and server response.');
    if (!metadataTimeouts[stages.registry] && failures[stages.registry]) return failures[stages.registry];
    if (stages.registry === 'passed' && stages.python === 'missing') {
      return t('Package metadata found. Check for a wheel compatible with the runtime Python version and platform.');
    }
    if (stages.registry === 'passed' && stages.npm === 'missing') {
      return t('Package metadata found. Check that the package archive and dependencies are available.');
    }
    const code = stages.npm || stages.python || stages.environment;
    if (code === 'timeout' && (stages.npm || stages.python)) {
      return t('Installation timed out. Check outbound access from the runtime to the registry and the package manager timeout. The sandbox deadline limits the whole test.');
    }
    if (failures[code]) return failures[code];
    if (!stages.npm && !stages.python) return t('Check the runtime Job, worker image and sandbox test deadline.');
    return t('Installation failed. Check package availability and runtime network access.');
  }
  editor.onsubmit = async event => {
    event.preventDefault();
    invalidate();
    const seq = generation;
    const url = fields.content.value.trim();
    if (/^https?:\/\/\S+$/i.test(url)) {
      fields.content.value = (fields.kind.value === 'pip' ? '[global]\nindex-url = ' : 'registry=') + url;
    }
    const registry = entryValue();
    if (!active && entries.some(e => e.kind === registry.kind && e.alias === registry.alias)) {
      result(t('This alias is already in use.'),true);
      return;
    }
    test.disabled = true;
    result(t('Starting test…'));
    try {
      const payload = {registry,[registry.kind+'_package']:fields.package.value.trim()};
      const response = await fetch('/admin/runtime/diagnostics',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
      if (generation !== seq) return;
      if ([400,409].includes(response.status)) {
        const error = await response.json();
        if (generation === seq) result(t(error.message || 'Check the configuration, alias and test package.'),true);
        return;
      }
      if (!response.ok) throw new Error();
      let probe = await response.json();
      const id = probe.id;
      while (generation === seq && ['queued','running'].includes(probe.status)) {
        renderRegistryStages(probe, registry.kind);
        result(probe.status === 'queued' ? t('Waiting for a worker. Check runtime capacity and the controller.')
          : probe.stages?.environment === 'passed' ? t('Testing package registries…') : t('Starting runtime…'));
        await new Promise(resolve => setTimeout(resolve,1500));
        if (generation !== seq) return;
        const poll = await fetch('/admin/runtime/diagnostics/'+encodeURIComponent(id), {cache:'no-store'});
        if (generation !== seq) return;
        if (poll.status === 404) return result(t('Test expired. Check runtime capacity and try again.'),true);
        if (!poll.ok) throw new Error();
        probe = await poll.json();
      }
      if (generation !== seq) return;
      renderRegistryStages(probe, registry.kind);
      if (!id || probe.status !== 'passed') return result(failureMessage(probe.stages),true);
      probeId = id;
      registrySave.disabled = false;
      result(t('Package registry test passed.'));
    } catch {if (generation === seq) result(t('Could not complete the package registry test.'),true);}
    finally {if (generation === seq) test.disabled = false;}
  };
  registrySave.onclick = async () => {
    if (!probeId) return;
    const entry = entryValue();
    registrySave.disabled = true;
    test.disabled = true;
    editor.inert = true;
    registryDialog.oncancel = e => e.preventDefault();
    try {
      const response = await fetch(active ? path(entry) : endpoint,{method:active?'PUT':'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...entry,probe_id:probeId})});
      if (!response.ok) throw new Error();
      registryDialog.close();
      if (dialog.open) {
        const selector = form.elements[entry.kind+'_registry'];
        selector.add(new Option(entry.alias,entry.alias,true,true));
        registries[entry.kind].push(entry.alias);
      }
      notice.textContent = t('Registry saved.');
      load().catch(() => {status.textContent=t('Could not load runtime profiles.');});
    } catch {result(t('Could not save the registry. Check the alias and test again.'),true);}
    finally {editor.inert = false;registryDialog.oncancel = null;test.disabled = false;}
  };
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
      usageRows.closest('.scroll').hidden = !data.profiles.length;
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
    const states = {running:t('Running'), passed:t('Passed'), failed:t('Failed'), timeout:t('Timed out'), deadline:t('Timed out')};
    for (const [key,label] of Object.entries(labels)) {
      if (!stages[key]) continue;
      const item = document.createElement('li'); item.textContent = label + ' · ' + (states[stages[key]] || failures[stages[key]] || t('Failed'));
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
      const probe = await response.json();
      if (response.status === 409 && probe.message === 'Package installation blocked by profile.') {
        diagnosticStatus.textContent = t('This profile blocks installation. Clear the package field for the blocked manager or select another profile.');
        return;
      }
      if (!response.ok) throw new Error();
      let state = probe.status, stages = probe.stages; renderStages(stages);
      while (state === 'queued' || state === 'running') {
        diagnosticStatus.textContent = state === 'queued' ? t('Waiting for a test worker…') : t('Testing package registries…');
        await new Promise(resolve => setTimeout(resolve, 1500));
        const result = await fetch('/admin/runtime/diagnostics/' + encodeURIComponent(probe.id));
        if (!result.ok) throw new Error();
        const update = await result.json(); state = update.status; stages = update.stages; renderStages(stages);
      }
      diagnosticStatus.textContent = state === 'passed' ? t('Package registry test passed.') : failureMessage(stages);
    } catch {diagnosticStatus.textContent = t('Could not complete the package registry test.');}
    finally {send.disabled = false;}
  });
})();
