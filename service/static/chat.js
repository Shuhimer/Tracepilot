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
        prepareReports(latest);
        refreshPreviews();
      }
    }
  } finally {setTimeout(poll,1200);}
}
setTimeout(poll,500);
