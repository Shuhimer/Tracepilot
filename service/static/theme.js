const themeKey = 'workspace.theme';
function applyTheme(value) {
  const theme = ['dark', 'light'].includes(value) ? value : 'system';
  document.documentElement.dataset.theme = theme;
  const picker = document.querySelector('#theme');
  if (picker) picker.value = theme;
}
try { applyTheme(localStorage.getItem(themeKey)); } catch { applyTheme('system'); }
document.addEventListener('DOMContentLoaded', () => {
  const picker = document.querySelector('#theme');
  picker.value = document.documentElement.dataset.theme;
  picker.addEventListener('change', () => {
    applyTheme(picker.value);
    try { localStorage.setItem(themeKey, picker.value); } catch {}
  });
});
window.addEventListener('storage', event => {
  if (event.key === themeKey || event.key === null) applyTheme(event.newValue);
});
