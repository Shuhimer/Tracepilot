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
  let generation=0;
  function tell(message,error=false){
    status.textContent=message;status.dataset.error=String(error);
  }
  function invalidate(){
    generation++;
    form.elements.proof.value='';
    save.disabled=true;test.disabled=false;tell('설정 변경 후 다시 테스트하세요.');
  }
  form.addEventListener('input',event=>{
    if (!['label','is_default'].includes(event.target.name)) invalidate();
  });
  form.addEventListener('click',event=>{
    if(event.target.matches('[data-remove],#add-argument')) invalidate();
  },true);
  test.onclick=async()=>{
    if(!form.reportValidity()) return;
    const attempt=++generation;
    test.disabled=true;save.disabled=true;form.elements.proof.value='';
    tell('연결을 테스트하고 있습니다…');
    try {
      const response=await fetch(dialog.dataset.test,{method:'POST',body:new FormData(form)});
      if(!response.ok){
        const reason=response.headers.get('content-type')?.includes('application/json') ? (await response.json()).message : null;
        throw Error(reason || '입력값과 연결 주소를 확인하세요.');
      }
      const probe=await response.json();
      let state=probe.status;
      const deadline=Date.now()+120000;
      while(['queued','running'].includes(state) && attempt===generation && Date.now()<deadline){
        tell(state==='queued'?'테스트 워커 배정을 기다리는 중…':'MCP 도구 목록을 확인하는 중…');
        await new Promise(resolve=>setTimeout(resolve,1500));
        const poll=await fetch(dialog.dataset.test+'/'+encodeURIComponent(probe.id));
        if(!poll.ok) throw Error('테스트가 만료되었습니다. 다시 시도하세요.');
        state=(await poll.json()).status;
      }
      if(attempt!==generation) return;
      if(state!=='passed') throw Error('테스트를 완료하지 못했습니다. 워커 상태와 실행 명령·인수를 확인하세요.');
      form.elements.proof.value=probe.id;save.disabled=false;tell('테스트 성공 · 저장할 수 있습니다.');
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
      invalidate();tell('저장할 수 없습니다. 설정을 확인하고 다시 테스트하세요.',true);
    }catch{save.disabled=false;tell('저장 요청에 실패했습니다. 다시 시도하세요.',true);}
  };
})();
