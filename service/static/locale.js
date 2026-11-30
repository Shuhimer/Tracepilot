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
