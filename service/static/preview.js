const panel=document.querySelector('#artifact-panel');
const picker=document.querySelector('#artifact-picker');
const content=document.querySelector('#artifact-content');
const mobileViews=document.querySelector('#mobile-views');
let selected='', loaded='', dismissed=false, generation=0, newestRun='';
function mobileView(view) {
  document.querySelector('#chat-workbench').dataset.view=view;
  for (const button of mobileViews.querySelectorAll('button')) {
    button.setAttribute('aria-pressed',String(button.dataset.view===view));
  }
}
mobileViews.addEventListener('click',event=>{
  if (!event.target.dataset.view) return;
  if (event.target.dataset.view==='preview') {dismissed=false;refreshPreviews();}
  mobileView(event.target.dataset.view);
});
function artifactKey(button) {return button.closest('.turn').id+'/'+button.dataset.path;}
function closePreview() {
  dismissed=true;
  mobileView('chat');
  panel.hidden=true;
  generation++;
  loaded='';
  document.querySelector('.artifact-links button[aria-pressed=true]')?.focus();
}
async function refreshPreviews(preferred) {
  const items=[...document.querySelectorAll('.artifact-links button')];
  mobileViews.hidden=!items.length;
  if (!items.length) {panel.hidden=true;selected='';loaded='';generation++;return;}
  const lastRun=items.at(-1).closest('.turn');
  if (newestRun!==lastRun.id) {newestRun=lastRun.id;selected='';dismissed=false;}
  const item=preferred || items.find(b=>artifactKey(b)===selected) || lastRun.querySelector('.artifact-links button');
  if (preferred) dismissed=false;
  selected=artifactKey(item);
  for (const b of items) b.setAttribute('aria-pressed',String(b===item && !dismissed));
  if (dismissed) return;
  panel.hidden=false;
  picker.replaceChildren(...items.map(b=>new Option(b.textContent,artifactKey(b),false,b===item)));
  if (item.dataset.url===loaded) return;
  const ticket=++generation;
  loaded=item.dataset.url;
  if (item.dataset.kind==='image') {
    const img=new Image();img.alt=item.textContent;img.src=loaded;
    content.replaceChildren(img);
  } else {
    content.textContent='불러오는 중…';
    try {
      const r=await fetch(loaded);
      if (!r.ok) throw Error();
      const html=await r.text();
      if (ticket!==generation) return;
      content.innerHTML=html;
      if(item.dataset.kind==='report') prepareReports(content);
    } catch {
      if(ticket===generation){content.textContent='미리보기를 불러올 수 없습니다.';loaded='';}
    }
  }
}
document.querySelector('#turns').addEventListener('click',e=>{
  const b=e.target.closest('.artifact-links button');
  if (b) {refreshPreviews(b);mobileView('preview');}
});
picker.onchange=()=>refreshPreviews([...document.querySelectorAll('.artifact-links button')].find(b=>artifactKey(b)===picker.value));
document.querySelector('#close-preview').onclick=closePreview;
document.addEventListener('DOMContentLoaded',()=>refreshPreviews());
