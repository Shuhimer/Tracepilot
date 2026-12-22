const argumentList=document.querySelector('#connection-args');
const addArgument=document.querySelector('#add-argument');
function labelArguments(){
  [...argumentList.querySelectorAll('input')].forEach((input,index)=>{
    input.setAttribute('aria-label',window.tpText("Command argument ")+(index+1));
  });
}
addArgument.onclick=()=>{
  const line=document.createElement('div');
  line.className='argument-row';
  const input=document.createElement('input');
  input.name='argument';
  const remove=document.createElement('button');
  remove.type='button';remove.dataset.remove='';remove.textContent=window.tpText("Remove");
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
  const oauth=type!=='stdio' && form.elements.auth_header.value==='OAuth';
  document.querySelector('#oauth-fields').hidden=!oauth;
  document.querySelector('#token-label').textContent=type==='stdio'?'MCP_TOKEN':oauth?window.tpText("Client secret"):window.tpText("Authentication key (optional)");
}
function config(){
  const value={type:transport.value,exposure:form.elements.exposure.value};
  if(value.type==='stdio'){
    value.command=form.elements.command.value;
    value.args=[...argumentList.querySelectorAll('input')].map(input=>input.value);
  }else{
    value.url=form.elements.url.value;
    value.authHeader=form.elements.auth_header.value;
    if(value.authHeader==='OAuth'){
      if(form.elements.oauth_client_id.value) value.clientId=form.elements.oauth_client_id.value;
      if(form.elements.oauth_scopes.value) value.scopes=form.elements.oauth_scopes.value;
    }
  }
  return value;
}
function parse(){
  const c=JSON.parse(editor.value);
  if(c?.type==='streamable-http') c.type='http';
  if(!['stdio','http','sse'].includes(c?.type)) throw Error(window.tpText("type must be stdio, http, or sse."));
  const allowed=['type','exposure',...(c.type==='stdio'?['command','args']:['url','authHeader','clientId','scopes'])];
  if(Object.keys(c).some(k=>!allowed.includes(k))) throw Error(window.tpText("Unsupported field. Enter the authentication key separately."));
  const endpoint=c.type==='stdio'?c.command:c.url;
  if(typeof endpoint!=='string') throw Error(window.tpText("Enter a command or server URL."));
  if(c.args!==undefined && (!Array.isArray(c.args)||c.args.some(x=>typeof x!=='string'))) throw Error(window.tpText("args must be an array of strings."));
  if(c.exposure!==undefined && !['direct','deferred','codemode'].includes(c.exposure)) throw Error(window.tpText("Check the exposure value."));
  if(c.authHeader!==undefined && !Array.from(form.elements.auth_header.options,o=>o.value).includes(c.authHeader)) throw Error(window.tpText("Check the authentication header name."));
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
      form.elements.oauth_client_id.value=c.clientId||'';
      form.elements.oauth_scopes.value=c.scopes||'';
    }
    editor.disabled=true;panel.hidden=true;showTransport();toggle.focus();
  }
  toggle.textContent=editor.disabled?window.tpText("View or edit JSON"):window.tpText("Return to form");
  toggle.setAttribute('aria-expanded',String(!editor.disabled));
};
transport.addEventListener('change',()=>showTransport());
form.elements.auth_header.addEventListener('change',()=>showTransport());
showTransport();
