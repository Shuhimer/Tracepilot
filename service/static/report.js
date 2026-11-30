let plotLibrary;
function loadPlotLibrary(url) {
  if (!plotLibrary) {
    plotLibrary = new Promise((resolve,reject) => {
      const script = document.createElement('script');
      script.onload = () => resolve(window.Plotly);
      script.onerror = () => {plotLibrary=null;reject(new Error());};
      script.src=url;
      document.head.append(script);
    });
  }
  return plotLibrary;
}
async function drawReportPlot(node) {
  node.dataset.ready='yes';
  try {
    const library=await loadPlotLibrary(node.dataset.library);
    if (!node.isConnected) return;
    const spec=JSON.parse(node.dataset.spec);
    const layout={margin:{t:12,r:20,b:54,l:68},height:300,autosize:true,showlegend:false,
      paper_bgcolor:'transparent',plot_bgcolor:'transparent',xaxis:spec.xaxis,yaxis:spec.yaxis};
    const options={displayModeBar:false,displaylogo:false};
    function palette() {
      const style=getComputedStyle(document.body);
      const border='rgba(128,128,144,.25)';
      return {'font.color':style.color,'xaxis.gridcolor':border,'yaxis.gridcolor':border};
    }
    layout.font={color:getComputedStyle(document.body).color};
    layout.xaxis.gridcolor=layout.yaxis.gridcolor='rgba(128,128,144,.25)';
    layout.colorway=['#737cdb','#3c9b94','#cd865b','#9b70ae','#a69955','#658bb0'];
    await library.newPlot(node,[spec.trace],layout,options);
    if (!node.isConnected) {library.purge(node);return;}
    if (node.closest('#artifact-content') && ['scatter','bar','pie'].includes(spec.trace.type)) {
      node.on('plotly_click',event=>{
        const point=event.points?.[0];
        if (!point) return;
        const detail=spec.trace.type==='pie'?[point.label,point.value]:[point.x,point.y];
        node.dispatchEvent(new CustomEvent('report-point',{bubbles:true,detail:detail.join(' · ')}));
      });
    }
    const resize=new ResizeObserver(()=>{if(node.clientWidth) library.Plots.resize(node);});
    resize.observe(node);
    const recolor=()=>library.relayout(node,palette());
    const theme=new MutationObserver(recolor);
    theme.observe(document.documentElement,{attributes:true,attributeFilter:['data-theme']});
    const system=matchMedia('(prefers-color-scheme: dark)');
    system.addEventListener('change',recolor);
    const detach=new MutationObserver(()=>{
      if(node.isConnected) return;
      resize.disconnect();theme.disconnect();detach.disconnect();
      system.removeEventListener('change',recolor);library.purge(node);
    });
    detach.observe(document.body,{childList:true,subtree:true});
  } catch {
    node.textContent=window.tpText("Could not load the chart. See the table below for the data.");
  }
}
function prepareReports(root) {
for (const node of root.querySelectorAll('.plot:not([data-ready])')) drawReportPlot(node);
for (const input of root.querySelectorAll('.row-search:not([data-ready])')) {
  input.dataset.ready = 'yes';
  const table = input.parentElement.previousElementSibling.querySelector('table');
  const body = table.tBodies[0];
  const count=input.parentElement.nextElementSibling;
  input.oninput = () => {
    const query = input.value.toLocaleLowerCase();
    for (const row of body.rows) {
      const matches = Array.from(row.cells).some(cell =>
        !cell.classList.contains('row-action') && cell.textContent.toLocaleLowerCase().includes(query));
      row.hidden = Boolean(query) && !matches;
    }
    count.textContent=query ? [...body.rows].filter(row=>!row.hidden).length+window.tpText(" rows match") : '';
  };
  input.oninput();
  Array.from(table.tHead.rows[0].cells).forEach((cell, index) => {
    const button = document.createElement('button');
    button.textContent = cell.textContent;
    cell.replaceChildren(button);
    let direction = 1;
    button.onclick = () => {
      const rows = Array.from(body.rows);
      rows.sort((a,b) => direction * a.cells[index].textContent.localeCompare(b.cells[index].textContent, 'ko', {numeric:true}));
      for (const header of cell.parentElement.cells) header.removeAttribute('aria-sort');
      cell.setAttribute('aria-sort',direction===1?'ascending':'descending');
      body.append(...rows);
      direction *= -1;
    };
  });
}
for (const table of root.querySelectorAll('table:not([data-chart])')) {
  if(table.closest('.prose, .markdown-doc')) continue;
  table.dataset.chart = 'yes';
  const rows = Array.from(table.tBodies[0].rows);
  if (!rows.length || !rows.every(r => r.cells.length >= 2 && r.cells[1].textContent.trim() && Number.isFinite(Number(r.cells[1].textContent)))) continue;
  const sample = rows.slice(0,20);
  const max = Math.max(1,...sample.map(r=>Math.abs(Number(r.cells[1].textContent))));
  const chart = document.createElement('figure');
  const caption = document.createElement('figcaption');
  caption.textContent = table.tHead.rows[0].cells[1].textContent + window.tpText(" · Showing first ") + sample.length + window.tpText(" rows");
  chart.append(caption);
  for (const row of sample) {
    const line = document.createElement('div');
    const bar = document.createElement('meter');
    bar.min = 0; bar.max = max; bar.value = Math.abs(Number(row.cells[1].textContent));
    line.append(row.cells[0].textContent + ' ',bar,' ' + row.cells[1].textContent);
    chart.append(line);
  }
  table.parentElement.before(chart);
}
}
prepareReports(document);
