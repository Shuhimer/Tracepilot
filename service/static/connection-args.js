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
const fields=document.querySelector('#mcp-fields');
const panel=document.querySelector('#mcp-json-panel');
const editor=panel.querySelector('textarea');
const toggle=document.querySelector('#toggle-mcp-json');
const form=transport.form;
function showTransport(type=transport.value){
  for(const section of form.querySelectorAll('[data-transport]')){
    section.hidden=section.dataset.transport!==(type==='stdio'?'stdio':'remote');
    for(const input of section.querySelectorAll('input,button,select')){
      input.disabled=section.hidden || (fields.hidden && fields.contains(input));
    }
  }
  document.querySelector('#token-label').textContent=type==='stdio'?'MCP_TOKEN':'인증키 (선택)';
}
function config(){
  const value={type:transport.value,exposure:form.elements.exposure.value};
  if(value.type==='stdio'){
    value.command=form.elements.command.value;
    value.args=[...argumentList.querySelectorAll('input')].map(input=>input.value);
  }else{
    value.url=form.elements.url.value;
    value.authHeader=form.elements.auth_header.value;
  }
  return value;
}
function parse(){
  const c=JSON.parse(editor.value);
  if(c?.type==='streamable-http') c.type='http';
  if(!['stdio','http','sse'].includes(c?.type)) throw Error('type은 stdio, http, sse 중 하나입니다.');
  const allowed=['type','exposure',...(c.type==='stdio'?['command','args']:['url','authHeader'])];
  if(Object.keys(c).some(k=>!allowed.includes(k))) throw Error('지원하지 않는 필드가 있습니다. 인증키는 별도 입력란에 넣으세요.');
  const endpoint=c.type==='stdio'?c.command:c.url;
  if(typeof endpoint!=='string') throw Error('실행 명령 또는 서버 URL을 입력하세요.');
  if(c.args!==undefined && (!Array.isArray(c.args)||c.args.some(x=>typeof x!=='string'))) throw Error('args는 문자열 배열입니다.');
  if(c.exposure!==undefined && !['direct','deferred','codemode'].includes(c.exposure)) throw Error('exposure 값을 확인하세요.');
  if(c.authHeader!==undefined && !Array.from(form.elements.auth_header.options,o=>o.value).includes(c.authHeader)) throw Error('인증 헤더 이름을 확인하세요.');
  return c;
}
editor.addEventListener('input',()=>{
  try{const c=parse();editor.setCustomValidity('');showTransport(c.type);}
  catch(error){editor.setCustomValidity(error.message);}
});
toggle.onclick=()=>{
  if(editor.disabled){
    editor.value=JSON.stringify(config(),null,2);
    editor.setCustomValidity('');
    fields.hidden=true;
    for(const input of fields.querySelectorAll('input,select,button')) input.disabled=true;
    panel.hidden=false;editor.disabled=false;editor.focus();
  }else{
    let c;
    try{c=parse();}catch(error){editor.setCustomValidity(error.message);editor.reportValidity();return;}
    fields.hidden=false;
    for(const input of fields.querySelectorAll('input,select,button')) input.disabled=false;
    transport.value=c.type;
    form.elements.exposure.value=c.exposure||'direct';
    if(c.type==='stdio'){
      form.elements.command.value=c.command;
      argumentList.replaceChildren();
      for(const arg of c.args||[]){addArgument.click();argumentList.lastElementChild.querySelector('input').value=arg;}
    }else{
      form.elements.url.value=c.url;
      form.elements.auth_header.value=c.authHeader||'Authorization';
    }
    editor.disabled=true;panel.hidden=true;showTransport();toggle.focus();
  }
  toggle.textContent=editor.disabled?'JSON 보기·편집':'입력 폼으로 돌아가기';
  toggle.setAttribute('aria-expanded',String(!editor.disabled));
};
transport.addEventListener('change',()=>showTransport());
showTransport();
