// Local-only worker contract. Pass --timeout to exercise the actual idle deadline.
// node tests/phone_reading_transport.mjs .build/site-cookie/host/kindle-worker --timeout
import assert from 'node:assert/strict'
import {spawn} from 'node:child_process'
import {createCipheriv, createDecipheriv, randomBytes} from 'node:crypto'
import {once} from 'node:events'
import {mkdtemp, readdir, rm, stat} from 'node:fs/promises'
import http from 'node:http'
import {tmpdir} from 'node:os'
import {join, resolve} from 'node:path'
import {createInterface} from 'node:readline'
import {setTimeout as delay} from 'node:timers/promises'

const worker = resolve(process.argv[2])
const request = {op: 'authorize_browser', mode: 'reading', address: '127.0.0.1',
    netmask: '255.0.0.0', url: 'https://reader.example.invalid:8443/book'}
const input = {op: 'phone_input', address: request.address, netmask: request.netmask,
    source: '📚书山聚合', revision: '1234abcd'}
const fill = {op: 'fill', seq: 2, account: 'demo@example.invalid', password: 'only-local'}

function seal(key, value, channel = 'reading') {
    const iv = randomBytes(12)
    const cipher = createCipheriv('aes-256-gcm', key, iv)
    cipher.setAAD(Buffer.from('kl-' + channel + '-request-v1'))
    const bytes = typeof value === 'string' ? value : JSON.stringify(value)
    return Buffer.concat([iv, cipher.update(bytes), cipher.final(), cipher.getAuthTag()])
}

function open(key, bytes, channel) {
    const cipher = createDecipheriv('aes-256-gcm', key, bytes.subarray(0, 12))
    cipher.setAAD(Buffer.from('kl-' + channel + '-response-v1'))
    cipher.setAuthTag(bytes.subarray(-16))
    return JSON.parse(Buffer.concat([cipher.update(bytes.subarray(12, -16)), cipher.final()]))
}

async function session(run, channel = 'reading', interactive = false) {
    const typing = channel === 'input'
    const dir = await mkdtemp(join(tmpdir(), 'reading-test-'))
    const env = {...process.env}
    delete env.KL_UPLOAD_FIREWALL
    const child = spawn(worker, interactive ? [dir, '--interactive'] : [dir], {
        env, timeout: 55000, stdio: interactive ? ['pipe', 'pipe', 'pipe', 'pipe'] : 'pipe'
    })
    const diagnostics = []
    child.stderr.on('data', chunk => diagnostics.push(chunk))
    const exited = once(child, 'exit')
    const lines = createInterface({input: child.stdout})[Symbol.asyncIterator]()
    const event = async () => {
        const line = await lines.next()
        assert(!line.done, 'worker stopped without a final response; check loopback access')
        return JSON.parse(line.value)
    }
    try {
        child.stdin.end(JSON.stringify(typing ? input : request))
        const hello = await event()
        assert.equal(hello.type, 'ready', hello.error)
        assert.match(hello.address, /^http:\/\/127\.0\.0\.1:\d+$/)
        assert(/^[\w-]{43}$/.test(hello.key))
        const key = Buffer.from(hello.key, 'base64url')
        const post = (message, status = 200, headers = {}, path = '/' + channel) => new Promise((done, fail) => {
            const body = Buffer.isBuffer(message) ? message : seal(key, message, channel)
            const req = http.request(hello.address + path, {
                method: 'POST', agent: false, signal: AbortSignal.timeout(4000),
                headers: {Origin: hello.address, 'Content-Type': 'application/octet-stream',
                    'Content-Length': body.length, ...headers},
            }, async res => {
                try {
                    const parts = []
                    for await (const part of res) parts.push(part)
                    assert.equal(res.statusCode, status)
                    if (status !== 200) return done()
                    assert.equal(res.headers['cache-control'], 'no-store')
                    done(open(key, Buffer.concat(parts), channel))
                } catch (e) { fail(e) }
            })
            req.on('error', fail)
            req.end(body)
        })
        const start = async () => {
            const packet = seal(key, {op: 'start', seq: 1}, channel)
            const info = typing ? {source: input.source, revision: input.revision} :
                {host: 'reader.example.invalid:8443', url: request.url, shelfVersion: 1}
            assert.deepEqual(await post(packet), {ok: true, seq: 1, ...info})
            assert.deepEqual(await event(), {type: 'connected'})
            return packet
        }
        await run({post, key, start, event, child})
        assert.deepEqual(await event(), {ok: true, result: {confirmed: false}})
        assert.deepEqual(await exited, [0, null])
        assert((await lines.next()).done, 'unexpected extra frame')
        const files = await readdir(dir)
        assert.deepEqual(files.sort(), ['.kindle-maintenance.lock', 'wifi-upload.lock'])
        for (const file of files) assert.equal((await stat(join(dir, file))).size, 0)
        const log = Buffer.concat(diagnostics)
        for (const value of [hello.key, fill.account, fill.password])
            assert(!log.includes(value), 'sensitive data appeared in diagnostics')
        return hello.key
    } finally {
        if (child.exitCode === null && child.signalCode === null) child.kill()
        await exited
        await rm(dir, {recursive: true, force: true})
    }
}

