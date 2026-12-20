const uploadBox=document.querySelector('.upload-box');
if (uploadBox) {
  const pending=new Map();
  const dirs=new Set();
  const list=uploadBox.querySelector('.upload-pending');
  let duplicate = '';
  const status=uploadBox.querySelector('[role=status]');
  const submit=uploadBox.querySelector('[type=submit]');
  const clear=uploadBox.querySelector('.upload-clear');
  let reading=false;
  function summary() {
    list.replaceChildren();
    for (const [path, file] of pending) {
      const item = document.createElement('li');
      const name = document.createElement('span');
      name.textContent = path + ' (' + file.size.toLocaleString() + ' bytes)';
      const rename = document.createElement('button');
      rename.type = 'button';
      rename.textContent = window.tpText('Rename');
      rename.setAttribute('aria-label', window.tpText('Rename') + ' ' + path);
      rename.disabled = reading;
      rename.onclick = () => {
        const slash = path.lastIndexOf('/');
        const prefix = slash < 0 ? '' : path.slice(0, slash + 1);
        const name = window.prompt(window.tpText('Name'), path.slice(slash + 1));
        if (name === null || name === path.slice(slash + 1)) return;
        if (!name || name === '.' || name === '..' || /[\\/\x00-\x1f]/.test(name) || new TextEncoder().encode(name).length > 255) {
          status.textContent = window.tpText('Invalid file name.');
          return;
        }
        const next = prefix + name;
        if (pending.has(next)) {
          status.textContent = window.tpText('A file with this path is already selected. Remove it before selecting another.') + ' ' + next;
          return;
        }
        pending.delete(path);
        pending.set(next, file);
        duplicate = '';
        summary();
      };
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.textContent = window.tpText('Remove');
      remove.setAttribute('aria-label', window.tpText('Remove') + ' ' + path);
      remove.disabled = reading;
      remove.onclick = () => { pending.delete(path); duplicate = ''; summary(); };
      item.append(name, rename, remove);
      list.append(item);
    }
    status.textContent=duplicate ? window.tpText('A file with this path is already selected. Remove it before selecting another.') + ' ' + duplicate : pending.size+window.tpText(" files · ")+dirs.size+window.tpText(" folders selected");
    submit.disabled=reading || !!duplicate || !(pending.size || dirs.size);
    clear.hidden=!(pending.size || dirs.size);
  }
  clear.onclick=()=>{
    pending.clear();dirs.clear();duplicate = '';summary();
    status.textContent=window.tpText('Drop files and folders here. Maximum 1 GiB per file.');
  };
  function addFile(path, file) {
    if (pending.has(path)) { duplicate = path; return; }
    pending.set(path, file);
  }
  for (const input of uploadBox.querySelectorAll('[type=file]')) {
    input.onchange=()=>{
      for (const file of input.files) {
        const path=file.webkitRelativePath || file.name;
        addFile(path,file);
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
      addFile(path,await new Promise((ok,fail)=>entry.file(ok,fail)));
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
        else for (const file of e.dataTransfer.files) addFile(file.name,file);
      } catch {status.textContent=window.tpText("Could not read the folder. Select it again.");return;}
      finally {reading=false;submit.disabled=!(pending.size || dirs.size);clear.disabled=false;clear.hidden=!(pending.size || dirs.size);}
      summary();
    };
  }
  uploadBox.onsubmit=async e=>{
    e.preventDefault();
    if (reading || duplicate || !(pending.size || dirs.size)) return;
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
        const paths = batch.filter(entry => entry.file).map(entry => entry.path);
        const check = await fetch(uploadBox.action + '/check', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({folder: uploadBox.elements.folder.value, paths})
        });
        if (!check.ok) throw Error(window.tpText("Upload failed · Check for file conflicts or work in progress."));
        const replacements = (await check.json()).conflicts;
        if (Object.keys(replacements).length && !window.confirm(
          window.tpText("Replace existing files?") + '\n' + Object.keys(replacements).join('\n')
        )) throw Error(window.tpText("Upload canceled."));
        status.textContent=window.tpText("Uploading · ")+(i+1)+' / '+batches.length;
        const data=new FormData();
        data.append('folder',uploadBox.elements.folder.value);
        data.append('replacements', JSON.stringify(replacements));
        for (const {kind,path,file} of batch){
          if(file) data.append(kind,file,path);
          else data.append(kind,path);
        }
        const chatForm=document.querySelector('#compose');
        response=await fetch(uploadBox.action,{method:'POST',body:data,headers:chatForm?{Accept:'application/json'}:{}});
        if (response.status===507) throw Error(window.tpText('Storage limit exceeded. Free up space or contact an administrator.'));

        if (!response.ok) throw Error(response.status===413?window.tpText("Upload request rejected. Check the 1 GiB per-file limit and Ingress request limit."):window.tpText("Upload failed · Check for file conflicts or work in progress."));
        if(chatForm){
          const {storage, storage_name}=await response.json();
          chatForm.dataset.space=storage;
          const link = document.querySelector('#composer-workspace-link');
          if (link) {
            link.href = '/storage/' + encodeURIComponent(storage);
            link.querySelector('span').textContent = storage_name;
            link.hidden = false;
          }
          if (!chatForm.querySelector('[name=storage]') && chatForm.action.endsWith('/sessions')) {
            const field = document.createElement('input');
            field.type = 'hidden'; field.name = 'storage'; field.value = storage;
            chatForm.append(field);
          }
          uploadBox.action='/storage/'+storage+'/files';
          const target = uploadBox.querySelector('.upload-target');
          if (target) target.textContent = window.tpText('Destination') + ' · ' + storage_name;
        }
        for(const {path,file} of batch) (file?pending:dirs).delete(path);
      }
      if (!uploadBox.closest('dialog')) {location.assign(response.url);return;}
      summary();
      status.textContent=window.tpText("Upload complete · Use @ to find files.");
    } catch(error) {status.textContent=error.message+window.tpText(" Remaining files: {count}").replace("{count}", pending.size);}
    finally {
      reading=false;
      const message = status.textContent;
      summary();
      status.textContent = message;
      clear.disabled=false;
      for(const input of uploadBox.querySelectorAll('[type=file]')) input.disabled=false;
    }
  };
  document.querySelector('#show-upload')?.addEventListener('click',()=>document.querySelector('#chat-upload').showModal());
  document.querySelector('#dismiss-upload')?.addEventListener('click',()=>document.querySelector('#chat-upload').close());
}
