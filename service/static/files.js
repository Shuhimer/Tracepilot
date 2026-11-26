const rows = [...document.querySelectorAll('tr[data-open]')];
const byId = id => document.getElementById(id);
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
  row.querySelector('a').focus();
  for (const id of ['open','rename','delete','copy','cut']) byId(id).disabled = false;
}
function openRow(row) {
  if (!row.dataset.image) {location.assign(row.dataset.open); return;}
  preview.querySelector('h2').textContent=row.dataset.name;
  const img=preview.querySelector('img');
  preview.querySelector('[role=status]').textContent='';
  img.onerror=()=>{preview.querySelector('[role=status]').textContent='미리보기를 열 수 없습니다.';};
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
  edit.querySelector('p').textContent=action==='delete' ? selected.dataset.name+' 항목과 그 안의 내용을 삭제합니다.' : '';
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
    if(e.key==='F2') manage('rename');
    if(e.key==='Delete') manage('delete');
  });
}
for (const id of ['mkdir','rename','delete']) byId(id).onclick=()=>manage(id);
byId('open').onclick=()=>openRow(selected);
byId('back').onclick=()=>history.back();
byId('forward').onclick=()=>history.forward();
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
  pane.querySelector('.file-status').textContent=selected.dataset.name+' · '+(action==='copy'?'복사할 항목':'이동할 항목');
}
function paste() {
  const item=clipboard();
  if (!item) return;
  editor.elements.action.value=item.action;
  editor.elements.source.value=item.source;
  editor.submit();
}
byId('copy').onclick=()=>remember('copy');
byId('cut').onclick=()=>remember('move');
byId('paste').disabled=!clipboard();
byId('paste').onclick=paste;
document.addEventListener('keydown',event=>{
  if (!(event.ctrlKey || event.metaKey) || event.target.closest('input, textarea, select, dialog') || window.getSelection().toString()) return;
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
const uploadInput=document.querySelector('input[type=file]');
pane.addEventListener('dragover',event=>{
  if (event.dataTransfer.types.includes('Files')) {event.preventDefault();event.dataTransfer.dropEffect='copy';}
});
pane.addEventListener('drop',event=>{
  event.preventDefault();
  if (!event.dataTransfer.files.length) return;
  uploadInput.files=event.dataTransfer.files;
  pane.querySelector('.file-status').textContent=uploadInput.files.length+'개 파일 선택됨 · 업로드를 눌러 저장하세요.';
  uploadInput.form.querySelector('button').focus();
});
