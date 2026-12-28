// Run with node --test tests/browser_extension_test.mjs. No browser or network.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

const source = name => readFileSync(new URL('../browser-extension/' + name, import.meta.url), 'utf8');
const background = source('background.js');
const portal = 'http://127.0.0.1:41001/';
const request = 'https://login.example.invalid:41002/device/authorize?request=' + 'a'.repeat(32);
const complete = request.replace('/authorize', '/complete');
const page = '38257456-48c3-47c7-ac6a-d82188c3e194';
const begin = {type: 'begin', page, request};
const sender = (id, url) => ({id: 'local-test', tab: {id}, frameId: 0, url});

function fixture() {
  const records = {}, tabs = new Map(), messages = [];
  let listener, removed, now = 0, nextTab = 10;
  const api = {
    runtime: {id: 'local-test', onMessage: {addListener(fn) { listener = fn; }}},
    storage: {session: {
      async get(keys) {
        if (keys == null) return structuredClone(records);
        return structuredClone(Object.fromEntries([keys].flat().filter(k => k in records).map(k => [k, records[k]])));
      },
      async set(data) { Object.assign(records, structuredClone(data)); },
      async remove(keys) { for (const k of [keys].flat()) delete records[k]; }
    }},
    tabs: {
      onRemoved: {addListener(fn) { removed = fn; }},
      async create({url}) { const id = nextTab++; tabs.set(id, url); return {id}; },
      async update(id, {url}) { tabs.set(id, url); },
      async remove(id) { tabs.delete(id); await removed(id); },
      async sendMessage(...args) { messages.push(structuredClone(args)); return true; }
    }
  };
  function load(global) {
    runInNewContext(background, {[global]: api, URL, Date: {now: () => now}});
  }
  load('browser');
  function send(message, from) {
    return new Promise(resolve => assert.equal(listener(message, from, resolve), true));
  }
  return {
    load, tabs, records, messages, api, advance(ms) { now += ms; },
    start: (msg = begin, from = sender(1, portal)) => send(msg, from),
    finish: (from = sender(10, complete)) => send({type: 'complete'}, from)
  };
}

test('only local portal and test result pages can load the two scripts', () => {
  const manifest = JSON.parse(source('manifest.json'));
  assert.equal(manifest.manifest_version, 3);
  assert.deepEqual(manifest.permissions, ['storage']);
  for (const field of ['host_permissions', 'optional_permissions', 'optional_host_permissions']) {
    assert.deepEqual(manifest[field] ?? [], []);
  }
  assert.equal(manifest.externally_connectable, undefined);
  assert.deepEqual(manifest.content_scripts, [
    {matches: ['http://127.0.0.1/'], js: ['portal.js']},
    {matches: ['https://login.example.invalid/device/complete*'], js: ['complete.js']}
  ]);
});

test('unpaired senders and malformed requests cannot open a tab', async () => {
  const f = fixture();
  for (const change of [{tab: null}, {id: 'another'}, {frameId: 2}, {url: portal + 'other'},
    {url: 'http://localhost:41001/'}, {url: 'http://127.0.0.1.example.invalid:41001/'}]) {
    assert.equal(await f.start(begin, {...sender(1, portal), ...change}), false);
  }
  for (const url of [complete, request.slice(0, -1), request + '&extra=1',
    request.replace('https:', 'http:'), request.replace('login.', 'other.')]) {
    assert.equal(await f.start({...begin, request: url}), false);
  }
  assert.equal(await f.start({...begin, page: 'invalid'}), false);
  assert.equal(f.tabs.size, 0);
  assert.deepEqual(f.records, {});
});

test('only the expected tab, frame, origin, path and request can finish after a worker restart', async () => {
  const f = fixture();
  assert.equal(await f.start(), true);
  assert.equal(f.tabs.get(10), request);
  f.load('chrome');
  for (const change of [{tab: {id: 11}}, {id: 'another'}, {frameId: 1}, {url: request},
    {url: complete.replace('41002', '41003')}, {url: complete.replace('login.', 'other.')},
    {url: complete.slice(0, -1) + 'b'}, {url: complete + '#extra'}]) {
    assert.equal(await f.finish({...sender(10, complete), ...change}), false);
  }
  assert.deepEqual(f.messages, []);
  assert.equal(await f.finish(), true);
  assert.equal(await f.finish(), false);
  assert.deepEqual(f.messages, [[1, {type: 'approved', page}, {frameId: 0}]]);
  assert.deepEqual(f.records, {});
});

test('simultaneous duplicate callbacks notify the portal only once', async () => {
  const f = fixture();
  assert.equal(await f.start(), true);
  const results = await Promise.all([f.finish(), f.finish()]);
  assert.equal(results.filter(Boolean).length, 1);
  assert.equal(f.messages.length, 1);
  assert.deepEqual(f.records, {});
});

test('a callback exactly at expiry is rejected and discarded', async () => {
  const f = fixture();
  assert.equal(await f.start(), true);
  f.advance(150000);
  assert.equal(await f.finish(), false);
  assert.deepEqual(f.messages, []);
  assert.deepEqual(f.records, {});
});

test('tab cleanup expires old pairings while a newer portal stays active', async () => {
  const f = fixture();
  assert.equal(await f.start(), true);
  f.advance(1);
  assert.equal(await f.start(begin, sender(2, portal)), true);
  f.advance(149999);
  await f.api.tabs.remove(88);
  assert.equal(Object.keys(f.records).length, 1);
  assert.equal(await f.finish(sender(11, complete)), true);
  assert.deepEqual(f.messages.filter(([, msg]) => msg.type === 'approved'),
    [[2, {type: 'approved', page}, {frameId: 0}]]);
  assert.deepEqual(f.records, {});
});

test('closing either tab cancels just its pairing', async () => {
  for (const closed of [1, 10]) {
    const f = fixture();
    assert.equal(await f.start(), true);
    const second = {...begin, page: 'a' + page.slice(1), request: request.slice(0, -1) + 'b'};
    assert.equal(await f.start(second, sender(2, portal)), true);
    await f.api.tabs.remove(closed);
    assert.equal(await f.finish(), false);
    assert.equal(await f.finish(sender(11, complete)), false);
    assert.equal(await f.finish(sender(11, complete.slice(0, -1) + 'b')), true);
    assert.deepEqual(f.messages.filter(([, msg]) => msg.type === 'approved'),
      [[2, {type: 'approved', page: second.page}, {frameId: 0}]]);
    assert.deepEqual(f.records, {});
  }
});

test('failed navigation releases the tab and pairing', async () => {
  const f = fixture();
  f.api.tabs.update = async () => { throw Error('navigation failed'); };
  assert.equal(await f.start(), false);
  assert.equal(f.tabs.size, 0);
  assert.deepEqual(f.records, {});
  assert.deepEqual(f.messages, []);
});
