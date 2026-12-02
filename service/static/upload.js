const uploadBox=document.querySelector('.upload-box');
if (uploadBox) {
  const pending=new Map();
  const dirs=new Set();
  const status=uploadBox.querySelector('[role=status]');
  const submit=uploadBox.querySelector('[type=submit]');
  const clear=uploadBox.querySelector('.upload-clear');
  let reading=false;
  function summary() {
    status.textContent=pending.size+window.tpText(" files · ")+dirs.size+window.tpText(" folders selected");
    submit.disabled=reading || !(pending.size || dirs.size);
    clear.hidden=!(pending.size || dirs.size);
  }
  clear.onclick=()=>{
    pending.clear();dirs.clear();summary();
    status.textContent=window.tpText('Drop files and folders here. Maximum 1 GiB per file.');
  };
  for (const input of uploadBox.querySelectorAll('[type=file]')) {
    input.onchange=()=>{
      for (const file of input.files) {
        const path=file.webkitRelativePath || file.name;
        pending.set(path,file);
        for (let slash=path.indexOf('/'); slash>=0; slash=path.indexOf('/',slash+1)) {
          dirs.add(path.slice(0,slash));
        }
      }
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
      reading=true;submit.disabled=true;clear.disabled=true;
      const entries=[...e.dataTransfer.items].map(item=>item.webkitGetAsEntry?.()).filter(Boolean);
      try {
        if (entries.length) for (const entry of entries) await collect(entry);
        else for (const file of e.dataTransfer.files) pending.set(file.name,file);
      } catch {status.textContent=window.tpText("Could not read the folder. Select it again.");return;}
      finally {reading=false;submit.disabled=!(pending.size || dirs.size);clear.disabled=false;clear.hidden=!(pending.size || dirs.size);}
      summary();
    };
  }
  uploadBox.onsubmit=async e=>{
    e.preventDefault();
    if (reading || !(pending.size || dirs.size)) return;
    for(const [path,file] of pending){
      if(file.size>1024**3){status.textContent=path+window.tpText(" · Each file can be up to 1 GiB.");return;}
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
    reading=true;submit.disabled=true;clear.disabled=true;
    for(const input of uploadBox.querySelectorAll('[type=file]')) input.disabled=true;
    try {
      let response;
      for (const [i,batch] of batches.entries()){
        status.textContent=window.tpText("Uploading · ")+(i+1)+' / '+batches.length;
        const data=new FormData();
        data.append('folder',uploadBox.elements.folder.value);
        for (const {kind,path,file} of batch){
          if(file) data.append(kind,file,path);
          else data.append(kind,path);
        }
        const chatForm=document.querySelector('#compose');
        response=await fetch(uploadBox.action,{method:'POST',body:data,headers:chatForm?{Accept:'application/json'}:{}});

        if (!response.ok) throw Error(response.status===413?window.tpText("Upload request rejected. Check the 1 GiB per-file limit and Ingress request limit."):window.tpText("Upload failed · Check for file conflicts or work in progress."));
        if(chatForm){
          const {storage}=await response.json();
          chatForm.dataset.space=storage;
          uploadBox.action='/storage/'+storage+'/files';
        }
        for(const {path,file} of batch) (file?pending:dirs).delete(path);
      }
      if (!uploadBox.closest('dialog')) {location.assign(response.url);return;}
      status.textContent=window.tpText("Upload complete · Use @ to find files.");
    } catch(error) {status.textContent=error.message+window.tpText(" Remaining files: {count}").replace("{count}", pending.size);}
    finally {
      reading=false;submit.disabled=!(pending.size || dirs.size);clear.disabled=false;clear.hidden=!(pending.size || dirs.size);
      for(const input of uploadBox.querySelectorAll('[type=file]')) input.disabled=false;
    }
  };
  document.querySelector('#show-upload')?.addEventListener('click',()=>document.querySelector('#chat-upload').showModal());
  document.querySelector('#dismiss-upload')?.addEventListener('click',()=>document.querySelector('#chat-upload').close());
}
