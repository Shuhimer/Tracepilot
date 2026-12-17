(() => {
  window.tpText = english => window.tpMessages?.[english] ?? english;

  document.addEventListener('change', event => {
    if (event.target.id !== 'ui-language') return;
    const value = event.target.value;
    if (!['auto', 'en', 'ko', 'ja'].includes(value)) return;
    const age = value === 'auto' ? 0 : 31536000;
    const secure = location.protocol === 'https:' ? '; Secure' : '';
    document.cookie = 'tp_lang=' + value + '; Path=/; SameSite=Lax; Max-Age=' + age + secure;
    location.reload();
  });
})();

window.tpFormatTimes = (root) => {
  const times = root.querySelectorAll('time[data-local-time]');
  if (!times.length) return;
  const format = new Intl.DateTimeFormat(document.documentElement.lang, {
    year:'numeric', month:'short', day:'numeric', hour:'2-digit', minute:'2-digit', timeZoneName:'short'
  });
  for (const time of times) time.textContent = format.format(new Date(time.dateTime));
};
document.addEventListener('DOMContentLoaded', () => window.tpFormatTimes(document));
