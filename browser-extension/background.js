// The lab site publishes a non-secret request ID on its consent and result
// pages. Only a completion in the tab we opened can resume the original tab.
const api = globalThis.browser ?? chrome;
const lifetime = 150000;
const completing = new Set();
const key = id => 'approval-' + id;
const isPortal = value => /^http:\/\/127\.0\.0\.1:\d+\/(?:#\d{8})?$/.test(value);
const isRequest = value =>
  /^https:\/\/login\.example\.invalid:\d+\/device\/authorize\?request=[0-9a-f]{32}$/.test(value);

async function handle(message, sender) {
  if (!sender.tab || sender.frameId !== 0 || sender.id !== api.runtime.id) return false;
  const id = sender.tab.id;
  if (message.type === 'begin') {
    if (!isPortal(sender.url) || !isRequest(message.request) ||
        !/^[0-9a-f-]{36}$/.test(message.page)) return false;
    const target = new URL(message.request);
    target.pathname = '/device/complete';
    const child = await api.tabs.create({url: 'about:blank', active: false});
    try {
      await api.storage.session.set({[key(child.id)]: {
        portal: id, page: message.page, expected: target.href, expires: Date.now() + lifetime
      }});
      await api.tabs.update(child.id, {url: message.request, active: true});
      return true;
    } catch (err) {
      await api.storage.session.remove(key(child.id));
      await api.tabs.remove(child.id).catch(() => {});
      throw err;
    }
  }
  if (message.type !== 'complete' || completing.has(id)) return false;
  // storage.session has no atomic get-and-delete. Claim before the first await.
  completing.add(id);
  try {
    const task = (await api.storage.session.get(key(id)))[key(id)];
    if (!task || sender.url !== task.expected) return false;
    await api.storage.session.remove(key(id));
    if (Date.now() >= task.expires) return false;
    return await api.tabs.sendMessage(task.portal, {type: 'approved', page: task.page}, {frameId: 0});
  } finally {
    completing.delete(id);
  }
}

api.runtime.onMessage.addListener((message, sender, reply) => {
  handle(message, sender).then(reply, () => reply(false));
  return true;
});

api.tabs.onRemoved.addListener(async id => {
  const records = await api.storage.session.get(null);
  const stale = Object.keys(records).filter(k =>
    k === key(id) || records[k].portal === id || records[k].expires <= Date.now());
  if (stale.length) await api.storage.session.remove(stale);
  const closed = records[key(id)];
  if (closed) {
    await api.tabs.sendMessage(closed.portal, {type: 'cancelled', page: closed.page}, {frameId: 0})
      .catch(() => {});
  }
});