const first = await session(async ({post, key, start, event}) => {
    const valid = {op: 'start', seq: 1}
    for (const path of ['/challenge', '/confirm', '/upload', '/finish', '/input']) {
        await post(valid, 404, {}, path)
    }
    await post(valid, 403, {Origin: 'http://other.example.invalid'})
    await post(valid, 403, {Host: 'other.example.invalid'})
    await post(valid, 403, {'Content-Type': 'text/plain'})
    await post(Buffer.alloc(27), 400)
    await post(seal(randomBytes(32), valid), 403)
    await post(seal(key, valid, 'input'), 403)
    await post('not json', 400)
    await post({...valid, cookie: 'not-a-cookie'}, 400)
    await post({op: 'ping', seq: 1}, 409)
    await post(await start(), 409)
    await post(fill, 409)
    const chapter = {op: 'chapter', seq: 2, title: '第一章', text: '手机伴读\n虚构正文'}
    const packet = seal(key, chapter)
    const damaged = Buffer.from(packet)
    damaged[14] ^= 1
    await post(damaged, 403)
    await post({...chapter, seq: 3}, 409)
    await post({...chapter, title: 'x'.repeat(513)}, 400)
    await post({...chapter, text: 'x'.repeat(81921)}, 400)
    await post({...chapter, text: '嵌入\0字符'}, 400)
    await post({...chapter, text: '   '}, 400)
    await post({...chapter, url: request.url}, 400)
    await post({...chapter, op: 'fetch'}, 400)
    await post(Buffer.alloc(102401), 413)
    assert.deepEqual(await post(packet), {ok: true, seq: 2})
    assert.deepEqual(await event(), {type: 'chapter', title: chapter.title, text: chapter.text})
    await post(packet, 409)
    assert.deepEqual(await post({op: 'ping', seq: 3}), {ok: true, seq: 3})
    const largest = {op: 'chapter', title: 'x'.repeat(512), text: 'y'.repeat(81920), seq: 4}
    const sending = post(largest)
    assert.deepEqual(await event(), {type: 'chapter', title: largest.title, text: largest.text})
    assert.deepEqual(await sending, {ok: true, seq: 4})
    assert.deepEqual(await post({op: 'stop', seq: 5}), {ok: true, seq: 5})
    await assert.rejects(post({op: 'ping', seq: 6}))
})

const second = await session(async ({post, start, child}) => {
    await post(seal(Buffer.from(first, 'base64url'), {op: 'start', seq: 1}), 403)
    await start()
    child.kill('SIGTERM')
})
assert(first !== second, 'pairing key reused')

const shelfBook = {title: '海岛来信', bookId: '1234567890123456789', chapterId: '7777777777777777777'}
await session(async ({post, start, event}) => {
    await start()
    const send = (books, code) => post({op: 'shelf', seq: 2, books}, code)
    for (const invalid of [[], [shelfBook, shelfBook], [{...shelfBook, cookie: 'test'}],
        [{...shelfBook, chapterId: request.url}], [{...shelfBook, title: ' \n'}]]) {
        await send(invalid, 400)
    }
    assert.deepEqual(await send([shelfBook], 200), {ok: true, seq: 2})
    assert.deepEqual(await event(), {type: 'shelf', books: [shelfBook]})
    await assert.rejects(post({op: 'ping', seq: 3}))
})

