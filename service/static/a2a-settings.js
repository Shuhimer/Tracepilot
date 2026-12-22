(() => {
  const fields=document.querySelector('#a2a-fields');
  const form=fields.closest('form');
  const panel=document.querySelector('#a2a-json-panel');
  const editor=panel.querySelector('textarea');
  const toggle=document.querySelector('#toggle-a2a-json');
  const {transport,url,auth_header:header,capability,message_argument:argument}=form.elements;
  const cardButton=document.querySelector('#load-agent-card');
  if(cardButton) cardButton.onclick=async()=>{
    const box=cardButton.parentElement, status=box.querySelector('[role=status]');
    const body=new FormData();
    body.set('address',box.querySelector('input').value);
    cardButton.disabled=true;status.textContent=window.tpText("Reading the agent card…");
    try{
      const response=await fetch(box.dataset.url,{method:'POST',body});
      const card=await response.json();
      if(!response.ok) throw Error(card.message);
      if(!editor.disabled) toggle.click();
      form.elements.label.value=card.label;form.elements.description.value=card.description;
      url.value=card.url;transport.value=card.transport;header.value=card.auth_header;
      url.dispatchEvent(new Event('input',{bubbles:true}));
      status.textContent=[card.url,card.skills.join(', '),card.note||(card.needs_key?window.tpText("This agent needs an API token."):'')].filter(Boolean).join(' · ');
    }catch(error){status.textContent=error.message;}
    finally{cardButton.disabled=false;}
  };
  function parse(){
    const c=JSON.parse(editor.value);
    if(!c || !['jsonrpc','stream'].includes(c.type) || typeof c.url!=='string' ||
       Object.keys(c).some(key=>!['type','url','authHeader','capability','messageArgument'].includes(key))){
      throw Error(window.tpText("Check type (jsonrpc or stream) and url. Enter the authentication key separately."));
    }
    if(c.authHeader!==undefined && !Array.from(header.options,o=>o.value).includes(c.authHeader)){
      throw Error(window.tpText("Check the authentication header name."));
    }
    for(const key of ['capability','messageArgument']){
      if(c[key]!==undefined && (typeof c[key]!=='string' || c[key].length>128)) throw Error(window.tpText("Check the capability and argument names."));
    }
    if((c.capability && c.type!=='jsonrpc') || (c.messageArgument && !c.capability)) throw Error(window.tpText("Check the capability name and single-response transport."));
    return c;
  }
  editor.oninput=()=>{
    try{parse();editor.setCustomValidity('');}
    catch(error){editor.setCustomValidity(error.message);}
  };
  toggle.onclick=()=>{
    const toJSON=editor.disabled;
    if(toJSON){
      editor.value=JSON.stringify({type:transport.value,url:url.value,authHeader:header.value,capability:capability.value||undefined,messageArgument:argument.value||undefined},null,2);
      editor.setCustomValidity('');
    }else{
      let c;
      try{c=parse();}catch(error){editor.setCustomValidity(error.message);editor.reportValidity();return;}
      transport.value=c.type;url.value=c.url;header.value=c.authHeader||'Authorization';
      capability.value=c.capability||'';argument.value=c.messageArgument||'';
    }
    fields.hidden=toJSON;
    for(const input of [transport,url,header,capability,argument]) input.disabled=toJSON;
    panel.hidden=!toJSON;editor.disabled=!toJSON;
    toggle.textContent=toJSON?window.tpText("Return to form"):window.tpText("View or edit JSON");
    toggle.setAttribute('aria-expanded',String(toJSON));
    (toJSON?editor:toggle).focus();
  };
})();
