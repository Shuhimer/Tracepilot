const uploadBox=document.querySelector('.upload-box');
if (uploadBox) {
  const pending=new Map();
  const dirs=new Set();
  const status=uploadBox.querySelector('[role=status]');
  const submit=uploadBox.querySelector('[type=submit]');
  let reading=false;
  function summary() {
    status.textContent=pending.size+'개 파일 · '+dirs.size+'개 폴더 선택';
    submit.disabled=reading || !(pending.size || dirs.size);
  }
  for (const input of uploadBox.querySelectorAll('[type=file]')) {
    input.onchange=()=>{
      for (const file of input.files) pending.set(file.webkitRelativePath || file.name,file);
      input.value='';
      summary();
    };
  }
  async function collect(entry,prefix='') {
    const path=prefix+entry.name;
    if (entry.isFile) {
      pending.set(path,await new Promise((ok,fail)=>entry.file(ok,fail)));
      return;
    }
    dirs.add(path);
    const reader=entry.createReader();
    while (true) {
      const children=await new Promise((ok,fail)=>reader.readEntries(ok,fail));
      if (!children.length) break;
      for (const child of children) await collect(child,path+'/');
    }
  }
  for (const target of [uploadBox,document.querySelector('.files')].filter(Boolean)) {
    target.ondragover=e=>{if(e.dataTransfer.types.includes('Files')) e.preventDefault();};
    target.ondrop=async e=>{
      e.preventDefault();
      if (reading) return;
      reading=true;submit.disabled=true;
      const entries=[...e.dataTransfer.items].map(item=>item.webkitGetAsEntry?.()).filter(Boolean);
      try {
        if (entries.length) for (const entry of entries) await collect(entry);
        else for (const file of e.dataTransfer.files) pending.set(file.name,file);
      } catch {status.textContent='폴더를 읽지 못했습니다. 다시 선택하세요.';return;}
      finally {reading=false;submit.disabled=!(pending.size || dirs.size);}
      summary();
    };
  }
  uploadBox.onsubmit=async e=>{
    e.preventDefault();
    if (reading || !(pending.size || dirs.size)) return;
    for(const [path,file] of pending){
      if(file.size>1024**3){status.textContent=path+' · 파일당 1 GiB까지 업로드할 수 있습니다.';return;}
    }
    const batches=[];
    let entries=[], bytes=0;
    function queue(kind,path,file){
      const size=(file?.size || 0)+new Blob([path]).size+300;
      if (entries.length && (bytes+size>7.9*1024*1024 || entries.length>=200)){
        batches.push(entries);entries=[];bytes=0;
      }
      entries.push({kind,path,file});bytes+=size;
    }
    for (const dir of dirs) queue('directory',dir);
    for (const [path,file] of pending) queue('file',path,file);
    if(entries.length)batches.push(entries);
    reading=true;submit.disabled=true;
    for(const input of uploadBox.querySelectorAll('[type=file]')) input.disabled=true;
    try {
      let response;
      for (const [i,batch] of batches.entries()){
        status.textContent='업로드 중 · '+(i+1)+' / '+batches.length;
        const data=new FormData();
        data.append('folder',uploadBox.elements.folder.value);
        for (const {kind,path,file} of batch){
          if(file) data.append(kind,file,path);
          else data.append(kind,path);
        }
        const chatForm=document.querySelector('#compose');
        response=await fetch(uploadBox.action,{method:'POST',body:data,headers:chatForm?{Accept:'application/json'}:{}});

        if (!response.ok) throw Error(response.status===413?'업로드 요청이 거부되었습니다. 파일당 1 GiB 한도와 Ingress 요청 한도를 확인하세요.':'업로드 실패 · 파일 충돌이나 분석 진행 여부를 확인하세요.');
        if(chatForm){
          const {storage}=await response.json();
          chatForm.dataset.space=storage;
          uploadBox.action='/storage/'+storage+'/files';
        }
        for(const {path,file} of batch) (file?pending:dirs).delete(path);
      }
      if (!uploadBox.closest('dialog')) {location.assign(response.url);return;}
      status.textContent='업로드 완료 · @로 파일을 찾을 수 있습니다.';
    } catch(error) {status.textContent=error.message+' 남은 파일 '+pending.size+'개';}
    finally {
      reading=false;submit.disabled=!(pending.size || dirs.size);
      for(const input of uploadBox.querySelectorAll('[type=file]')) input.disabled=false;
    }
  };
  document.querySelector('#show-upload')?.addEventListener('click',()=>document.querySelector('#chat-upload').showModal());
  document.querySelector('#dismiss-upload')?.addEventListener('click',()=>document.querySelector('#chat-upload').close());
}