let prior
await session(async ({post, key, start, event}) => {
    const valid = {op: 'start', seq: 1}
    for (const path of ['/reading', '/challenge', '/confirm', '/upload'])
        await post(valid, 404, {}, path)
    await post(valid, 403, {Origin: 'http://other.example.invalid'})
    await post(seal(key, valid, 'reading'), 403)
    await post({...valid, source: 'other'}, 400)
    await post(fill, 409)
    await post(await start(), 409)
    await post({op: 'ping', seq: 2}, 409)
    await post({op: 'chapter', seq: 2, title: '书', text: '文'}, 409)
    await post({op: 'shelf', seq: 2, books: [shelfBook]}, 409)
    await post({...fill, seq: 3}, 409)
    await post({...fill, op: 'login'}, 409)
    for (const field of ['action', 'index', 'source', 'revision', 'cookie', 'url', 'token'])
        await post({...fill, [field]: 'unexpected'}, 400)
    for (const field of ['account', 'password']) {
        for (const bad of [undefined, null, {}, '', '  ', 'a\nb', 'x\0y', 'a'.repeat(1025), '字'.repeat(342)])
            await post({...fill, [field]: bad}, 400)
    }
    await post(Buffer.alloc(8193), 413)
    prior = seal(key, fill, 'input')
    const damaged = Buffer.from(prior)
    damaged[18] ^= 1
    await post(damaged, 403)
    assert.deepEqual(await post(prior), {ok: true, seq: 2})
    assert.deepEqual(await event(), {type: 'fill', account: fill.account, password: fill.password})
    await assert.rejects(post(prior))
}, 'input')

await session(async ({post, start}) => {
    await start()
    await post(prior, 403)
    await post({op: 'stop', seq: 3}, 409)
    assert.deepEqual(await post({op: 'stop', seq: 2}), {ok: true, seq: 2})
    await assert.rejects(post(fill))
}, 'input')

await session(async ({post, start, event}) => {
    await start()
    const account = '📚'.repeat(256), password = '"'.repeat(1024)
    assert.deepEqual(await post({...fill, account, password}), {ok: true, seq: 2})
    assert.deepEqual(await event(), {type: 'fill', account, password})
}, 'input')
// An old app sees the same response, even with a new interactive reader.
await session(async ({post, start, event}) => {
    await start()
    await post(fill)
    assert.deepEqual(await event(), {type: 'fill', account: fill.account, password: fill.password})
}, 'input', true)

for (const [verdict, result] of [['Y', 'verified'], ['N', 'unverified'], ['C', 'continueOnKindle'], ['?', 'unknown']]) {
    await session(async ({post, event, child}) => {
        const headers = {'X-Kindle-Login': '1'}
        assert.deepEqual(await post({op: 'start', seq: 1}, 200, headers),
            {ok: true, seq: 1, source: input.source, revision: input.revision, login: true})
        assert.deepEqual(await event(), {type: 'connected'})
        const login = {...fill, op: 'login'}
        for (const field of ['source', 'index', 'revision', 'action', 'token', 'cookie', 'url'])
            await post({...login, [field]: 'unexpected'}, 400)
        const sending = post(login)
        assert.deepEqual(await event(), {type: 'login', account: fill.account, password: fill.password})
        child.stdio[3].write(verdict)
        assert.deepEqual(await sending, {ok: true, seq: 2, result})
        await assert.rejects(post(login))
    }, 'input', true)
}
console.log('Phone input passed: legacy fill, one-time login, reader verdict, isolation, bounds and clean state')
if (process.argv.includes('--timeout')) {
    await session(async ({post, start, child}) => {
        await start()
        const before = Date.now()
        await delay(4000)
        await post({op: 'ping', seq: 2})
        await once(child, 'exit')
        const elapsed = Date.now() - before
        assert(elapsed >= 38000 && elapsed < 48000, 'incorrect idle deadline')
        await assert.rejects(post({op: 'ping', seq: 3}))
    })
}
console.log('Phone reading worker passed: pairing, invalid messages, sequence, stop, SIGTERM' +
    (process.argv.includes('--timeout') ? ', heartbeat and idle expiry' : ''))
