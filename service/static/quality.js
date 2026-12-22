// Show how many runs a comparison starts, and select whole groups of samples.
const comparison=document.querySelector('.quality-form:has([name=sample])');
const total=comparison.querySelector('output');
function count(){
  for (const group of comparison.querySelectorAll('.quality-samples')){
    const all=group.querySelector('.choose-all');
    if (!all) continue;
    const boxes=[...group.querySelectorAll('[name=sample]')];
    const chosen=boxes.filter(box=>box.checked).length;
    all.hidden=false;
    all.firstElementChild.checked=chosen===boxes.length;
    all.firstElementChild.indeterminate=chosen>0 && chosen<boxes.length;
  }
  const runs=comparison.querySelectorAll('[name=sample]:checked').length*comparison.elements.rounds.value*2;
  const most=Number(total.dataset.max);
  total.textContent=(runs>most?window.tpText('{count} runs are too many. The limit is {limit}.'):window.tpText('This starts {count} runs.'))
    .replace('{count}',runs).replace('{limit}',most);
  comparison.querySelector('button[value=evaluate]').disabled=!runs || runs>most;
}
comparison.addEventListener('change',event=>{
  if (event.target.closest('.choose-all'))
    for (const box of event.target.closest('.quality-samples').querySelectorAll('[name=sample]')) box.checked=event.target.checked;
  count();
});
count();
