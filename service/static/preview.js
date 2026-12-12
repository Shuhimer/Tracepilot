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
const knownArtifacts=new Map();
function artifactKey(button) {return button.dataset.turn+'/'+button.dataset.path;}
let previewSource = window;
function setPreviewSource(source) {
  if (previewSource !== source) {
    previewSource = source;
    generation++; selected=''; loaded=''; newestRun=''; dismissed=false;
    content.replaceChildren();
  }
  refreshPreviews();
}
function previewItems(){
  if (previewSource !== window) return previewSource?.previewItems?.() || [];
  for(const turn of document.querySelectorAll('#turns .turn')){
    const items=[...turn.querySelectorAll('.artifact-links button')].sort((a,b)=>Number(a.dataset.previewOrder)-Number(b.dataset.previewOrder));
    for(const b of items) b.dataset.turn=turn.id;
    if(items.length) knownArtifacts.set(turn.id,{order:turn.dataset.created+turn.id,items:items.map(b=>b.cloneNode(true))});
    else knownArtifacts.delete(turn.id);
  }
  return [...knownArtifacts.values()].sort((a,b)=>a.order.localeCompare(b.order)).flatMap(record=>record.items);
}
function closePreview() {
  dismissed=true;
  mobileView('chat');
  panel.hidden=true;
  generation++;
  loaded='';
  const trigger=document.querySelector('.artifact-links button[aria-pressed=true]');
  trigger?.setAttribute('aria-pressed','false');
  trigger?.focus();
}
function previewFailed(ticket) {
  if (ticket!==generation) return;
  loaded='';
  const retry=document.createElement('button');
  retry.type='button';
  retry.textContent=window.tpText("Try again");
  retry.onclick=()=>refreshPreviews();
  content.replaceChildren(window.tpText("Could not load the preview. "),retry);
}
async function refreshPreviews(preferred) {
  if (window !== parent) {
    parent.dispatchEvent(new CustomEvent('pane-artifacts', {detail: {source: window, preferred}}));
    return;
  }
  const items=previewItems();
  mobileViews.hidden=!items.length;
  if (!items.length) {panel.hidden=true;selected='';loaded='';generation++;return;}
  const lastRun=items.at(-1).dataset.turn;
  if (newestRun!==lastRun) {newestRun=lastRun;selected='';dismissed=false;}
  const item=preferred || items.find(b=>artifactKey(b)===selected) || items.find(b=>b.dataset.turn===lastRun);
  if (preferred) dismissed=false;
  selected=artifactKey(item);
  for (const b of document.querySelectorAll('.artifact-links button')) b.setAttribute('aria-pressed',String(artifactKey(b)===selected && !dismissed));
  if (dismissed) return;
  panel.hidden=false;
  picker.hidden=items.length===1 && item.dataset.kind==='report';
  picker.replaceChildren(...items.map(b=>new Option((b.dataset.kind || '').toUpperCase() + ' · ' + b.textContent,artifactKey(b),false,b===item)));
  if (item.dataset.url===loaded) return;
  const ticket=++generation;
  loaded=item.dataset.url;
  if (item.dataset.kind==='image') {
    const img=new Image();img.alt=item.textContent;img.onerror=()=>previewFailed(ticket);img.src=loaded;
    content.replaceChildren(img);
  } else {
    content.textContent=window.tpText("Loading…");
    try {
      const r=await fetch(loaded);
      if (!r.ok) throw Error();
      const html=await r.text();
      if (ticket!==generation) return;
      content.innerHTML=html;
      if(item.dataset.kind==='report') {
        prepareReports(content);
        enableReportFeedback();
      }
    } catch {
      previewFailed(ticket);
    }
  }
}
document.querySelector('#turns').addEventListener('click',e=>{
  const b=e.target.closest('.artifact-links button');
  if (b) {refreshPreviews(b);if (window === parent) mobileView('preview');}
});
picker.onchange=()=>refreshPreviews(previewItems().find(b=>artifactKey(b)===picker.value));
document.querySelector('#close-preview').onclick=closePreview;
document.addEventListener('DOMContentLoaded',()=>refreshPreviews());

