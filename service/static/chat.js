const turns = document.querySelector('#turns');
const form = document.querySelector('#compose');
const message = form.elements.prompt;
if (!CSS.supports('field-sizing', 'content')) {
  // scrollHeight includes padding, but excludes the two one-pixel borders.
  const fitMessage = () => {
    message.style.height = 'auto';
    message.style.height = (message.scrollHeight + 2) + 'px';
  };
  message.addEventListener('input', fitMessage);
  window.addEventListener('resize', fitMessage);
  window.addEventListener('pageshow', fitMessage);
  fitMessage();
}
message.addEventListener('keydown', event => {
  if (event.key !== 'Enter' || event.isComposing || event.keyCode === 229) return;
  if (event.ctrlKey || event.metaKey || event.shiftKey) return;
  event.preventDefault();
  if (event.altKey) {
    // Use the browser's editing operation so the line break can be undone.
    if (!document.execCommand('insertLineBreak') &&
        message.value.length - (message.selectionEnd - message.selectionStart) < message.maxLength) {
      message.setRangeText('\n', message.selectionStart, message.selectionEnd, 'end');
      message.dispatchEvent(new Event('input', {bubbles: true}));
    }
  } else if (!event.repeat) {
    form.requestSubmit();
  }
});
const executionMode=form.elements.execution_mode;
function syncExecutionMode(){
  const planning=executionMode.value==='plan', reviewing=executionMode.value==='review';
  document.querySelector('#mode-hint').hidden=(!planning && !reviewing) || executionMode.disabled;
  document.querySelector('#plan-hint').hidden=!planning;
  document.querySelector('#review-hint').hidden=!reviewing;
  if(!reviewing || executionMode.disabled) form.elements.allow_connections.checked=false;
  form.elements.allow_connections.disabled=!reviewing || executionMode.disabled;
}
executionMode.addEventListener('change',syncExecutionMode);
turns.addEventListener('click', event=>{
  if(!event.target.closest('.revise-plan') || executionMode.disabled) return;
  executionMode.value='plan';
  syncExecutionMode();
  message.focus();
});
const liveMode=document.querySelector('#live-mode');
const liveSendStatus=document.querySelector('#live-send-status');
const liveHint=document.querySelector('#live-hint');
let sendingLive=false, liveTarget=null, lastDelivery=null;
const liveKeys=new Map();
function liveRun(){return [...turns.querySelectorAll('.turn[data-state="running"][data-live-ready="1"]')].at(-1);}
function syncLiveMode(){
  const active = liveRun();
  const available = Boolean(active);
  if(active && liveTarget !== active.id){
    liveTarget=active.id;
    liveMode.value='steer';
    lastDelivery=null;
    liveSendStatus.textContent='';
  }
  if(lastDelivery){
    const input = [...turns.querySelectorAll('.live-input-status')].find(node=>node.dataset.liveId===lastDelivery);
    if(input && input.dataset.delivery!=='pending'){
      liveSendStatus.textContent=({accepted:window.tpText('Accepted'),rejected:window.tpText('Rejected'),
        undelivered:window.tpText('Not delivered')})[input.dataset.delivery] || '';
      lastDelivery=null;
    }else if(!active){
      liveSendStatus.textContent='';
      lastDelivery=null;
    }
  }
  if (!available && !liveMode.hidden) {
    if (document.activeElement === liveMode) message.focus();
  }
  executionMode.disabled=available;
  executionMode.hidden=available;
  syncExecutionMode();
  liveMode.hidden = !available;
  liveHint.hidden = !available;
  document.querySelector('#compose-keys').hidden=available;
  liveHint.textContent = !available ? '' : liveMode.value==='follow_up'
    ? window.tpText('Send after the current work finishes.')
    : window.tpText('Guide the running agent at the next opportunity.');
}
liveMode.addEventListener('change',syncLiveMode);
async function postLive(run, payload){
  const signature=JSON.stringify([run,payload]);
  if(!liveKeys.has(signature)) liveKeys.set(signature,crypto.randomUUID());
  const response=await fetch('/runs/'+encodeURIComponent(run)+'/input', {method:'POST',headers:{'Content-Type':'application/json','Accept':'application/json'},body:JSON.stringify({key:liveKeys.get(signature),...payload})});
  if(!response.ok) throw Error('input');
  const key=liveKeys.get(signature);
  liveKeys.delete(signature);
  return key;
}
form.addEventListener('submit', async event=>{
  const run=liveRun();
  const route=window.tpCommandRoute?.(message.value);
  if(!run || event.submitter?.hasAttribute('formaction') || route==='local' || route==='extension') return;
  if(/^\/[a-z0-9_.:-]*(?:\s|$)/i.test(message.value.trim()) && !route && !/^\/skill(?::[a-z0-9-]+|-creator)(?:\s|$)/i.test(message.value.trim())) return;
  event.preventDefault(); event.stopImmediatePropagation();
  if(sendingLive || !message.value.trim()) return;
  const text=message.value;
  let payloadText=text;
  const creator=/^\/skill-creator(?=\s|$)/i;
  if (creator.test(text) && document.querySelector('#skills-settings [name=skills][value=skill-creator]:checked')) payloadText=text.replace(creator,'/skill:skill-creator');
  const kind=liveMode.value;
  sendingLive=true; lastDelivery=null; liveSendStatus.textContent=window.tpText('Sending…');
  try{
    lastDelivery=await postLive(run.id.slice(4),{kind,text:payloadText});
    if(message.value===text){message.value='';message.dispatchEvent(new Event('input',{bubbles:true}));}
    liveSendStatus.textContent=window.tpText('Pending');
    syncLiveMode();
  }catch{liveSendStatus.textContent=window.tpText('Could not send. Try again.');}
  finally{sendingLive=false;}
},true);
async function answerLive(question,canceled=false){
  const status=question.querySelector('[role=status]');
  const buttons=question.querySelectorAll('button');
  buttons.forEach(button=>button.disabled=true);
  let value=canceled?null:new FormData(question).get('value');
  if(question.dataset.method==='confirm' && value!==null) value=value==='true';
  try{await postLive(question.dataset.run,{kind:'ui',ui_id:question.dataset.uiId,value});question.remove();}
  catch{status.textContent=window.tpText('Could not send. Try again.');buttons.forEach(button=>button.disabled=false);}
}
turns.addEventListener('click',event=>{
  const reuse=event.target.closest('.reuse-prompt');
  if(reuse){
    const turn=reuse.closest('.turn');
    const prompt=turn.querySelector('.user').textContent;
    const separator=message.value && prompt ? '\n\n' : '';
    const status=turn.querySelector('.reuse-status');
    if(message.maxLength >= 0 && message.value.length + separator.length + prompt.length > message.maxLength){
      status.textContent=window.tpText('Not enough space in the composer. Your draft is unchanged.');
      return;
    }
    message.setRangeText(separator+prompt,message.value.length,message.value.length,'end');
    message.dispatchEvent(new Event('input',{bubbles:true}));
    status.textContent=window.tpText('Prompt added to composer.');
    message.focus();
    return;
  }
  const button=event.target.closest('.cancel-live-ui');
  if(button) answerLive(button.closest('.live-ui'),true);
});
const stoppingRuns=new Set();
const stopVersions=new Map(), stopErrors=new Set();
turns.addEventListener('submit', async event => {
  const question = event.target;
  if (question.matches('.tool-approval')) {
    event.preventDefault();
    const body=new FormData(question,event.submitter);
    question.querySelectorAll('button').forEach(button=>button.disabled=true);
    try{
      const response=await fetch(question.action,{method:'POST',body});
      if(!response.ok) throw Error('approval');
      question.remove();
    }catch{
      question.querySelector('[role=status]').textContent=window.tpText('Could not send. Try again.');
      question.querySelectorAll('button').forEach(button=>button.disabled=false);
    }
    return;
  }
  if (question.matches('.live-ui')) { event.preventDefault(); answerLive(question); return; }
  if (question.matches('.stop-run')) {
    event.preventDefault();
    const turn=question.closest('.turn');
    const button=question.querySelector('button');
    if (stoppingRuns.has(turn.id)) return;
    stopVersions.set(turn.id,(stopVersions.get(turn.id)||0)+1);
    stopErrors.delete(turn.id);
    stoppingRuns.add(turn.id);
    button.disabled=true;
    try {
      const response=await fetch(question.action,{method:'POST',headers:{'Accept':'application/json'}});
      if (!response.ok) throw Error('stop');
      const result=await response.json();
      turn.dataset.stopping=result.status==='stopping'?'1':'0';
      const status=question.parentElement.querySelector('small');
      if(result.status==='stopping') status.textContent=window.tpText('Stopping…');
      else if(result.status==='canceled') status.textContent=window.tpText('Canceled');
      else if(result.status==='failed') status.textContent=window.tpText('Run failed');
      else status.textContent='';
      question.remove();
      updateWorkStatus();
    } catch {
      button.disabled=false;
      stopErrors.add(turn.id);
      question.parentElement.querySelector('small').textContent=window.tpText('Could not stop. Try again.');
    } finally { stoppingRuns.delete(turn.id); }
    return;
  }
  if (question.matches('.question') && !question.choice.value && !question.note.value.trim()) {
    event.preventDefault();
    question.note.setCustomValidity(window.tpText("Choose an option or enter an answer."));
    question.note.reportValidity();
    question.note.setCustomValidity('');
  }
});
const viewport=document.querySelector('#chat-scroll');
const jump=document.querySelector('#jump-latest');
let older=turns.dataset.older==='1', newer=turns.dataset.newer==='1', following=!newer;
let loading=false, navigation=0;
let pinnedTop=0;
const atBottom=()=>viewport.scrollHeight-viewport.clientHeight-viewport.scrollTop<=24;
function syncJump(){jump.hidden=following && !newer;}
function stick(){
  if(following && !newer && viewport.clientHeight){viewport.scrollTop=viewport.scrollHeight;pinnedTop=viewport.scrollTop;}
  syncJump();
}
async function fetchTurns(direction,id,active=[]){
  const query=new URLSearchParams({fragment:'1'});
  if(direction) query.set(direction,id);
  for(const turn of active) query.append('active',turn.id.slice(4));
  const response=await fetch('?'+query);
  if(!response.ok) throw Error('history');
  const page=new DOMParser().parseFromString(await response.text(),'text/html');
  return {nodes:[...page.querySelectorAll('.turn')],more:response.headers.get('X-More-Turns')==='1'};
}
function anchorTurn(){
  const top=viewport.getBoundingClientRect().top;
  const node=[...turns.children].find(turn=>turn.getBoundingClientRect().bottom>top);
  return node && {node,offset:node.getBoundingClientRect().top};
}
function restoreAnchor(anchor){
  if(anchor?.node.isConnected) viewport.scrollTop+=anchor.node.getBoundingClientRect().top-anchor.offset;
}
async function pageHistory(direction){
  if(loading) return;
  const ticket=navigation;
  loading=true;
  const back=direction==='before';
  try{
    const edge=back?turns.firstElementChild:turns.lastElementChild;
    const page=await fetchTurns(direction,edge.id.slice(4));
    if(ticket!==navigation) return;
    const anchor=anchorTurn();
    if(back){turns.prepend(...page.nodes);older=page.more;}
    else{turns.append(...page.nodes);newer=page.more;}
    while(turns.childElementCount>60){
      const distant=back?turns.lastElementChild:turns.firstElementChild;
      if(distant===anchor?.node || distant.contains(document.activeElement)) break;
      distant.remove();
      if(back) newer=true; else older=true;
    }
    restoreAnchor(anchor);
    following=!newer && atBottom();
    syncJump();updateWorkStatus();refreshPreviews();
  }catch{/* Keep the cursor for the next scroll attempt. */}
  finally{if(ticket===navigation) loading=false;}
}
viewport.addEventListener('scroll',()=>{
  if(!viewport.clientHeight) return;
  if(following && !loading && !newer && !atBottom() && viewport.scrollTop>=pinnedTop){stick();return;}
  following=!newer && atBottom();
  syncJump();
  if(viewport.scrollTop<80 && older && !following) pageHistory('before');
  else if(newer && viewport.scrollHeight-viewport.clientHeight-viewport.scrollTop<80) pageHistory('after');
},{passive:true});
async function openWindow(target){
  const ticket=++navigation;
  loading=true;
  try{
    const page=await fetchTurns(target?'around':null,target);
    if(ticket!==navigation || (target && !page.nodes.length)) return;
    turns.replaceChildren(...page.nodes);
    older=page.more;newer=Boolean(target);following=!target;
    updateWorkStatus();refreshPreviews();
    if(target) document.getElementById('question-'+target)?.scrollIntoView({block:'center'});
    stick();
  }catch{syncJump();}
  finally{if(ticket===navigation) loading=false;}
}
jump.onclick=()=>{
  if(newer || loading) openWindow(null);
  else{following=true;stick();}
};
if(workbench.classList.contains('session-chat')){
  const target=/^#question-([a-f0-9-]{36})$/.exec(location.hash)?.[1];
  if(target && !document.getElementById('question-'+target)) openWindow(target);
  else if(target){following=false;document.getElementById('question-'+target).scrollIntoView({block:'center'});syncJump();}
  else if(newer){
    turns.lastElementChild?.scrollIntoView({block:'center'});
    syncJump();
  }else stick();
  const resize=new ResizeObserver(()=>{
    stick();
    if(older && !loading && viewport.clientHeight && viewport.scrollHeight<=viewport.clientHeight){
      pageHistory('before');
    }
  });
  resize.observe(turns);resize.observe(viewport);
}
// While the tab is in the background, keep checking slowly so a finished run can be announced.
let hiddenPolledAt=0;
function attention(text){
  if(!document.title.startsWith('● ')) document.title='● '+document.title;
  if(!('Notification' in window) || Notification.permission!=='granted') return;
  const chat=document.querySelector('.chat-heading h1')?.textContent.trim();
  try{
    const note=new Notification(text,{body:chat||'',tag:'tracepilot:'+location.pathname});
    note.onclick=()=>{window.focus();note.close();};
  }catch{/* Some mobile browsers only support service worker notifications. */}
}
function announce(turn,latest){
  if(!document.hidden) return;
  const before=turn.dataset.state, after=latest.dataset.state;
  if(after==='succeeded' && before!=='succeeded') attention(window.tpText(latest.querySelector('form.question')?'Your response is needed':'Analysis finished'));
  else if(after==='failed' && before!=='failed') attention(window.tpText('Analysis failed'));
  else if(latest.querySelector('.live-ui,.tool-approval') && !turn.querySelector('.live-ui,.tool-approval')) attention(window.tpText('Your response is needed'));
}
document.addEventListener('visibilitychange',()=>{
  if(!document.hidden && document.title.startsWith('● ')) document.title=document.title.slice(2);
});
const notifyFinish=document.querySelector('#notify-finish');
notifyFinish?.addEventListener('click',async()=>{
  notifyFinish.hidden=true;
  try{await Notification.requestPermission();}catch{/* The browser keeps the tab title marker. */}
});
async function poll(){
  const active=turns.querySelectorAll('[data-state="queued"],[data-state="running"]');
  try {
    if(!active.length || loading || newer || document.body.classList.contains('split-host')) return;
    if(document.hidden){
      if(Date.now()-hiddenPolledAt<10000) return;
      hiddenPolledAt=Date.now();
    }
    const ticket=navigation;
    const versions=new Map([...active].map(turn=>[turn.id,stoppingRuns.has(turn.id)?null:(stopVersions.get(turn.id)||0)]));
    const page=await fetchTurns(null,null,active);
    if(ticket!==navigation || loading || newer) return;
    const anchor=anchorTurn();
    for(const turn of active){
      const latest=page.nodes.find(node=>node.id===turn.id);
      if(!latest || !turn.isConnected || stoppingRuns.has(turn.id) || versions.get(turn.id)!==(stopVersions.get(turn.id)||0)) continue;
      if(stopErrors.has(turn.id) && latest.querySelector('.stop-run')) latest.querySelector('.run-status small').textContent=window.tpText('Could not stop. Try again.');
      else stopErrors.delete(turn.id);
      for(const detail of turn.querySelectorAll('details[data-seq][open]')){
        const match=latest.querySelector('[data-seq="'+detail.dataset.seq+'"]');
        if(match) match.open=true;
      }
      // Keep unfinished dialog entries and focus while refreshing status and Stop.
      const focused=document.activeElement;
      for(const oldForm of turn.querySelectorAll('.live-ui')){
        const newForm=[...latest.querySelectorAll('.live-ui')].find(node=>node.dataset.uiId===oldForm.dataset.uiId);
        if(!newForm) continue;
        const oldValues=[...oldForm.querySelectorAll('[name=value]')];
        const newValues=[...newForm.querySelectorAll('[name=value]')];
        oldValues.forEach((element,index)=>{if(newValues[index]){newValues[index].value=element.value;newValues[index].checked=element.checked;}});
        if(oldForm.contains(focused)){
          const index=oldValues.indexOf(focused);
          if(index>=0 && newValues[index]) newForm._restoreFocus={element:newValues[index],start:focused.selectionStart,end:focused.selectionEnd};
        }
      }
      announce(turn,latest);
      const summary=focused?.closest('details[data-seq] > summary');
      const selected=summary && turn.contains(summary) ? summary.parentElement.dataset.seq : null;
      turn.replaceWith(latest);
      if(selected) latest.querySelector('details[data-seq="'+CSS.escape(selected)+'"] > summary')?.focus({preventScroll:true});
      for(const node of latest.querySelectorAll('.live-ui')) if(node._restoreFocus){
        const {element,start,end}=node._restoreFocus;element.focus({preventScroll:true});
        if(start!==null && typeof element.setSelectionRange==='function') element.setSelectionRange(start,end);
      }
      if(anchor?.node===turn) anchor.node=latest;
      prepareReports(latest);
    }
    updateWorkStatus();refreshPreviews();
    if(following) stick(); else restoreAnchor(anchor);
  }catch{/* Retry after a temporary connection failure. */}
  finally{setTimeout(poll,1200);}
}
if(workbench.classList.contains('session-chat')) setTimeout(poll,500);

