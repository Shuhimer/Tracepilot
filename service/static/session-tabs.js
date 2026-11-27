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
  sideDrop.textContent = '오른쪽 사이드바';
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
  if (!tabFor(active)) state.tabs.push({url: active, title: bar.dataset.title});
  tabFor(active).title = bar.dataset.title;
  if (state.tree && !leaves(state.tree).includes(active)) {
    state.tree = replace(state.tree, state.focus, active);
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
    let base = state.tree || active;
    if (url === target) {
      if (state.tree || url === previewId) return;
      const other = state.tabs.find(tab => tab.url !== url);
      if (!other) return;
      base = target = other.url;
    }
    let tree = replace(base, url, null);
    if (!leaves(tree).includes(target)) return;
    const before = side === 'left' || side === 'top';
    const branch = {axis: ['left','right'].includes(side) ? 'x' : 'y',
      ratio: 0.5, a: before ? url : target, b: before ? target : url};
    state.tree = replace(tree, target, branch);
    if (url !== previewId) state.focus = url;
    update();
  }
  function open(url) {
    showMobilePreview = false;
    if (!state.tree) return location.assign(url);
    if (!leaves(state.tree).includes(url)) state.tree = replace(state.tree, state.focus, url);
    state.focus = url;
    update();
  }
  function close(url) {
    const index = state.tabs.indexOf(tabFor(url));
    state.tabs.splice(index, 1);
    if (state.tree) {
      state.tree = replace(state.tree, url, null);
      if (state.tree === previewId) return single(state.tabs[0]?.url || '/');
      if (typeof state.tree === 'string') return single(state.tree);
      if (state.focus === url) state.focus = leaves(state.tree).find(value => value !== previewId);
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
    strip.replaceChildren();
    for (const tab of state.tabs) {
      const item = document.createElement('div');
      item.draggable = true;
      item.dataset.url = tab.url;
      const link = document.createElement('a');
      link.href = tab.url;
      link.draggable = false;
      link.textContent = link.title = tab.title;
      if (tab.url === state.focus) link.setAttribute('aria-current', 'page');
      link.onclick = event => {
        if (state.tree && !event.ctrlKey && !event.metaKey && !event.shiftKey) {
          event.preventDefault();
          open(tab.url);
        }
      };
      const button = document.createElement('button');
      button.textContent = '×';
      button.title = tab.title + ' 탭 닫기';
      button.onclick = () => close(tab.url);
      item.append(link, button);
      strip.append(item);
      item.onkeydown = event => {
        const side = {ArrowLeft:'left', ArrowRight:'right', ArrowUp:'top', ArrowDown:'bottom'}[event.key];
        if (event.altKey && event.shiftKey && side) {
          event.preventDefault();move(tab.url, state.focus, side);
        }
      };
    }
    revealCurrentTab();
  }
  function revealCurrentTab() {
    const tab = strip.querySelector('[aria-current]')?.parentElement;
    if (!tab) return;
    const viewport = strip.getBoundingClientRect(), rect = tab.getBoundingClientRect();
    if (rect.right > viewport.right) strip.scrollLeft += rect.right - viewport.right;
    else if (rect.left < viewport.left) strip.scrollLeft -= viewport.left - rect.left;
  }
  new ResizeObserver(revealCurrentTab).observe(strip);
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
    for (const hint of document.querySelectorAll('.dock-hint')) hint.remove();
  }
  const heading = document.querySelector('.chat-heading h1');
  heading.draggable = true;
  heading.ondragstart = event => startDrag(event, active);
  document.addEventListener('dragend', endDrag);
  strip.ondragstart = event => startDrag(event, event.target.closest('[data-url]').dataset.url);
  strip.ondragover = event => { if (dragging) event.preventDefault(); };
  strip.ondrop = event => {
    if (!tabFor(dragging)) return;
    event.preventDefault();
    const target = event.target.closest('[data-url]');
    if (target && target.dataset.url !== dragging) {
      const tab = tabFor(dragging);
      state.tabs.splice(state.tabs.indexOf(tab), 1);
      const after = event.clientX > target.getBoundingClientRect().left + target.offsetWidth / 2;
      state.tabs.splice(state.tabs.indexOf(tabFor(target.dataset.url)) + Number(after), 0, tab);
    }
    endDrag();save();renderTabs();
  };
  function dropZone(element, getTarget) {
    function side(event) {
      const rect = element.getBoundingClientRect();
      const x = (event.clientX - rect.left) / rect.width;
      const y = (event.clientY - rect.top) / rect.height;
      const distances = [x, 1-x, y, 1-y];
      return ['left','right','top','bottom'][distances.indexOf(Math.min(...distances))];
    }
    element.addEventListener('dragover', event => {
      if (!dragging || (dragging === getTarget() && state.tree)) return;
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
      const url = dragging;endDrag();move(url, getTarget(), side(event));
    });
  }
  dropZone(document.querySelector('#chat-workbench'), () => active);
  function makePane(url) {
    const pane = document.createElement('section');
    pane.className = 'session-pane';pane.dataset.url = url;
    const caption = document.createElement('button');
    caption.className = 'pane-caption';caption.draggable = true;
    caption.onclick = () => focus(pane.dataset.url);
    caption.ondragstart = event => startDrag(event, pane.dataset.url);
    const frame = document.createElement('iframe');
    frame.src = url;
    frame.onload = () => {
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
    pane.append(caption, frame);dropZone(pane, () => pane.dataset.url);
    frames.set(url, pane);desk.append(pane);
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
        pane.firstChild.textContent = pane.lastChild.title = tabFor(node).title;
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
      handle.setAttribute('aria-label','분할 창 크기');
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
