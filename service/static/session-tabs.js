(() => {
  const bar = document.querySelector('.conversation-tabs');
  if (window.parent !== window) {
    // Workspace navigation leaves the desk. Conversation submissions stay in this pane.
    document.addEventListener('click', event => {
      const link = event.target.closest('a[href]');
      if (link && link.origin === location.origin && !link.hash && !link.hasAttribute('download')) {
        link.target = '_top';
      }
    });
    return;
  }
  const active = bar.dataset.url;
  const key = 'workspace.tabs.' + bar.dataset.owner;
  const strip = bar.querySelector('.tab-strip');
  const desk = document.querySelector('#pane-desk');
  const previewId = '@preview';
  const preview = document.querySelector('#artifact-panel');
  const previewTitle = preview.querySelector('h2');
  const sideDrop = document.createElement('button');
  sideDrop.className = 'return-preview';
  sideDrop.textContent = window.tpText("Right sidebar");
  desk.append(sideDrop);
  let showMobilePreview = false;

  const frames = new Map();
  const handles = new Map();
  let dragging = '';
  let state = {tabs: []};
  try {
    const saved = JSON.parse(sessionStorage.getItem(key));
    if (Array.isArray(saved?.tabs)) state = saved;
  } catch {}
  const save = () => {
    if (state.tree && state.focus && location.pathname + location.search !== state.focus) {
      history.replaceState(null, '', state.focus);
    }
    try { sessionStorage.setItem(key, JSON.stringify(state)); } catch {}
  };
  const tabFor = url => state.tabs.find(tab => tab.url === url);
  function replace(node, url, replacement) {
    if (typeof node === 'string') return node === url ? replacement : node;
    if (!node) return null;
    const a = replace(node.a, url, replacement);
    const b = replace(node.b, url, replacement);
    return a && b ? {...node, a, b} : a || b;
  }
  function leaves(node) {
    if (!node) return [];
    return typeof node === 'string' ? [node] : [...leaves(node.a), ...leaves(node.b)];
  }
  const sameGroup = (a, b) => tabFor(a)?.group === tabFor(b)?.group;
  const selectedIn = url => leaves(state.tree).find(other => other !== previewId && sameGroup(other, url));
  const sibling = url => state.tabs.find(tab => tab.url !== url && sameGroup(tab.url, url))?.url;
  // Older layouts stored only the visible conversation in each split.
  for (const url of leaves(state.tree)) {
    const tab = tabFor(url);
    if (tab && !tab.group) tab.group = url;
  }
  for (const tab of state.tabs) tab.group ||= tabFor(state.focus)?.group || 'main';
  function rename(old, url, title) {
    const tab = tabFor(old);
    if (tab) Object.assign(tab, {url, title});
    if (old !== url) {
      state.tree = replace(state.tree, old, url);
      if (state.focus === old) state.focus = url;
    }
  }
  if (state.pending && active === '/sessions/' + state.pending.key) {
    rename(state.pending.url, active, bar.dataset.title);
    delete state.pending;
  }
  if (!tabFor(active)) state.tabs.push({url: active, title: bar.dataset.title, group: tabFor(state.focus)?.group || 'main'});
  tabFor(active).title = bar.dataset.title;
  if (state.tree && !leaves(state.tree).includes(active)) {
    state.tree = replace(state.tree, selectedIn(active) || state.focus, active);
  }
  state.focus = active;
  save();
  document.querySelector('#compose').addEventListener('submit', event => {
    if (!event.defaultPrevented && !active.startsWith('/sessions/')) {
      state.pending = {url: active, key: event.target.elements.key.value};
      save();
    }
  });
  function single(url) {
    delete state.tree;
    for (const tab of state.tabs) tab.group = 'main';
    state.focus = url;
    save();
    location.assign(url);
  }
  function focus(url) {
    showMobilePreview = false;
    if (state.focus === url) return;
    state.focus = url;
    save();
    renderTabs();
    syncPreview();position();
  }
  function move(url, target, side) {
    if (url !== previewId && !tabFor(url)) return;
    let tree = state.tree || active;
    if (side === 'center' && url !== previewId) return merge(url, target);
    const next = sibling(url);
    if (url === target) {
      if (!next) return;
      target = next;
    }
    tree = replace(tree, url, url === previewId ? null : next || null);
    if (!leaves(tree).includes(target)) return;
    if (url !== previewId) tabFor(url).group = 'group-' + (state.groupSequence = (state.groupSequence || 0) + 1);
    const before = side === 'left' || side === 'top';
    const branch = {axis: ['left','right'].includes(side) ? 'x' : 'y',
      ratio: 0.5, a: before ? url : target, b: before ? target : url};
    state.tree = replace(tree, target, branch);
    if (url !== previewId) state.focus = url;
    update();
  }
  function merge(url, target, anchor, after = false) {
    const tab = tabFor(url);
    if (!tab || !tabFor(target)) return;
    if (state.tree && !sameGroup(url, target)) {
      state.tree = replace(state.tree, url, sibling(url) || null);
    }
    tab.group = tabFor(target).group;
    if (anchor !== url) {
      state.tabs.splice(state.tabs.indexOf(tab), 1);
      const index = state.tabs.indexOf(tabFor(anchor));
      state.tabs.splice(index < 0 ? state.tabs.length : index + Number(after), 0, tab);
    }
    if (!state.tree) {
      save();
      if (active !== url) return location.assign(url);
    } else {
      state.tree = replace(state.tree, target, url);
      if (typeof state.tree === 'string') return single(url);
    }
    state.focus = url;
    update();
  }
  function open(url) {
    showMobilePreview = false;
    if (!state.tree) return location.assign(url);
    if (!leaves(state.tree).includes(url)) state.tree = replace(state.tree, selectedIn(url) || state.focus, url);
    state.focus = url;
    update();
  }
  function close(url) {
    const index = state.tabs.indexOf(tabFor(url));
    const next = sibling(url);
    state.tabs.splice(index, 1);
    if (state.tree) {
      state.tree = replace(state.tree, url, next || null);
      if (state.tree === previewId) return single(state.tabs[0]?.url || '/');
      if (typeof state.tree === 'string') return single(state.tree);
      if (state.focus === url) state.focus = next || leaves(state.tree).find(value => value !== previewId);
    } else if (url === active) {
      return single(state.tabs[Math.min(index, state.tabs.length - 1)]?.url || '/');
    }
    update();
  }
  function renderTabs() {
    // Keep the sidebar and new-session workspace in sync with the focused pane.
    if (state.tree) {
      for (const link of document.querySelectorAll('.history a')) {
        if (link.pathname === state.focus) link.setAttribute('aria-current', 'page');
        else link.removeAttribute('aria-current');
      }
      const paneForm = frames.get(state.focus)?.lastChild.contentDocument?.querySelector('#compose');
      if (paneForm) {
        const newSession = bar.querySelector('form');
        let storage = newSession.elements.storage;
        if (!storage) {
          storage = document.createElement('input');
          storage.type = 'hidden';storage.name = 'storage';newSession.append(storage);
        }
        storage.value = paneForm.dataset.space;
      }
    }
    paintStrip(strip, state.focus, state.tabs);
    for (const [url, pane] of frames) {
      paintStrip(pane.querySelector('.tab-strip'), url, state.tabs.filter(tab => sameGroup(tab.url, url)));
    }
  }
  function paintStrip(row, selected, tabs) {
    const signature = JSON.stringify([selected, tabs.map(tab => [tab.url, tab.title])]);
    if (row.dataset.rendered === signature) return;
    row.dataset.rendered = signature;
    row.replaceChildren();
    for (const tab of tabs) {
      const item = document.createElement('div');
      item.draggable = true;
      item.dataset.url = tab.url;
      const link = document.createElement('a');
      link.href = tab.url;
      link.draggable = false;
      link.textContent = link.title = tab.title;
      if (tab.url === selected) link.setAttribute('aria-current', 'page');
      link.onclick = event => {
        if (state.tree && !event.ctrlKey && !event.metaKey && !event.shiftKey) {
          event.preventDefault();
          open(tab.url);
        }
      };
      const button = document.createElement('button');
      button.textContent = '×';
      button.title = window.tpText("Close tab: {title}").replace("{title}", tab.title);
      button.onclick = () => close(tab.url);
      item.append(link, button);
      row.append(item);
      item.onkeydown = event => {
        const side = {ArrowLeft:'left', ArrowRight:'right', ArrowUp:'top', ArrowDown:'bottom'}[event.key];
        if (event.altKey && event.shiftKey && side) {
          event.preventDefault();move(tab.url, state.focus, side);
        }
      };
    }
    revealCurrentTab(row);
  }
  function revealCurrentTab(row) {
    const tab = row.querySelector('[aria-current]')?.parentElement;
    if (!tab) return;
    const viewport = row.getBoundingClientRect(), rect = tab.getBoundingClientRect();
    if (rect.right > viewport.right) row.scrollLeft += rect.right - viewport.right;
    else if (rect.left < viewport.left) row.scrollLeft -= viewport.left - rect.left;
  }
  new ResizeObserver(() => revealCurrentTab(strip)).observe(strip);
  function syncPreview() {
    if (!state.tree) return;
    if (preview.parentElement !== desk) desk.append(preview);
    const frame = frames.get(state.focus)?.querySelector('iframe');
    setPreviewSource(frame?.contentWindow || null);
  }
  window.addEventListener('pane-artifacts', event => {
    const frame = frames.get(state.focus)?.querySelector('iframe');
    if (!state.tree || event.detail.source !== frame?.contentWindow) return;
    if (event.detail.preferred) showMobilePreview = true;
    refreshPreviews(event.detail.preferred);
    position();
  });
  previewTitle.ondragstart = event => startDrag(event, previewId);
  new MutationObserver(position).observe(preview,{attributes:true,attributeFilter:['hidden']});
  sideDrop.ondragover = event => { if (dragging === previewId) event.preventDefault(); };
  sideDrop.ondrop = event => {
    if (dragging !== previewId) return;
    event.preventDefault();endDrag();
    state.tree = replace(state.tree, previewId, null);
    if (typeof state.tree === 'string') return single(state.tree);
    update();
  };
  function startDrag(event, url) {
    dragging = url;
    event.dataTransfer.setData('text/plain', url);
    event.dataTransfer.effectAllowed = 'move';
    document.body.classList.add('docking');
    desk.classList.toggle('return-target', url === previewId && leaves(state.tree).includes(previewId));
  }
  function endDrag() {
    dragging = '';
    desk.classList.remove('return-target');
    document.body.classList.remove('docking');
    document.querySelector('[data-insert]')?.removeAttribute('data-insert');
    for (const hint of document.querySelectorAll('.dock-hint')) hint.remove();
  }
  document.addEventListener('dragend', endDrag);
  function bindStrip(row, target) {
    row.ondragstart = event => startDrag(event, event.target.closest('[data-url]').dataset.url);
    function insertion(event) {
      const item = event.target.closest('[data-url]');
      if (!item || item.parentElement !== row) return {};
      const rect = item.getBoundingClientRect();
      return {item, after: event.clientX > rect.left + rect.width / 2};
    }
    row.ondragover = event => {
      if (!tabFor(dragging)) return;
      event.preventDefault();event.stopPropagation();
      const {item, after} = insertion(event);
      row.querySelector('[data-insert]')?.removeAttribute('data-insert');
      if (item) item.dataset.insert = after ? 'after' : 'before';
    };
    row.ondragleave = event => {
      if (!row.contains(event.relatedTarget)) row.querySelector('[data-insert]')?.removeAttribute('data-insert');
    };
    row.ondrop = event => {
      if (!tabFor(dragging)) return;
      event.preventDefault();event.stopPropagation();
      const {item, after} = insertion(event);
      const url = dragging;endDrag();
      merge(url, target(), item?.dataset.url, after);
    };
  }
  bindStrip(strip, () => state.focus);
  function dropZone(element, getTarget) {
    function side(event) {
      const rect = element.getBoundingClientRect();
      const x = (event.clientX - rect.left) / rect.width;
      const y = (event.clientY - rect.top) / rect.height;
      const distances = [x, 1-x, y, 1-y];
      if (dragging !== previewId && Math.min(...distances) > .25) return 'center';
      return ['left','right','top','bottom'][distances.indexOf(Math.min(...distances))];
    }
    element.addEventListener('dragover', event => {
      if (!dragging) return;
      event.preventDefault();
      let hint = element.querySelector('.dock-hint');
      if (!hint) {
        document.querySelector('.dock-hint')?.remove();
        hint = document.createElement('div');hint.className = 'dock-hint';element.append(hint);
      }
      hint.dataset.side = side(event);
    });
    element.addEventListener('dragleave', event => {
      if (!element.contains(event.relatedTarget)) element.querySelector('.dock-hint')?.remove();
    });
    element.addEventListener('drop', event => {
      if (!dragging) return;
      event.preventDefault();
      const url = dragging, destination = side(event);endDrag();move(url, getTarget(), destination);
    });
  }
  dropZone(document.querySelector('#chat-workbench'), () => active);
  function makePane(url) {
    const pane = document.createElement('section');
    pane.className = 'session-pane';pane.dataset.url = url;
    const header = document.createElement('nav');
    header.className = 'group-tabs';
    header.setAttribute('aria-label', window.tpText("Grouped conversation tabs"));
    const row = document.createElement('div');
    row.className = 'tab-strip';
    bindStrip(row, () => pane.dataset.url);
    const add = bar.querySelector('form').cloneNode(true);
    add.onsubmit = () => {
      focus(pane.dataset.url);
      const storage = pane.querySelector('iframe').contentDocument?.querySelector('#compose')?.dataset.space;
      if (storage) {
        if (!add.elements.storage) {
          const input = document.createElement('input');
          input.type = 'hidden';input.name = 'storage';add.append(input);
        }
        add.elements.storage.value = storage;
      } else add.elements.storage?.remove();
    };
    header.append(row, add);
    const frame = document.createElement('iframe');
    frame.src = url;
    frame.onload = () => {
      if (!pane.isConnected) return;
      const doc = frame.contentDocument;
      const tab = doc?.querySelector('.conversation-tabs');
      if (!tab || tab.dataset.owner !== bar.dataset.owner) return;
      const previous = pane.dataset.url;
      const next = tab.dataset.url;
      rename(previous, next, tab.dataset.title);
      frames.delete(previous);frames.set(next, pane);pane.dataset.url = next;
      const activate = () => focus(pane.dataset.url);
      doc.addEventListener('pointerdown', activate, true);
      doc.addEventListener('focusin', activate);
      save();renderTabs();syncPreview();position();
    };
    pane.append(header, frame);dropZone(pane, () => pane.dataset.url);
    frames.set(url, pane);desk.append(pane);
    paintStrip(row, url, state.tabs.filter(tab => sameGroup(tab.url, url)));
    return pane;
  }
  function bounds(element, x, y, w, h) {
    Object.assign(element.style, {left:x+'px', top:y+'px', width:w+'px', height:h+'px'});
  }
  function position() {
    if (!state.tree) return;
    const compact = desk.clientWidth <= 680;
    desk.classList.toggle('compact', compact);
    const used = new Set();
    function place(node, x, y, w, h, path) {
      if (preview.hidden && typeof node !== 'string') {
        if (node.a === previewId) return place(node.b,x,y,w,h,path+'b');
        if (node.b === previewId) return place(node.a,x,y,w,h,path+'a');
      }
      if (node === previewId) {
        bounds(preview,x,y,w,h);
        if (compact) bounds(preview,0,0,desk.clientWidth,desk.clientHeight);
        return;
      }
      if (typeof node === 'string') {
        const pane = frames.get(node) || makePane(node);
        const current = node === state.focus;
        pane.toggleAttribute('data-focused', current);
        pane.hidden = compact && (!current || (showMobilePreview && !preview.hidden));
        pane.lastChild.title = tabFor(node).title;
        if (compact) bounds(pane, 0, 0, desk.clientWidth, desk.clientHeight);
        else bounds(pane, x, y, w, h);
        return;
      }
      const horizontal = node.axis === 'x';
      const size = horizontal ? w : h;
      const gap = Math.min(1, size);
      const length = Math.round((size-gap)*node.ratio);
      used.add(path);
      let handle = handles.get(path);
      if (!handle) {
        handle = document.createElement('div');
        handle.className = 'pane-divider';handle.tabIndex = 0;handle.setAttribute('role','separator');
        handles.set(path, handle);desk.append(handle);
      }
      handle.hidden = compact;
      handle.dataset.axis = node.axis;
      handle.setAttribute('aria-orientation', horizontal ? 'vertical' : 'horizontal');
      handle.setAttribute('aria-label',window.tpText("Split pane size"));
      for (const [attr, value] of Object.entries({min:15,max:85,now:Math.round(node.ratio*100)})) handle.setAttribute('aria-value'+attr,value);
      function resize(ratio) {
        node.ratio = Math.max(.15,Math.min(.85,ratio));
        if (path === 'r' && autoSide) state.sideRatio = node.ratio;
        position();
      }
      handle.onkeydown = event => {
        const delta = horizontal ? {ArrowLeft:-.05,ArrowRight:.05} : {ArrowUp:-.05,ArrowDown:.05};
        if (!(event.key in delta)) return;
        event.preventDefault();resize(node.ratio + delta[event.key]);save();
      };
      handle.onpointerdown = event => {
        if (event.button !== 0) return;
        handle.setPointerCapture(event.pointerId);
        const start = horizontal ? event.clientX : event.clientY;
        const initial = node.ratio;
        document.body.classList.add('sizing-panes');
        handle.onpointermove = e => resize(initial + ((horizontal ? e.clientX : e.clientY)-start)/Math.max(1,size-gap));
        handle.onlostpointercapture = () => {
          handle.onpointermove = null;document.body.classList.remove('sizing-panes');save();
        };
      };
      if (horizontal) {
        bounds(handle,x+length-3,y,7,h);
        place(node.a,x,y,length,h,path+'a');place(node.b,x+length+gap,y,w-length-gap,h,path+'b');
      } else {
        bounds(handle,x,y+length-3,w,7);
        place(node.a,x,y,w,length,path+'a');place(node.b,x,y+length+gap,w,h-length-gap,path+'b');
      }
    }
    const autoSide = !preview.hidden && !leaves(state.tree).includes(previewId);
    const layout = autoSide ? {axis:'x', ratio:state.sideRatio || .7, a:state.tree, b:previewId} : state.tree;
    desk.classList.toggle('mobile-preview', showMobilePreview && !preview.hidden);
    place(layout,0,0,desk.clientWidth,desk.clientHeight,'r');
    for (const [path, handle] of handles) if (!used.has(path)) {handle.remove();handles.delete(path);}
    const visible = leaves(state.tree);
    for (const [url, pane] of frames) if (!visible.includes(url)) {pane.remove();frames.delete(url);}
  }
  function update() {
    save();renderTabs();
    document.body.classList.toggle('split-host', Boolean(state.tree));
    desk.hidden = !state.tree;
    if (state.tree) {position();syncPreview();position();}
  }
  new ResizeObserver(position).observe(desk);

  update();
  window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });
})();