const workbench=document.querySelector('#chat-workbench');
const placement=document.querySelector('#placement');
const panelWidth=document.querySelector('#panel-width');
const divider=document.querySelector('#preview-divider');
const layoutKey='tracepilot.layout.'+workbench.dataset.owner;
try {
  const saved=JSON.parse(localStorage.getItem(layoutKey));
  if (['right','left','below'].includes(saved?.placement)) placement.value=saved.placement;
  if (Number.isInteger(saved?.width) && saved.width>=35 && saved.width<=65) panelWidth.value=saved.width;
} catch {}
panelWidth.addEventListener('input',applyLayout);
function applyLayout() {
  workbench.style.setProperty('--preview-share',panelWidth.value+'fr');
  workbench.style.setProperty('--chat-share',(100-Number(panelWidth.value))+'fr');
  divider.setAttribute('aria-valuenow',panelWidth.value);
  divider.setAttribute('aria-valuetext',panelWidth.value+'%');
  panelWidth.nextElementSibling.value=panelWidth.value+'%';
  panelWidth.disabled=placement.value==='below';
  workbench.dataset.placement=placement.value;
  try {localStorage.setItem(layoutKey,JSON.stringify({placement:placement.value,width:Number(panelWidth.value)}));} catch {}
}
placement.addEventListener('change',applyLayout);
applyLayout();

// Use the same range and saved preference for both width controls.
function resizePreview(percent) {
  const width=Math.round(Math.max(Number(panelWidth.min),Math.min(Number(panelWidth.max),percent)));
  if (width===Number(panelWidth.value)) return;
  panelWidth.value=width;
  applyLayout();
}
let drag;
divider.addEventListener('pointerdown',event=>{
  if (event.button!==0 || drag) return;
  const available=workbench.clientWidth-divider.offsetWidth;
  if (available<=0) return;
  drag={id:event.pointerId,x:event.clientX,width:Number(panelWidth.value),available};
  divider.setPointerCapture(event.pointerId);
  divider.focus({preventScroll:true});
});
divider.addEventListener('pointermove',event=>{
  if (drag?.id!==event.pointerId || !divider.offsetWidth) return;
  const direction=placement.value==='left'?1:-1;
  resizePreview(drag.width+direction*(event.clientX-drag.x)*100/drag.available);
});
divider.addEventListener('lostpointercapture',()=>{drag=null;});
divider.addEventListener('keydown',event=>{
  const direction=placement.value==='left'?1:-1;
  const width=Number(panelWidth.value);
  switch (event.key) {
    case 'ArrowLeft': resizePreview(width-direction); break;
    case 'ArrowRight': resizePreview(width+direction); break;
    case 'Home': resizePreview(Number(panelWidth.min)); break;
    case 'End': resizePreview(Number(panelWidth.max)); break;
    default: return;
  }
  event.preventDefault();
});

document.querySelector('#reset-layout').addEventListener('click',()=>{
  placement.value='right';
  panelWidth.value='50';
  applyLayout();
});

panel.addEventListener('keydown',event=>{
  if (event.key!=='Escape' || event.defaultPrevented) return;
  const settings=document.querySelector('#layout-settings');
  if (settings.open && settings.contains(event.target)) {
    settings.open=false;
    settings.querySelector('summary').focus();
  } else closePreview();
});

function addReportContext(detail) {
  const input=previewSource?.document.querySelector('#compose textarea');
  if (!input) return;
  const title=content.querySelector('h2')?.textContent || picker.selectedOptions[0]?.textContent;
  const note='['+title+' · '+detail+'] ';
  const separator=input.value?'\n':'';
  if (input.value.length+separator.length+note.length>input.maxLength) {
    content.querySelector('.feedback-status').textContent=window.tpText("Message length limit reached. Shorten the content and try again.");
    return;
  }
  input.value+=separator+note;
  input.dispatchEvent(new Event('input',{bubbles:true}));
  mobileView('chat');
  input.focus();
  input.setSelectionRange(input.value.length,input.value.length);
}
function enableReportFeedback() {
  const table=content.querySelector('table');
  if (!table) return;
  const status=document.createElement('p');
  status.className='feedback-status';
  status.setAttribute('role','status');
  table.parentElement.before(status);
  const columns=[...table.tHead.rows[0].cells].map(cell=>cell.textContent);
  const header=document.createElement('th');
  header.textContent=window.tpText("Conversation");
  table.tHead.rows[0].append(header);
  for (const row of table.tBodies[0].rows) {
    const button=document.createElement('button');
    button.type='button';
    button.textContent=window.tpText("Quote row");
    const detail=[...row.cells].map((cell,i)=>columns[i]+' '+cell.textContent).join(', ');
    button.setAttribute('aria-label',window.tpText("Quote row {row}").replace("{row}", row.cells[0].textContent));
    button.onclick=()=>addReportContext(detail);
    const action=row.insertCell();
    action.className='row-action';
    action.append(button);
  }
}

content.addEventListener('report-point',event=>addReportContext(window.tpText("Chart · ")+event.detail));
