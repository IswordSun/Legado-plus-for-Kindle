(() => {
  if (window.top !== window || !document.querySelector('meta[name="device-approval"][content="approved"]')) return;
  const api = globalThis.browser ?? chrome;
  api.runtime.sendMessage({type: 'complete'}).catch(() => {});
})();
