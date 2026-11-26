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
turns.addEventListener('submit', event => {
  const question = event.target;
  if (question.matches('.question') && !question.choice.value && !question.note.value.trim()) {
    event.preventDefault();
    question.note.setCustomValidity('선택지를 고르거나 답변을 입력하세요.');
    question.note.reportValidity();
    question.note.setCustomValidity('');
  }
});
async function poll(){
  const active=turns.querySelectorAll('[data-state="queued"],[data-state="running"]');
  if(!active.length) return;
  try {
    const response=await fetch('?fragment=1');
    if(response.ok){
      const page=new DOMParser().parseFromString(await response.text(),'text/html');
      for (const turn of active) {
        const latest=page.getElementById(turn.id);
        if (!latest) continue;
        for (const detail of turn.querySelectorAll('details[data-seq][open]')) {
          const match=latest.querySelector('[data-seq="'+detail.dataset.seq+'"]');
          if (match) match.open=true;
        }
        turn.replaceWith(latest);
        updateWorkStatus();
        prepareReports(latest);
        refreshPreviews();
      }
    }
  } finally {setTimeout(poll,1200);}
}
setTimeout(poll,500);

function updateWorkStatus() {
  const active=turns.querySelector('.turn[data-state=running], .turn[data-state=queued]');
  const status=document.querySelector('#work-status');
  status.hidden=!active;
  if (!active) return;
  const tool=[...active.querySelectorAll('.command')].at(-1);
  const label=active.dataset.state==='queued'?'요청 대기 중':'분석 중';
  const text=label+(tool?' · '+tool.textContent.trim().split('\n')[0].slice(0,80):'')+' · 다른 화면에서도 작업이 계속됩니다.';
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

const runtime=document.querySelector('.runtime-settings');
const modelSelect=runtime.querySelector('select[name=model]');
const modelChip=document.querySelector('#composer-model');
modelChip.onclick=()=>{runtime.open=true;modelSelect.focus();};
function showModel(){
  const text=modelSelect.selectedOptions[0].textContent;
  modelChip.textContent=text;
  modelChip.setAttribute('aria-label','사용할 모델: '+text);
  document.querySelector('#model-summary').textContent=text;
}
showModel();
modelSelect.onchange=()=>{
  if(modelSelect.form===form) showModel();
};
for(const group of ['servers','agents']){
  const inherit=runtime.querySelector('[name=inherit_'+group+']');
  const items=runtime.querySelectorAll('[name='+group+']');
  for(const item of items) item.onchange=()=>{inherit.checked=false;};
  inherit.onchange=()=>{
    if(inherit.checked) for(const item of items) item.checked=item.dataset.default==='1';
  };
}
