(() => {
  const api = globalThis.browser ?? chrome;
  const open = document.querySelector('a#open[rel~="noreferrer"]');
  const confirm = document.querySelector('button#confirm');
  const hint = document.getElementById('instructions');
  if (!open || !confirm || !hint || !document.querySelector('form#pair')) return;

  let page, request, expires;
  function setup() {
    page = null;
    if (open.hidden || !/^https:\/\/login\.example\.invalid:\d+\/device\/authorize\?request=[0-9a-f]{32}$/.test(open.href)) {
      open.removeAttribute('data-assisted');
      return;
    }
    open.dataset.assisted = 'ready';
    open.textContent = '前往网站授权 ↗';
    hint.textContent = '在新页面登录并允许这台 Kindle。确认后将自动通知设备，登录结果请在 Kindle 上查看。';
    confirm.textContent = '手动检查授权';
  }
  open.addEventListener('click', async event => {
    if (open.dataset.assisted !== 'ready') return;
    if (!event.isTrusted || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey) return;
    event.preventDefault();
    if (page && Date.now() < expires) return;
    request = open.href;
    page = crypto.randomUUID();
    expires = Date.now() + 150000;
    hint.textContent = '正在等待网站授权。完成后将自动通知 Kindle。';
    const ok = await api.runtime.sendMessage({type: 'begin', page, request}).catch(() => false);
    if (!ok) {
      page = null;
      hint.textContent = '无法自动通知。请重新打开授权页，或在网站授权后手动检查。';
      open.removeAttribute('data-assisted');
    }
  });
  api.runtime.onMessage.addListener((message, sender, reply) => {
    if (sender.id !== api.runtime.id || !page || message.page !== page ||
        Date.now() >= expires || request !== open.href || open.hidden || confirm.disabled ||
        !confirm.getClientRects().length) {
      reply(false);
      return;
    }
    if (message.type === 'cancelled') {
      page = null;
      hint.textContent = '授权页已关闭。可以重新打开，或在已经授权后手动检查。';
      reply(true);
      return;
    }
    if (message.type !== 'approved') return;
    page = null;
    confirm.click();
    reply(true);
  });
  new MutationObserver(setup).observe(open, {attributes:true, attributeFilter:['href','hidden']});
  setup();
})();
