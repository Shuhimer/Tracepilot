const deletionDialog = document.querySelector('#delete-workspace');
const deletionForm = deletionDialog.querySelector('form');
const confirmation = deletionForm.elements.confirm_name;
const submitDeletion = deletionForm.querySelector('[type=submit]');
const deletionError = deletionForm.querySelector('[role=alert]');
let submitting = false;

document.querySelectorAll('.workspace-remove').forEach(button => {
  button.addEventListener('click', () => {
    const pending = button.dataset.pending === '1';
    const action = window.tpText(pending ? 'Retry cleanup' : 'Delete workspace');
    deletionDialog.querySelector('h2').textContent = action;
    deletionDialog.querySelector('[data-impact]').hidden = pending;
    submitDeletion.textContent = action;
    deletionForm.action = button.dataset.url;
    deletionForm.dataset.returnTo = button.dataset.returnTo || '';
    deletionDialog.querySelector('[data-field=name]').textContent = button.dataset.name;
    deletionDialog.querySelector('[data-field=owner]').textContent = button.dataset.owner;
    deletionForm.reset();
    submitDeletion.disabled = true;
    deletionError.textContent = '';
    deletionDialog.showModal();
    confirmation.focus();
  });
});

function matchesWorkspace() {
  return confirmation.value === deletionDialog.querySelector('[data-field=name]').textContent;
}
confirmation.addEventListener('input', () => { submitDeletion.disabled = submitting || !matchesWorkspace(); });
deletionDialog.querySelector('[data-cancel]').addEventListener('click', () => deletionDialog.close());
deletionDialog.addEventListener('cancel', event => { if (submitting) event.preventDefault(); });
deletionForm.addEventListener('submit', async event => {
  event.preventDefault();
  if (submitting || !matchesWorkspace()) return;
  submitting = true;
  confirmation.readOnly = true;
  submitDeletion.disabled = true;
  const cancel = deletionDialog.querySelector('[data-cancel]');
  cancel.disabled = true;
  deletionError.textContent = '';
  try {
    const response = await fetch(deletionForm.action, {method:'POST', body:new FormData(deletionForm)});
    if (response.ok) {
      location.assign(deletionForm.dataset.returnTo || location.href);
      return;
    }
    const errors = {
      400: 'The workspace name has changed. Refresh the list and try again.',
      403: 'You do not have permission to delete this workspace.',
      409: 'This workspace is busy. Try again after the analysis or other changes finish.',
      503: 'File cleanup is pending. Retry cleanup from the workspace list.'
    };
    deletionError.textContent = window.tpText(errors[response.status] || 'Refresh the workspace list and try again.');
  } catch {
    deletionError.textContent = window.tpText('Refresh the workspace list and try again.');
  } finally {
    submitting = false;
    confirmation.readOnly = false;
    cancel.disabled = false;
    submitDeletion.disabled = !matchesWorkspace();
  }
});
