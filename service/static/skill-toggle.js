for (const form of document.querySelectorAll('.skill-toggle')) {
  const checkbox = form.elements.enabled;
  const status = form.querySelector('[role=status]');
  form.querySelector('button').hidden = true;
  checkbox.addEventListener('change', async () => {
    const data = new FormData(form);
    checkbox.disabled = true;
    status.textContent = window.tpText('Saving…');
    try {
      const response = await fetch(location.href, {method: 'POST', body: data});
      if (!response.ok || !response.redirected) throw Error();
      status.textContent = window.tpText('Changes saved.');
    } catch {
      checkbox.checked = !checkbox.checked;
      status.textContent = window.tpText('Could not confirm the change. Reload to check the saved setting.');
    } finally {
      checkbox.disabled = false;
    }
  });
}