let previousRuntime;
function updateWorkStatus() {
  syncLiveMode();
  const runtime = [...turns.querySelectorAll('.turn[data-state="queued"], .turn[data-state="running"]')]
    .map(turn => [turn.id, turn.dataset.liveReady].join('/')).join(',');
  if (previousRuntime !== undefined && runtime !== previousRuntime) window.tpRefreshCommands?.();
  previousRuntime = runtime;
  const active=turns.querySelector('.turn[data-state=running], .turn[data-state=queued]');
  const status=document.querySelector('#work-status');
  status.hidden=!active;
  if(notifyFinish) notifyFinish.hidden=!active || !('Notification' in window) || Notification.permission!=='default';
  if (!active) return;
  const label=active.querySelector('.run-status small')?.textContent || (active.dataset.stopping==='1'?window.tpText("Stopping…"):active.dataset.state==='queued'?window.tpText("Request queued"):window.tpText("Working"));
  const text=label+window.tpText(" · Work continues when you navigate away.");
  if (status.textContent!==text) status.textContent=text;
}
updateWorkStatus();

const draftPrefix='tracepilot.draft.'+workbench.dataset.owner;
const draftKey=draftPrefix+location.pathname+(location.pathname==='/'?location.search:'');
try {
  if (location.pathname.startsWith('/sessions/')) {
    const firstKey=location.pathname.split('/').pop();
    for (const key of Object.keys(sessionStorage)) {
      if (key.startsWith(draftPrefix+'/') && JSON.parse(sessionStorage.getItem(key))?.key===firstKey) sessionStorage.removeItem(key);
    }
  }
  const draft=JSON.parse(sessionStorage.getItem(draftKey));
  const received=[...turns.querySelectorAll('[data-request-key]')].some(turn=>turn.dataset.requestKey===draft?.key);
  if (received) sessionStorage.removeItem(draftKey);
  else if (typeof draft?.text==='string') message.value=draft.text;
} catch {}
message.addEventListener('input',()=>{
  try {
    if (message.value) sessionStorage.setItem(draftKey,JSON.stringify({key:form.elements.key.value,text:message.value}));
    else sessionStorage.removeItem(draftKey);
  } catch {}
});
message.dispatchEvent(new Event('input'));

