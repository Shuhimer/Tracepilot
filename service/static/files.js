const rows = [...document.querySelectorAll('tr[data-open]')];
const byId = id => document.getElementById(id);
// Administrators who are not members only get Open and Delete.
const canChange = Boolean(byId('rename'));
function bind(id,handler) {const button=byId(id); if (button) button.onclick=handler;}
const preview = byId('preview');
const edit = byId('edit');
const editor = edit.querySelector('form');
let selected;
function select(row) {
  if (selected) selected.removeAttribute('aria-selected');
  selected = row;
  const discuss=byId('discuss-file');
  if (discuss) {
    discuss.disabled=!row.dataset.path;
    discuss.form.elements.reference.value=row.dataset.path || '';
  }
  row.setAttribute('aria-selected','true');
  document.querySelector('.file-status').textContent=row.dataset.name+' · '+window.tpText('Selected');
  row.querySelector('a').focus();
  for (const id of ['open','rename','delete','copy','cut']) {const button=byId(id); if (button) button.disabled = false;}
}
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
  row.addEventListener('click',e=>{e.preventDefault();select(row);});
  row.addEventListener('dblclick',()=>openRow(row));
  row.addEventListener('keydown',e=>{
    if (e.altKey || e.ctrlKey || e.metaKey) return;
    if (!['Enter','ArrowDown','ArrowUp','F2','Delete',' '].includes(e.key)) return;
    e.preventDefault();
    select(row);
    if(e.key==='Enter') openRow(row);
    if(e.key==='ArrowDown') select(rows[Math.min(index+1,rows.length-1)]);
    if(e.key==='ArrowUp') select(rows[Math.max(index-1,0)]);
    if(e.key==='F2' && canChange) manage('rename');
    if(e.key==='Delete') manage('delete');
  });
}
for (const id of ['mkdir','rename','delete']) bind(id,()=>manage(id));
bind('open',()=>openRow(selected));
bind('back',()=>history.back());
bind('forward',()=>history.forward());
preview.querySelector('button').onclick=()=>preview.close();
edit.querySelector('[type=button]').onclick=()=>edit.close();
const pane=document.querySelector('.files');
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
  if (selected && ['c','x'].includes(key)) {event.preventDefault();remember(key==='c'?'copy':'move');}
});
const menu=byId('context-menu');
function showMenu(row,x,y) {
  select(row);
  menu.showPopover();
  menu.style.left=Math.max(0,Math.min(x,innerWidth-menu.offsetWidth))+'px';
  menu.style.top=Math.max(0,Math.min(y,innerHeight-menu.offsetHeight))+'px';
  menu.querySelector('button').focus();
}
for (const row of rows) {
  row.addEventListener('contextmenu',event=>{
    event.preventDefault();
    const bounds=row.getBoundingClientRect();
    showMenu(row,event.clientX || bounds.left,event.clientY || bounds.bottom);
  });
}
menu.addEventListener('click',event=>{
  if (!event.target.dataset.action) return;
  menu.hidePopover();
  byId(event.target.dataset.action).click();
});

const requestedName=new URLSearchParams(location.search).get('select');
const requestedRow=rows.find(row=>row.dataset.name===requestedName);
if(requestedRow) select(requestedRow);
