(() => {
  const form=document.querySelector('#compose');
  const input=form.elements.prompt;
  const menu=document.querySelector('#suggestions');
  const commands=[
    ['/chart','차트 만들기','차트를 만들어 줘. 시각화할 내용: '],
    ['/report','보고서 만들기','보고서를 만들어 줘. 분석 주제: '],
    ['/files','파일 찾기','@']
  ];
  let start=0, index=0, choices=[], sequence=0;
  function hide(){menu.hidden=true;sequence++;}
  function highlight(){
    [...menu.querySelectorAll('button')].forEach((button,i)=>button.classList.toggle('active',i===index));
    menu.children[index]?.scrollIntoView({block:'nearest'});
  }
  function choose(i){
    const item=choices[i];
    if (!item) return;
    input.setRangeText(item[2],start,input.selectionStart,'end');
    input.focus();
    input.dispatchEvent(new Event('input',{bubbles:true}));
  }
  async function suggest(){
    const ticket=++sequence;
    const before=input.value.slice(0,input.selectionStart);
    const match=before.match(/(?:^|\s)(@)([^@“”\n]*)$/) || before.match(/(?:^|\s)(\/)([^\s/]*)$/);
    if (!match) {hide();return;}
    start=input.selectionStart-match[2].length-1;
    let info='';
    if(match[1]==='/'){
      choices=commands.filter(item=>item[0].includes(match[2].toLowerCase()) || item[1].includes(match[2]));
    } else {
      choices=[];
      if (!form.dataset.space) info='왼쪽 상단에서 파일이 있는 워크스페이스를 연결하세요.';
      else {
        menu.textContent='파일 검색 중…';menu.hidden=false;
        try {
          const r=await fetch('/storage/'+form.dataset.space+'/search?q='+encodeURIComponent(match[2]));
          if (!r.ok) throw Error();
          const paths=await r.json();
          if(ticket!==sequence) return;
          choices=paths.map(path=>[path,'','@“'+path+'” ']);
        } catch {if(ticket!==sequence)return;info='파일 목록을 불러오지 못했습니다.';}
      }
    }
    index=0;menu.replaceChildren();
    for (const [i,[label,desc]] of choices.entries()){
      const b=document.createElement('button');b.type='button';b.textContent=[label,desc].filter(Boolean).join('　');
      b.onmousedown=e=>e.preventDefault();b.onclick=()=>choose(i);menu.append(b);
    }
    if(!choices.length) menu.textContent=info || '일치하는 항목이 없습니다.';
    menu.hidden=false;
    if(choices.length) menu.firstChild.classList.add('active');
  }
  input.addEventListener('input',suggest);
  input.addEventListener('keydown',e=>{
    if(menu.hidden || e.isComposing || e.keyCode===229) return;
    if(e.key==='Escape'){hide();return;}
    if(!choices.length || e.shiftKey || e.altKey || e.ctrlKey || e.metaKey)return;
    if(['ArrowDown','ArrowUp','Enter','Tab'].includes(e.key)){
      e.preventDefault();e.stopImmediatePropagation();
      if(e.key==='ArrowDown' || e.key==='ArrowUp'){
        index=(index+(e.key==='ArrowDown'?1:-1)+choices.length)%choices.length;highlight();
      } else choose(index);
    }
  },true);
  for(const b of form.querySelectorAll('[data-token]')) b.onclick=()=>{
    const pad=input.selectionStart && !/\s/.test(input.value[input.selectionStart-1])?' ':'';
    input.setRangeText(pad+b.dataset.token,input.selectionStart,input.selectionEnd,'end');
    input.focus();input.dispatchEvent(new Event('input',{bubbles:true}));
  };
  document.addEventListener('pointerdown',e=>{if(!form.contains(e.target))hide();});
})();