const toolDialog=document.querySelector('#tool-dialog');
const toggles=[...toolDialog.querySelectorAll('input[type=checkbox]')];
let previousSelection=[];
document.querySelector('#open-tools').onclick=()=>{
  previousSelection=toggles.map(input=>input.checked);
  toolDialog.showModal();
};
function cancelTools(){
  toggles.forEach((input,index)=>{input.checked=previousSelection[index];});
  window.tpRefreshCommands?.();
}
toolDialog.addEventListener('cancel',cancelTools);
document.querySelector('#cancel-tools').onclick=()=>{cancelTools();toolDialog.close();};
const applyTools=document.querySelector('#apply-tools');
if(applyTools) applyTools.onclick=()=>{window.tpToolSummary();toolDialog.close();};
// Say what this request may contact without opening the settings.
window.tpToolSummary=()=>{
  const planning=executionMode.value==='plan' || (executionMode.value==='review' && !form.elements.allow_connections.checked);
  const available=toggles.filter(input=>['servers','agents'].includes(input.name));
  const names=planning && !executionMode.disabled ? [] : available.filter(input=>input.checked).map(input=>input.dataset.label);
  const button=document.querySelector('#open-tools'), summary=document.querySelector('#tool-summary');
  summary.hidden=!available.length;
  summary.textContent=names.length?names[0]+(names.length>1?' +'+(names.length-1):''):window.tpText('No connections');
  summary.dataset.count=names.length;
  const label=window.tpText('Tool settings')+' · '+(names.join(', ') || window.tpText('No connections'));
  button.title=label;button.setAttribute('aria-label',label);
};
executionMode.addEventListener('change',window.tpToolSummary);
form.elements.allow_connections.addEventListener('change',window.tpToolSummary);
window.tpToolSummary();
const titleDialog=document.querySelector('#title-dialog');
if(titleDialog){
  document.querySelector('#edit-title').onclick=()=>{
    titleDialog.querySelector('form').reset();
    titleDialog.showModal();
    titleDialog.querySelector('input').select();
  };
  document.querySelector('#cancel-title').onclick=()=>titleDialog.close();
}
const shareDialog=document.querySelector('#share-dialog');
if(shareDialog){
  document.querySelector('#open-share').onclick=()=>shareDialog.showModal();
  document.querySelector('#cancel-share').onclick=()=>shareDialog.close();
}
