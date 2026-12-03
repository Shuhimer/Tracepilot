const bulkForm = document.querySelector('#bulk-cleanup');
const bulkOpen = document.querySelector('#bulk-open');
if (bulkOpen) {
  const bulkDialog = document.querySelector('#bulk-confirm');
  const countInput = document.querySelector('#bulk-count-input');
  const countDisplay = document.querySelector('#selection-count');
  const confirmCount = document.querySelector('#bulk-confirm-count');
  const bulkSubmit = bulkDialog.querySelector('[data-submit]');
  const selected = () => bulkForm.querySelectorAll('input[name=selected]:checked');
  const selectAll = document.querySelector('#select-all-visible');
  let confirmed = false;
  const countText = count => window.tpText('Selected workspaces: {count}').replace('{count}', count);
  const updateSelection = () => {
    const count = selected().length;
    countDisplay.textContent = count ? countText(count) : window.tpText('No workspaces selected');
    if (count > 100) countDisplay.textContent += ' · ' + window.tpText('Select no more than 100 workspaces at a time.');
    bulkOpen.disabled = count === 0 || count > 100;
    const total = bulkForm.querySelectorAll('input[name=selected]').length;
    selectAll.checked = total > 0 && count === total;
    selectAll.indeterminate = count > 0 && count < total;
    selectAll.disabled = total === 0;
  };
  bulkForm.addEventListener('change', event => {
    if (event.target === selectAll) {
      bulkForm.querySelectorAll('input[name=selected]').forEach(input => { input.checked = selectAll.checked; });
    }
    updateSelection();
  });
  bulkForm.addEventListener('submit', event => {
    if (!confirmed) {
      event.preventDefault();
      if (!bulkOpen.disabled) bulkOpen.click();
    }
  });
  updateSelection();
  bulkOpen.addEventListener('click', () => {
    confirmCount.textContent = countText(selected().length);
    countInput.value = '';
    bulkSubmit.disabled = true;
    bulkDialog.showModal();
    countInput.focus();
  });
  countInput.addEventListener('input', () => {
    bulkSubmit.disabled = countInput.value !== String(selected().length) || !selected().length;
  });
  countInput.addEventListener('keydown', event => {
    if (event.key === 'Enter' && !bulkSubmit.disabled) { event.preventDefault(); bulkSubmit.click(); }
  });
  bulkDialog.querySelector('[data-cancel]').addEventListener('click', () => bulkDialog.close());
  bulkSubmit.addEventListener('click', () => {
    if (countInput.value !== String(selected().length) || !selected().length) return;
    bulkSubmit.disabled = true;
    confirmed = true;
    bulkForm.requestSubmit();
  });
}
