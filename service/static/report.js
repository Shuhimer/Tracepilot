function prepareReports(root) {
for (const input of root.querySelectorAll('.row-search:not([data-ready])')) {
  input.dataset.ready = 'yes';
  const table = input.parentElement.previousElementSibling.querySelector('table');
  const body = table.tBodies[0];
  input.oninput = () => {
    const query = input.value.toLocaleLowerCase();
    for (const row of body.rows) row.hidden = !row.textContent.toLocaleLowerCase().includes(query);
  };
  Array.from(table.tHead.rows[0].cells).forEach((cell, index) => {
    const button = document.createElement('button');
    button.textContent = cell.textContent;
    cell.replaceChildren(button);
    let direction = 1;
    button.onclick = () => {
      const rows = Array.from(body.rows);
      rows.sort((a,b) => direction * a.cells[index].textContent.localeCompare(b.cells[index].textContent, 'ko', {numeric:true}));
      body.append(...rows);
      direction *= -1;
    };
  });
}
for (const table of root.querySelectorAll('table:not([data-chart])')) {
  table.dataset.chart = 'yes';
  const rows = Array.from(table.tBodies[0].rows);
  if (!rows.length || !rows.every(r => r.cells.length >= 2 && r.cells[1].textContent.trim() && Number.isFinite(Number(r.cells[1].textContent)))) continue;
  const sample = rows.slice(0,20);
  const max = Math.max(1,...sample.map(r=>Math.abs(Number(r.cells[1].textContent))));
  const chart = document.createElement('figure');
  const caption = document.createElement('figcaption');
  caption.textContent = table.tHead.rows[0].cells[1].textContent + ' · 상위 표시 ' + sample.length + '행';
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
