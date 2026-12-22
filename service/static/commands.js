(() => {
  const form = document.querySelector('#compose');
  const input = form.elements.prompt;
  const menu = document.querySelector('#suggestions');
  const commands = {
    plan: window.tpText("Plan"), agent: window.tpText("Agent"), review: window.tpText("Review"),
    model: window.tpText("Select model"), reasoning: window.tpText("Select reasoning level"), tools: window.tpText("MCP and agent settings"),
    skills: window.tpText("Skill settings"), new: window.tpText("New conversation"), help: window.tpText("Command list")
  };
  const controls = {model: form.elements.model, reasoning: form.elements.reasoning_effort};
  let choices = [], index = 0, sequence = 0, runtimeCommands = [];
  const sid = /^\/sessions\/([a-f0-9-]+)/i.exec(location.pathname)?.[1];
  let commandSequence=0, packageSelection;
  async function loadRuntimeCommands() {
    if (!sid) return;
    const ticket=++commandSequence;
    const query = new URLSearchParams({selected:'1'});
    for (const box of form.elements) if (box.name === 'packages' && box.checked) query.append('packages',box.value);
    const selection = query.toString();
    if (packageSelection !== undefined && packageSelection !== selection) {
      runtimeCommands = [];
      hide();
    }
    packageSelection = selection;
    try {
      const response=await fetch('/sessions/'+encodeURIComponent(sid)+'/commands?'+query);
      if (!response.ok) return;
      const data = await response.json();
      if (ticket !== commandSequence) return;
      runtimeCommands = data.commands || [];
      if (document.activeElement === input && input.value.startsWith('/')) suggest();
    } catch { /* Existing commands remain available. */ }
  }
  document.addEventListener('change',event=>{if(event.target.form===form && event.target.name==='packages') loadRuntimeCommands();});
  window.tpRefreshCommands=loadRuntimeCommands;
  loadRuntimeCommands();
  window.tpCommandRoute=text=>{
    const name=/^\/([^\s]+)/.exec(text.trim())?.[1];
    if (!name) return '';
    if (Object.hasOwn(commands,name)) return 'local';
    return runtimeCommands.find(command=>command.name.replace(/^\//,'')===name)?.source || '';
  };
  window.tpRuntimeCommand=text=>{
    const name=/^\/([^\s]+)/.exec(text.trim())?.[1];
    return Boolean(name && !Object.hasOwn(commands,name) && runtimeCommands.some(command=>command.name.replace(/^\//,'')===name));
  };

  let fileRequest;
  function hide() {
    fileRequest?.abort();
    sequence++;
    choices = [];
    input.removeAttribute('aria-activedescendant');
    menu.hidden = true;
  }
  function replace(value, start = 0) {
    input.setRangeText(value, start, input.selectionEnd, 'end');
    input.focus();
    input.dispatchEvent(new Event('input', {bubbles: true}));
  }
  function show(items, fallback = window.tpText("No matching items.")) {
    choices = items;
    index = 0;
    menu.replaceChildren();
    for (const [i, item] of items.entries()) {
      const button = document.createElement('button');
      button.type = 'button';
      button.id = 'compose-option-' + i;
      button.setAttribute('role','option');
      button.setAttribute('aria-selected',String(i === index));
      button.tabIndex = -1;
      button.textContent = item.label;
      button.classList.toggle('active', i === 0);
      button.onmousedown = event => event.preventDefault();
      button.onclick = item.run;
      menu.append(button);
    }
    if (items.length) input.setAttribute('aria-activedescendant',menu.firstChild.id);
    else {
      input.removeAttribute('aria-activedescendant');
      menu.textContent = fallback;
    }
    menu.hidden = false;
  }
  function clear() {
    input.value = '';
    input.dispatchEvent(new Event('input', {bubbles: true}));
    hide();
  }
  function apply(control, option) {
    control.value = option.value;
    clear();
    const save = document.querySelector('#tool-dialog [formaction]');
    if (save) setTimeout(() => form.requestSubmit(save), 0);
    else input.focus();
  }
  function options(name, query) {
    const control = controls[name];
    return [...control.options].filter(option =>
      [option.value || 'default', option.text].some(s => s.toLowerCase().includes(query.toLowerCase()))
    ).map(option => ({label: option.text, run: () => apply(control, option)}));
  }
  function execute(name) {
    if (Object.hasOwn(controls, name)) {
      input.select();
      replace('/' + name + ' ');
    } else if (['plan','agent','review'].includes(name)) {
      const mode=form.elements.execution_mode;
      if(mode.disabled) return;
      mode.value=name;
      mode.dispatchEvent(new Event('change'));
      clear();
      input.focus();
    } else if (name === 'help') {
      input.select();
      replace('/');
    } else if (name === 'tools') {
      clear();
      document.querySelector('#open-tools').click();
    } else if (name === 'skills') {
      clear();
      document.querySelector('#open-tools').click();
      document.querySelector('#skills-settings').scrollIntoView({block: 'nearest'});
    } else if (name === 'new') {
      clear();
      location.assign(form.dataset.space ? '/?space=' + encodeURIComponent(form.dataset.space) : '/');
    }
  }
  const slash = /^\/([a-z0-9_.:-]*)(?:\s+([\s\S]*))?$/i;
  const skillBoxes = () => [...document.querySelectorAll('#skills-settings [name=skills]:checked')];
  const skillName = name => name === 'skill-creator' ? 'skill-creator' : name.startsWith('skill:') ? name.slice(6) : null;
  const activeSkill = name => skillBoxes().some(box => box.value === skillName(name));
  function slashChoices(name, argument) {
    if (argument !== undefined && Object.hasOwn(controls, name)) return options(name, argument);
    if (argument !== undefined) return [];
    const standard = Object.entries(commands).filter(([key]) => key.startsWith(name))
      .map(([key, label]) => ({label: '/' + key + '　' + label, run: () => execute(key)}));
    const skills = skillBoxes().filter(box => ('skill:' + box.value).startsWith(name)).map(box => ({
      label: '/skill:' + box.value + '　' + box.dataset.description,
      run: () => { input.select(); replace('/skill:' + box.value + ' '); hide(); }
    }));
    const creator = skillBoxes().find(box => box.value === 'skill-creator');
    if (creator && 'skill-creator'.startsWith(name)) skills.push({
      label: '/skill-creator　' + creator.dataset.description,
      run: () => { input.select(); replace('/skill:skill-creator '); hide(); }
    });
    const runtime = runtimeCommands.filter(command=>{
      const key=command.name.replace(/^\//,'');
      return key.toLowerCase().startsWith(name) && !Object.hasOwn(commands,key) && !activeSkill(key);
    }).map(command=>({label:'/'+command.name.replace(/^\//,'')+'　'+(command.description || ''),
      run:()=>{input.select();replace('/'+command.name.replace(/^\//,'')+' ');hide();}}));
    return standard.concat(skills,runtime);
  }
  async function suggest() {
    fileRequest?.abort();
    const ticket = ++sequence;
    const before = input.value.slice(0, input.selectionStart);
    const command = input.value.match(slash);
    if (command && !(command[2] !== undefined && (activeSkill(command[1].toLowerCase()) || window.tpRuntimeCommand(input.value)))) {
      show(slashChoices(command[1].toLowerCase(), command[2]), window.tpText("Unsupported command or value. /help"));
      return;
    }
    const match = before.match(/(?:^|\s)@("((?:[^"\\\n]|\\["\\])*)|([^"\s]*))$/u);
    if (!match) { hide(); return; }
    const quoted = match[2] !== undefined;
    const query = quoted ? match[2].replace(/\\(["\\])/g, '$1') : match[3];
    const start = before.length - match[1].length - 1;
    const insert = value => { replace(value + ' ', start); hide(); };
    const agents = [...document.querySelectorAll('#tool-dialog [name=agents]')];
    const servers = [...document.querySelectorAll('#tool-dialog [name=servers]')];
    const enable = box => {
      if (box.checked) return;
      box.checked = true;
      window.tpToolSummary?.();
    };
    const off = box => box.checked ? '' : ' · ' + window.tpText("Turn on for this chat");
    const agentQuery = query.replace(/^agent:/, '').toLowerCase();
    const items = quoted ? [] : agents.filter(box =>
      [box.value, box.dataset.label].some(s => s.toLowerCase().includes(agentQuery))
    ).map(box => {
      const name = box.dataset.label;
      const unique = agents.filter(peer => peer.dataset.label === name || peer.value === name).length === 1;
      const ref = unique ? name : box.value;
      return {label: window.tpText("Agent · ") + box.dataset.display + (unique ? '' : ' · ' + box.value) + off(box),
        run: () => { enable(box); insert('@agent:' + JSON.stringify(ref)); }};
    });
    const serverQuery = query.replace(/^mcp:/, '').toLowerCase();
    if (!quoted && !query.startsWith('agent:')) for (const box of servers) {
      if (!box.dataset.label.toLowerCase().includes(serverQuery)) continue;
      items.push({label: 'MCP · ' + box.dataset.display + off(box),
        run: () => { enable(box); insert('@mcp:' + JSON.stringify(box.dataset.label)); }});
    }
    show(items, form.dataset.space ? window.tpText("Searching files…") : window.tpText("No connected files."));
    if (!form.dataset.space || !quoted && /^(agent|mcp):/.test(query)) return;
    try {
      await new Promise(resolve => setTimeout(resolve, 140));
      if (ticket !== sequence) return;
      fileRequest = new AbortController();
      const response = await fetch('/storage/' + form.dataset.space + '/search?folders=1&q=' + encodeURIComponent(query), {signal:fileRequest.signal});
      if (!response.ok) throw Error();
      const paths = await response.json();
      if (ticket !== sequence) return;
      for (const path of paths) {
        const quote = quoted || /[\s"\\]/.test(path) || /^(agent|mcp):/.test(path);
        items.push({label: (path.endsWith('/') ? window.tpText("Folder · ") : window.tpText("File · ")) + path,
          run: () => insert('@' + (quote ? JSON.stringify(path) : path))});
      }
      show(items);
    } catch {
      if (ticket === sequence) show(items, window.tpText("Could not load files."));
    }
  }
  form.addEventListener('submit', event => {
    if (event.submitter?.hasAttribute('formaction')) return;
    const text = input.value.trim();
    if (!/^\/(?:[a-z0-9_.:-]+(?:\s|$)|$)/i.test(text)) return;
    const match = text.match(slash);
    if (match && activeSkill(match[1].toLowerCase())) {
      input.value = '/skill:' + skillName(match[1].toLowerCase()) + (match[2] !== undefined ? ' ' + match[2] : '');
      hide();
      return;
    }
    if (window.tpRuntimeCommand(text)) { hide(); return; }
    event.preventDefault();
    const name = match?.[1].toLowerCase();
    if (Object.hasOwn(controls, name) && match[2]) {
      const hits = options(name, match[2]);
      if (hits.length === 1) hits[0].run();
      else show(hits);
    } else if (Object.hasOwn(commands, name) && !match[2]) execute(name);
    else show(slashChoices(name || '', undefined), window.tpText("Unsupported command. /help"));
  });
  input.addEventListener('input', suggest);
  input.addEventListener('keydown', event => {
    if (menu.hidden || event.isComposing || event.keyCode === 229) return;
    if (event.key === 'Escape') { hide(); return; }
    if (!choices.length || event.shiftKey || event.altKey || event.ctrlKey || event.metaKey) return;
    if (!['ArrowDown', 'ArrowUp', 'Enter', 'Tab'].includes(event.key)) return;
    const exact = input.value.trim().match(slash);
    if (event.key === 'Enter' && exact && exact[2] === undefined && (activeSkill(exact[1].toLowerCase()) || window.tpRuntimeCommand(input.value))) { hide(); return; }
    event.preventDefault();
    event.stopImmediatePropagation();
    if (event.key === 'Enter' || event.key === 'Tab') choices[index].run();
    else {
      index = (index + (event.key === 'ArrowDown' ? 1 : -1) + choices.length) % choices.length;
      [...menu.children].forEach((button, i) => {
        button.classList.toggle('active', i === index);
        button.setAttribute('aria-selected',String(i === index));
      });
      input.setAttribute('aria-activedescendant',menu.children[index].id);
      menu.children[index].scrollIntoView({block: 'nearest'});
    }
  }, true);
  document.addEventListener('pointerdown', e => { if (!form.contains(e.target)) hide(); });
})();
