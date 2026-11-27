const argumentList=document.querySelector('#connection-args');
const addArgument=document.querySelector('#add-argument');
function labelArguments(){
  [...argumentList.querySelectorAll('input')].forEach((input,index)=>{
    input.setAttribute('aria-label','실행 인수 '+(index+1));
  });
}
addArgument.onclick=()=>{
  const line=document.createElement('div');
  line.className='argument-row';
  const input=document.createElement('input');
  input.name='argument';
  const remove=document.createElement('button');
  remove.type='button';remove.dataset.remove='';remove.textContent='제거';
  line.append(input,remove);argumentList.append(line);labelArguments();input.focus();
};
argumentList.onclick=event=>{
  if (!event.target.matches('[data-remove]')) return;
  const line=event.target.parentElement;
  const next=line.nextElementSibling || line.previousElementSibling;
  line.remove();labelArguments();(next?.querySelector('input') || addArgument).focus();
};

const transport=document.querySelector('[name=transport]');
function showTransport(){
  for(const section of document.querySelectorAll('[data-transport]')){
    section.hidden=section.dataset.transport!==transport.value;
    for(const input of section.querySelectorAll('input,button')) input.disabled=section.hidden;
  }
  document.querySelector('#token-label').textContent=transport.value==='http'?'Bearer 토큰':'MCP_TOKEN';
}
transport.addEventListener('change',showTransport);
showTransport();
