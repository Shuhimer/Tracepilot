const cleanupForm = document.querySelector('form[action$="/cleanup"]');
function updateSelection() {
  cleanupForm.querySelector('button').disabled = !cleanupForm.elements.confirm.checked ||
    !cleanupForm.querySelector('[name=selected]:checked');
}
cleanupForm.addEventListener('change', updateSelection);
updateSelection();
