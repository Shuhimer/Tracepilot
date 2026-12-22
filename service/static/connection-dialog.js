(() => {
  const dialog=document.querySelector('#connection-dialog');
  dialog.showModal();
  dialog.addEventListener('cancel',event=>{
    event.preventDefault();location.assign(dialog.dataset.list);
  });
  const form=dialog.querySelector('.connection-editor');
  if (!form) return;
  const test=document.querySelector('#test-connection');
  const save=form.querySelector('[type=submit]');
  const status=document.querySelector('#test-status');
  const help=dialog.querySelector('#connection-help');
  if (help && form.elements.transport) {
    const editor=form.querySelector('textarea');
    function updateGuide(){
      let method=form.elements.transport.value;
      if (editor && !editor.disabled) {
        try { method=JSON.parse(editor.value)?.type; } catch { method=null; }
        if (method==='streamable-http') method='http';
      }
      for (const hint of help.querySelectorAll('[data-method]')) hint.hidden=hint.dataset.method!==method;
    }
    form.addEventListener('input',updateGuide);
    help.addEventListener('toggle',updateGuide);
    updateGuide();
  }
  let generation=0;
  function tell(message,error=false){
    status.textContent=message;status.dataset.error=String(error);
  }
  function invalidate(){
    generation++;
    form.elements.proof.value='';
    save.disabled=true;test.disabled=false;tell(window.tpText("Test again after changing the settings."));
  }
  form.addEventListener('input',event=>{
    if (!['label','is_default','new_chats','description'].includes(event.target.name) && !event.target.name.startsWith('tool:')) invalidate();
  });
  form.addEventListener('click',event=>{
    if(event.target.matches('[data-remove],#add-argument')) invalidate();
  },true);
  test.onclick=async()=>{
    if(!form.reportValidity()) return;
    const attempt=++generation;
    test.disabled=true;save.disabled=true;form.elements.proof.value='';
    tell(window.tpText("Testing connection…"));
    try {
      const response=await fetch(dialog.dataset.test,{method:'POST',body:new FormData(form)});
      if(!response.ok){
        const reason=response.headers.get('content-type')?.includes('application/json') ? (await response.json()).message : null;
        throw Error(reason || window.tpText("Check the inputs and connection address."));
      }
      const probe=await response.json();
      let state=probe.status, tools=probe.tools;
      // The server expires the proof, including time spent waiting for a runtime slot.
      while(['queued','running'].includes(state) && attempt===generation){
        tell(state==='queued'?window.tpText("Waiting for a test worker…"):window.tpText("Checking the MCP tool list…"));
        await new Promise(resolve=>setTimeout(resolve,1500));
        const poll=await fetch(dialog.dataset.test+'/'+encodeURIComponent(probe.id));
        if(!poll.ok) throw Error(window.tpText("The test expired. Try again."));
        ({status:state,tools}=await poll.json());
      }
      if(attempt!==generation) return;
      if(state!=='passed') throw Error(window.tpText("Could not complete the test. Check the worker status, command and arguments."));
      form.elements.proof.value=probe.id;
      save.disabled=false;
      const kind=form.elements.kind.value;
      if(form.elements.auth_header?.value==='OAuth') tell(window.tpText("Sign-in information found. Save, then sign in from My connections."));
      else tell((kind==='servers' && tools!=null ? window.tpText('Tools')+' '+tools+' · ' : '')+window.tpText(kind==='servers' ? "MCP tool list received. You can save now." :
        kind==='agents' ? "A2A response received. You can save now." : "Test passed · You can save now."));
    } catch(error){if(attempt===generation) tell(error.message,true);}
    finally{if(attempt===generation) test.disabled=false;}
  };
  form.onsubmit=async event=>{
    event.preventDefault();
    if(save.disabled)return;
    save.disabled=true;
    try{
      const response=await fetch(location.href,{method:'POST',body:new FormData(form)});
      if(response.ok && response.redirected){location.assign(response.url);return;}
      invalidate();tell(window.tpText("Could not save. Check the settings and test again."),true);
    }catch{save.disabled=false;tell(window.tpText("Save request failed. Try again."),true);}
  };
})();
