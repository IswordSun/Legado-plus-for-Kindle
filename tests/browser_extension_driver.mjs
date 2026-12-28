// WebDriver BiDi, local test profile only. Node 22+, Firefox 139+, NSS certutil.
import { spawn, execFileSync } from 'node:child_process';
import { mkdtempSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { once } from 'node:events';
import { setTimeout as delay } from 'node:timers/promises';
import { createInterface } from 'node:readline';
import { strict as assert } from 'node:assert';

const plain = process.argv.includes('--plain');
const profile = mkdtempSync(join(tmpdir(), 'kl-local-firefox-'));
const binary = process.env.FIREFOX ?? (process.platform === 'darwin'
  ? '/Applications/Firefox.app/Contents/MacOS/firefox' : 'firefox');
const prefs = {
  'network.dns.localDomains': 'login.example.invalid',
  'network.proxy.type': 1, 'network.proxy.http': '127.0.0.1', 'network.proxy.http_port': 1,
  'network.proxy.ssl': '127.0.0.1', 'network.proxy.ssl_port': 1,
  'network.proxy.no_proxies_on': '127.0.0.1,localhost,login.example.invalid',
  'network.trr.mode': 5, 'network.dns.disableIPv6': true,
  'network.captive-portal-service.enabled': false, 'network.connectivity-service.enabled': false,
  'network.prefetch-next': false, 'browser.shell.checkDefaultBrowser': false,
  'browser.startup.page': 0, 'browser.startup.homepage': 'about:blank',
  'datareporting.healthreport.uploadEnabled': false, 'extensions.update.enabled': false
};
let firefox, socket, counter = 0;
const pending = new Map();
function command(method, params = {}) {
  const id = ++counter;
  return new Promise((resolve, reject) => {
    const timeout = setTimeout(() => reject(new Error('timeout '+method)), 10000);
    pending.set(id, response => {
      clearTimeout(timeout);
      pending.delete(id);
      if (response.error) reject(new Error(method + ' ' + response.error + ': ' + response.message));
      else resolve(response.result);
    });
    socket.send(JSON.stringify({id, method, params}));
  });
}
async function start() {
  const db = 'sql:' + profile;
  execFileSync('certutil', ['-N', '-d', db, '--empty-password']);
  execFileSync('certutil', ['-A', '-d', db, '-n', 'Kindle local fixture', '-t', 'C,,',
    '-i', resolve('.build/site-cookie/ca.crt')]);
  writeFileSync(join(profile, 'user.js'), Object.entries(prefs)
    .map(([k, v]) => 'user_pref(' + JSON.stringify(k) + ', ' + JSON.stringify(v) + ');').join('\n'));
  firefox = spawn(binary, ['--headless', '--no-remote', '--profile', profile, '--remote-debugging-port', '0', 'about:blank'],
    {stdio:['ignore', 'pipe', 'pipe']});
  const port = await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('local Firefox did not start')), 17000);
    function ready(buf) {
      const match = String(buf).match(/WebDriver BiDi listening on ws:\/\/(?:127\.0\.0\.1|localhost):(\d+)/);
      if (match) { clearTimeout(timer); resolve(match[1]); }
    }
    firefox.stdout.on('data', ready);
    firefox.stderr.on('data', ready);
    firefox.on('error', reject);
    firefox.on('exit', () => { clearTimeout(timer); reject(new Error('test browser exited')); });
  });
  socket = new WebSocket('ws://127.0.0.1:' + port + '/session');
  await once(socket, 'open');
  socket.addEventListener('message', ({data}) => {
    const packet = JSON.parse(data);
    pending.get(packet.id)?.(packet);
  });
  const session = await command('session.new', {capabilities:{}});
  if (!plain) {
    const addon = await command('webExtension.install', {extensionData: {type:'path', path:resolve('browser-extension')}});
    assert.equal(addon.extension, 'device-approval@kindle-legado.example.invalid');
  }
  console.log('ready ' + session.capabilities.browserName + ' ' + session.capabilities.browserVersion +
    (plain ? ' (no test extension)' : ''));
}
async function waitFor(label, condition) {
  const until = Date.now() + 7000;
  do {
    const result = await condition();
    if (result) return result;
    await delay(80);
  } while (Date.now() < until);
  throw new Error('timeout waiting for ' + label);
}
const tabs = async () => (await command('browsingContext.getTree', {maxDepth:0})).contexts;
async function read(context, expression) {
  const result = await command('script.evaluate', {target:{context}, expression, awaitPromise:true});
  return result.type === 'success' ? result.result.value : undefined;
}
async function click(context, id) {
  await command('browsingContext.activate', {context});
  const rect = await waitFor(id, () => read(context,
    '(()=>{const el=document.getElementById(' + JSON.stringify(id) + ');' +
    'if(!el?.getClientRects().length)return; el.scrollIntoView({block:"center"});' +
    'const r=el.getBoundingClientRect();return JSON.stringify({x:Math.floor(r.x+r.width/2),y:Math.floor(r.y+r.height/2)})})()'));
  await command('input.performActions', {context, actions:[{
    type:'pointer', id:'mouse', parameters:{pointerType:'mouse'}, actions:[
      {type:'pointerMove', ...JSON.parse(rect), origin:'viewport', duration:0},
      {type:'pointerDown', button:0}, {type:'pointerUp', button:0}
    ]
  }]});
}
async function screenshot(context, evidence, filename) {
  if (!evidence) return;
  const png = await command('browsingContext.captureScreenshot', {context});
  writeFileSync(join(evidence, filename), Buffer.from(png.data, 'base64'));
}
async function verify({address, code, target, evidence}) {
  assert.match(address, /^http:\/\/127\.0\.0\.1:\d+$/);
  assert.match(code, /^\d{8}$/);
  assert.match(target, plain ? /^https:\/\/login\.example\.invalid:\d+\/main\/writer\/login$/
    : /^https:\/\/login\.example\.invalid:\d+\/device\/authorize\?request=[0-9a-f]{32}$/);
  const portal = (await tabs())[0].context;
  await command('browsingContext.navigate', {context:portal, url:address + '/#' + code, wait:'complete'});
  const done = 'document.getElementById("done")?.hidden === false';
  await waitFor('local site link', async () => (await read(portal, 'document.getElementById("open")?.href')) === target);
  if (plain) {
    assert.equal(await read(portal, 'document.getElementById("open").hasAttribute("data-assisted")'), false);
    await click(portal, 'open');
    const tab = await waitFor('local website', async () => (await tabs()).find(t => t.url === target)?.context);
    await click(tab, 'login');
    await click(tab, 'revisit');
    await waitFor('protected website page', () => read(tab, '!!document.getElementById("reader")'));
    await screenshot(tab, evidence, 'plain-browser.png');
    assert.equal(await read(portal, done), false);
    await click(portal, 'confirm');
    await waitFor('manual notification', () => read(portal, done));
    return;
  }
  await waitFor('assisted link', () => read(portal, 'document.getElementById("open")?.dataset.assisted === "ready"'));
  async function signIn() {
    await click(portal, 'open');
    const tab = await waitFor('local provider', async () => (await tabs()).find(t => t.url === target)?.context);
    await click(tab, 'login');
    await waitFor('consent', () => read(tab, '!!document.getElementById("allow")'));
    assert.equal(await read(portal, done), false);
    return tab;
  }
  // Signing into the browser alone and closing it must not confirm the device.
  await command('browsingContext.close', {context:await signIn()});
  await waitFor('cancel and retry', () => read(portal, 'document.getElementById("instructions").textContent.includes("已关闭")'));
  assert.equal(await read(portal, done), false);
  const child = await signIn();
  await screenshot(child, evidence, 'consent.png');
  await click(child, 'allow');
  await waitFor('automatic confirmation', () => read(portal, done));
  assert.ok((await tabs()).some(t => t.context === child && t.url === target.replace('/authorize?', '/complete?')));
}
async function main() {
  await start();
  if (process.argv.includes('--probe')) return;
  for await (const line of createInterface({input:process.stdin})) {
    await verify(JSON.parse(line));
    console.log(plain ? 'revisited' : 'verified');
  }
}
try {
  await main();
} finally {
  if (socket?.readyState === WebSocket.OPEN) {
    await command('session.end').catch(() => {});
    socket.close();
  }
  if (firefox && firefox.exitCode === null && firefox.pid) {
    firefox.kill('SIGTERM');
    const timer = setTimeout(() => firefox.kill('SIGKILL'), 3000);
    await once(firefox, 'exit');
    clearTimeout(timer);
  }
  rmSync(profile, {recursive:true, force:true});
}
