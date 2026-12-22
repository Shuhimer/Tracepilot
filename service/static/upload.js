const uploadBox=document.querySelector('.upload-box');
if (uploadBox) {
  const pending=new Map();
  const dirs=new Set();
  const list=uploadBox.querySelector('.upload-pending');
  let duplicate = '';
  const status=uploadBox.querySelector('[role=status]');
  const submit=uploadBox.querySelector('[type=submit]');
  const clear=uploadBox.querySelector('.upload-clear');
  const meter=uploadBox.querySelector('progress');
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
  const failed=()=>Error(window.tpText("Upload failed · Check for file conflicts or work in progress."));
  const patience=5*60*1000;
  // Repeating these requests is safe. Keep trying while a server is replaced or the network is away.
  async function insist(url,options,alive){
    for (let wait=1000;;wait=Math.min(wait*2,15000)){
      let response;
      try {response=await fetch(url,{...options,signal:AbortSignal.timeout(240000)});} catch {}
      if (response && ![408,429,500,502,503,504].includes(response.status)) {alive.at=Date.now();return response;}
      if (Date.now()-alive.at>patience) throw Error(window.tpText("The connection was lost. Choose Upload to continue where it stopped."));
      status.textContent=window.tpText("Connection lost · Trying again. Received data is kept.");
      await new Promise(done=>{
        const next=()=>{clearTimeout(timer);window.removeEventListener('online',next);done();};
        const timer=setTimeout(next,wait);
        window.addEventListener('online',next);
      });
    }
  }
  async function refuse(response){
    if (response.status===507) throw Error(window.tpText('Storage limit exceeded. Free up space or contact an administrator.'));
    if (response.status===413) throw Error(window.tpText("Upload request rejected. Check the 1 GiB per-file limit and Ingress request limit."));
    throw failed();
  }
  const partSize=5*1024*1024;
  // Read one part at a time. Without Web Crypto a new selection starts a fresh upload.
  async function manifest(file){
    if (!window.crypto?.subtle) return null;
    const hashes=[];
    for (let pos=0;pos<file.size;pos+=partSize){
      const bytes=await file.slice(pos,pos+partSize).arrayBuffer();
      const hash=await crypto.subtle.digest('SHA-256',bytes);
      hashes.push(Array.from(new Uint8Array(hash),byte=>byte.toString(16).padStart(2,'0')).join(''));
    }
    return hashes;
  }
  // A large file arrives in parts. The server knows how much it has, also after this page was reloaded.
  async function sendParts(path,file,replacement,label){
    let partHashes;
    try {partHashes=await manifest(file);}
    catch {throw Error(window.tpText("The file changed or can no longer be read. Select it again."));}
    const alive={at:Date.now()};
    const post=(url,data)=>insist(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...data,replacement})},alive);
    let response=await post(uploadBox.action.replace(/\/files$/,'/uploads'),
      {folder:uploadBox.elements.folder.value,path,partHashes,size:file.size,modified:Math.max(0,file.lastModified)});
    if (!response.ok) await refuse(response);
    let state=await response.json();
    const url='/storage/'+state.storage+'/uploads/'+state.id;
    meter.hidden=false;
    for (let repeats=0;;){
      meter.value=state.received/file.size;
      if (state.received===file.size) break;
      let part;
      try {part=await file.slice(state.received,state.received+state.part).arrayBuffer();}
      catch {throw Error(window.tpText("The file changed or can no longer be read. Select it again."));}
      response=await insist(url+'?offset='+state.received,{method:'PUT',headers:{'Content-Type':'application/octet-stream'},body:part},alive);
      status.textContent=label;
      // 409 reports what the server already has, for example when only its answer was lost.
      if (response.status===422) throw Error(window.tpText("The file changed or can no longer be read. Select it again."));
      if (!response.ok && (response.status!==409 || ++repeats>50)) await refuse(response);
      if (response.ok) repeats=0;
      state=await response.json();
    }
    response=await post(url+'/complete',{});
    if (!response.ok) await refuse(response);
    return response;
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
      if (file?.size>partSize) {batches.push([{kind,path,file,large:true}]);return;}
      if (entries.length && (bytes+size>partSize || entries.length>=200)){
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
        const check = await insist(uploadBox.action + '/check', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({folder: uploadBox.elements.folder.value, paths})
        }, {at: Date.now()});
        if (!check.ok) throw failed();
        const replacements = (await check.json()).conflicts;
        if (Object.keys(replacements).length && !window.confirm(
          window.tpText("Replace existing files?") + '\n' + Object.keys(replacements).join('\n')
        )) throw Error(window.tpText("Upload canceled."));
        const label=window.tpText("Uploading · ")+(i+1)+' / '+batches.length;
        status.textContent=label;
        if (batch[0].large) {
          const [{path,file}]=batch;
          response=await sendParts(path,file,replacements[path],label);
        } else {
          const data=new FormData();
          data.append('folder',uploadBox.elements.folder.value);
          data.append('replacements', JSON.stringify(replacements));
          for (const {kind,path,file} of batch){
            if(file) data.append(kind,file,path);
            else data.append(kind,path);
          }
          response=await fetch(uploadBox.action,{method:'POST',body:data,headers:{Accept:'application/json'}});
          if (!response.ok) await refuse(response);
        }
        meter.hidden=true;
        const chatForm=document.querySelector('#compose');
        const {storage, storage_name}=await response.json();
        if(chatForm){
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
      if (!uploadBox.closest('dialog')) {
        const folder=uploadBox.elements.folder.value;
        location.assign(uploadBox.action.replace(/\/files$/,'')+(folder?'?folder='+encodeURIComponent(folder):''));
        return;
      }
      summary();
      status.textContent=window.tpText("Upload complete · Use @ to find files.");
    } catch(error) {status.textContent=error.message+window.tpText(" Remaining files: {count}").replace("{count}", pending.size);}
    finally {
      reading=false;
      meter.hidden=true;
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
