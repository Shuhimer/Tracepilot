// Filter a long file list and show how much is selected.
const picker=document.querySelector('#rating-files');
const search=picker.querySelector('[type=search]');
const summary=picker.querySelector('output');
function update(){
  const chosen=[...picker.querySelectorAll('[name=path]:checked')];
  const bytes=chosen.reduce((sum,box)=>sum+Number(box.dataset.size),0);
  const tooMany=chosen.length>Number(summary.dataset.files) || bytes>Number(summary.dataset.bytes);
  summary.textContent=window.tpText('{count} files selected · {size} KiB').replace('{count}',chosen.length).replace('{size}',Math.ceil(bytes/1024))
    +(tooMany?' · '+window.tpText('Over the limit'):'');
  picker.querySelector('button[value=share]').disabled=!chosen.length || tooMany;
}
search.closest('label').hidden=false;
search.addEventListener('input',()=>{
  const text=search.value.trim().toLowerCase();
  for (const box of picker.querySelectorAll('[name=path]')) box.closest('label').hidden=!box.checked && !box.value.toLowerCase().includes(text);
});
search.addEventListener('keydown',event=>{if(event.key==='Enter') event.preventDefault();});
picker.addEventListener('change',update);
update();
