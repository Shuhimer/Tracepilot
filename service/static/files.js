const rows = [...document.querySelectorAll('tr[data-open]')];
const byId = id => document.getElementById(id);
const canChange = Boolean(byId('rename'));
function bind(id,handler) {const button=byId(id); if (button) button.onclick=handler;}
const preview = byId('preview');
const edit = byId('edit');
const editor = edit?.querySelector('form');
const pane = document.querySelector('.files');
const statusLine = pane.querySelector('.file-status');
const defaultStatus = statusLine.textContent;
const menu = byId('context-menu');
const selectAll = byId('select-all');
const selection = new Set();
let selected; // Only a single row can be opened or edited.
let anchor;

function updateSelection() {
  const count = selection.size;
  selected = count === 1 ? selection.values().next().value : null;
  selectAll.checked = count > 0 && count === rows.length;
  selectAll.indeterminate = count > 0 && count < rows.length;
  const discuss = byId('discuss-file');
  if (discuss) {
    discuss.disabled = !selected?.dataset.path;
    discuss.form.elements.reference.value = selected?.dataset.path || '';
  }
  for (const id of ['open','rename','delete','copy','cut']) {
    const button = byId(id);
    // Files that come from the connected Git repository change through a proposal.
    if (button) button.disabled = !selected || (id !== 'open' && 'mounted' in selected.dataset);
  }
  const download = byId('download');
  download.disabled = !count;
  download.textContent = window.tpText(count && !selected?.dataset.path ? 'Download ZIP' : 'Download');
  statusLine.textContent = selected ? selected.dataset.name+' · '+window.tpText('Selected')
    : count ? window.tpText('{count} selected').replace('{count}',count) : defaultStatus;
}
function mark(row, checked) {
  if (checked) selection.add(row);
  else selection.delete(row);
  row.querySelector('.file-select').checked = checked;
  row.setAttribute('aria-selected', String(checked));
}
function clearSelection() {
  for (const row of selection) mark(row,false);
}
function select(row, {extend=false, toggle=false, focus=true}={}) {
  if (!toggle) clearSelection();
  if (extend && anchor) {
    const start = anchor.sectionRowIndex, end = row.sectionRowIndex;
    for (let i=Math.min(start,end); i<=Math.max(start,end); i++) mark(rows[i],true);
  } else {
    mark(row,!selection.has(row));
    anchor = row;
  }
  updateSelection();
  if (focus) row.querySelector('a').focus();
}
function selectVisible(checked) {
  for (const row of rows) mark(row,checked);
  anchor = checked ? rows[0] : null;
  updateSelection();
}
selectAll.onchange = () => selectVisible(selectAll.checked);
bind('download', () => {
  if (selected?.dataset.path) location.assign(selected.dataset.open);
  else if (selection.size) byId('download-form').requestSubmit();
});
function openRow(row) {
  if (!row.dataset.image) {location.assign(row.dataset.open); return;}
  preview.querySelector('h2').textContent=row.dataset.name;
  const img=preview.querySelector('img');
  preview.querySelector('[role=status]').textContent='';
  img.onerror=()=>{preview.querySelector('[role=status]').textContent=window.tpText("Could not open the preview.");};
  img.alt=row.dataset.name;
  img.src=row.dataset.image;
  preview.querySelector('a').href=row.dataset.open;
  preview.showModal();
}
function manage(action) {
  editor.elements.action.value=action;
  editor.elements.source.value=selected?.dataset.name || '';
  editor.elements.name.value=action==='rename' ? selected.dataset.name : '';
  editor.elements.name.disabled=action==='delete';
  editor.elements.name.closest('label').hidden=action==='delete';
  edit.querySelector('h2').textContent=byId(action).textContent;
  edit.querySelector('p').textContent=action==='delete' ? selected.dataset.name+window.tpText(" and its contents will be deleted.") : '';
  edit.showModal();
  if (action!=='delete') editor.elements.name.select();
}
for (const [index,row] of rows.entries()) {
  row.addEventListener('click',e=>{
    const checkbox = e.target.closest('.file-check');
    if (!checkbox) e.preventDefault();
    select(row, {extend:e.shiftKey, toggle:e.ctrlKey || e.metaKey || (checkbox && !e.shiftKey), focus:!checkbox});
  });
  row.addEventListener('dblclick',e=>{
    if (!e.target.closest('.file-check') && !e.shiftKey && !e.ctrlKey && !e.metaKey) openRow(row);
  });
  row.addEventListener('keydown',e=>{
    if (e.altKey || e.ctrlKey || e.metaKey) return;
    if (e.key==='ContextMenu' || (e.shiftKey && e.key==='F10')) {
      e.preventDefault();
      const bounds=row.getBoundingClientRect();
      showMenu(row,bounds.left,bounds.bottom);
      return;
    }
    if (!['Enter','ArrowDown','ArrowUp','F2','Delete',' '].includes(e.key)) return;
    e.preventDefault();
    if (e.key===' ') select(row,{toggle:!e.shiftKey,extend:e.shiftKey,focus:false});
    else if (e.key==='ArrowDown' || e.key==='ArrowUp') {
      const next = index + (e.key==='ArrowDown' ? 1 : -1);
      select(rows[Math.min(Math.max(next,0),rows.length-1)],{extend:e.shiftKey});
    } else if (selection.size <= 1) {
      select(row);
      if (e.key==='Enter') openRow(row);
      if (e.key==='F2' && canChange && !byId('rename').disabled) manage('rename');
      if (e.key==='Delete' && byId('delete') && !byId('delete').disabled) manage('delete');
    }
  });
}
pane.addEventListener('keydown',e=>{
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase()==='a') {
    e.preventDefault();
    selectVisible(true);
  } else if (e.key==='Escape' && !menu.matches(':popover-open')) {
    selectVisible(false);
  }
});
for (const id of ['mkdir','rename','delete']) bind(id,()=>manage(id));
bind('open',()=>openRow(selected));
bind('back',()=>history.back());
bind('forward',()=>history.forward());
preview.querySelector('button').onclick=()=>preview.close();
if (edit) edit.querySelector('[type=button]').onclick=()=>edit.close();
const clipboardKey='workspace.clip.'+pane.dataset.store;
function clipboard() {
  try {return JSON.parse(sessionStorage.getItem(clipboardKey));} catch {return null;}
}
function remember(action) {
  const source=[pane.dataset.folder,selected.dataset.name].filter(Boolean).join('/');
  sessionStorage.setItem(clipboardKey,JSON.stringify({action,source}));
  byId('paste').disabled=false;
  pane.querySelector('.file-status').textContent=selected.dataset.name+' · '+(action==='copy'?window.tpText("Ready to copy"):window.tpText("Ready to move"));
}
function paste() {
  const item=clipboard();
  if (!item) return;
  editor.elements.action.value=item.action;
  editor.elements.source.value=item.source;
  editor.submit();
}
bind('copy',()=>remember('copy'));
bind('cut',()=>remember('move'));
if (canChange) {byId('paste').disabled=!clipboard(); bind('paste',paste);}
document.addEventListener('keydown',event=>{
  if (!canChange || !(event.ctrlKey || event.metaKey) || event.target.closest('input, textarea, select, dialog') || window.getSelection().toString()) return;
  const key=event.key.toLowerCase();
  if (key==='v' && clipboard()) {event.preventDefault();paste();}
  if (selected && !byId('copy').disabled && ['c','x'].includes(key)) {event.preventDefault();remember(key==='c'?'copy':'move');}
});
function showMenu(row,x,y) {
  if (!selection.has(row)) select(row);
  else row.querySelector('a').focus({preventScroll:true});
  for (const button of menu.querySelectorAll('button')) {
    const action = byId(button.dataset.action);
    button.hidden = action.disabled;
    button.textContent = action.textContent;
  }
  menu.showPopover();
  menu.style.left=Math.max(0,Math.min(x,innerWidth-menu.offsetWidth))+'px';
  menu.style.top=Math.max(0,Math.min(y,innerHeight-menu.offsetHeight))+'px';
  menu.querySelector('button:not([hidden])').focus();
}
for (const row of rows) {
  row.addEventListener('contextmenu',event=>{
    event.preventDefault();
    const bounds=row.getBoundingClientRect();
    showMenu(row,event.clientX || bounds.left,event.clientY || bounds.bottom);
  });
}
menu.addEventListener('keydown',e=>{
  if (!['ArrowDown','ArrowUp'].includes(e.key)) return;
  e.preventDefault();
  const buttons=[...menu.querySelectorAll('button:not([hidden])')];
  const next=buttons.indexOf(document.activeElement)+(e.key==='ArrowDown' ? 1 : -1);
  buttons[(next+buttons.length)%buttons.length].focus();
});
menu.addEventListener('click',event=>{
  if (!event.target.dataset.action) return;
  menu.hidePopover();
  byId(event.target.dataset.action).click();
});

const requestedName=new URLSearchParams(location.search).get('select');
const requestedRow=rows.find(row=>row.dataset.name===requestedName);
if (requestedRow) select(requestedRow);
else updateSelection();
window.addEventListener('pageshow',()=>{
  // Browser history may restore checkbox state separately from the JS heap.
  for (const row of rows) row.querySelector('.file-select').checked=selection.has(row);
  updateSelection();
});
