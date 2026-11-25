const turns = document.querySelector('#turns');
const form = document.querySelector('#compose');
form.prompt.addEventListener('keydown', e => {
  if(e.key==='Enter' && !e.shiftKey && !e.isComposing) {e.preventDefault();form.requestSubmit();}
});
async function poll(){
  if(!turns.querySelector('[data-state="queued"],[data-state="running"]')) return;
  try {
    const response=await fetch('?fragment=1');
    if(response.ok){
      const html=await response.text();
      if(!html.includes('data-state="running"') && !html.includes('data-state="queued"') && !form.prompt.value){location.reload();return;}
      const open=new Set(Array.from(turns.querySelectorAll('details[open]'),e=>e.dataset.seq));
      turns.innerHTML=html;
      for(const e of turns.querySelectorAll('details[data-seq]')) e.open=open.has(e.dataset.seq);
    }
  } finally {setTimeout(poll,1200);}
}
setTimeout(poll,500);
