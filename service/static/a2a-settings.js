(() => {
  const fields=document.querySelector('#a2a-fields');
  const form=fields.closest('form');
  const panel=document.querySelector('#a2a-json-panel');
  const editor=panel.querySelector('textarea');
  const toggle=document.querySelector('#toggle-a2a-json');
  const {transport,url,auth_header:header,capability,message_argument:argument}=form.elements;
  function parse(){
    const c=JSON.parse(editor.value);
    if(!c || !['jsonrpc','stream'].includes(c.type) || typeof c.url!=='string' ||
       Object.keys(c).some(key=>!['type','url','authHeader','capability','messageArgument'].includes(key))){
      throw Error('type(jsonrpc 또는 stream)과 url을 확인하세요. 인증키 값은 별도 입력란에 넣으세요.');
    }
    if(c.authHeader!==undefined && !Array.from(header.options,o=>o.value).includes(c.authHeader)){
      throw Error('인증 헤더 이름을 확인하세요.');
    }
    for(const key of ['capability','messageArgument']){
      if(c[key]!==undefined && (typeof c[key]!=='string' || c[key].length>128)) throw Error('Capability와 인수 이름을 확인하세요.');
    }
    if((c.capability && c.type!=='jsonrpc') || (c.messageArgument && !c.capability)) throw Error('Capability 이름과 단일 응답 방식을 확인하세요.');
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
    toggle.textContent=toJSON?'입력 폼으로 돌아가기':'JSON 보기·편집';
    toggle.setAttribute('aria-expanded',String(toJSON));
    (toJSON?editor:toggle).focus();
  };
})();
