const turns = document.querySelector('#turns');
const form = document.querySelector('#compose');
form.prompt.addEventListener('keydown', e => {
  if(e.key==='Enter' && !e.shiftKey && !e.isComposing) {e.preventDefault();form.requestSubmit();}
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
      }
    }
  } finally {setTimeout(poll,1200);}
}
setTimeout(poll,500);
