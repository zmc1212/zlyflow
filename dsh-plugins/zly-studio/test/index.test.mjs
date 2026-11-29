import test from 'node:test'
import assert from 'node:assert/strict'
import { apply } from '../index.js'

const ORIGIN_A = 'https://studio-a.example'
const ORIGIN_B = 'http://127.0.0.1:7865'
const SESSION_REF = 'ZLY_STUDIO_MCP_SESSION'
const TOKEN_REF = 'ZLY_STUDIO_MCP_TOKEN'

function response({ status = 200, body = {}, headers = {}, location = '' } = {}) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: {
      get(name) {
        return name.toLowerCase() === 'location' ? location : headers[name.toLowerCase()] || null
      },
      getSetCookie() {
        return headers['set-cookie'] || []
      },
    },
    async json() { return body },
    async text() { return typeof body === 'string' ? body : JSON.stringify(body) },
  }
}

function request(body = '', method = 'POST', url = '/') {
  return {
    method,
    url,
    socket: { remoteAddress: '127.0.0.1' },
    async *[Symbol.asyncIterator]() {
      if (body) yield Buffer.from(body)
    },
  }
}

function result() {
  return {
    statusCode: 0,
    headers: {},
    body: '',
    setHeader(name, value) { this.headers[name.toLowerCase()] = value },
    end(value = '') { this.body = String(value) },
  }
}

function setup({ session, studioUrl = ORIGIN_A } = {}) {
  const values = new Map()
  if (session) values.set(SESSION_REF, JSON.stringify(session))
  const routes = new Map()
  const registrations = []
  const credentials = {
    async resolve(key) { return values.has(key) ? { value: values.get(key) } : null },
    async set(key, value) { values.set(key, value) },
    async unset(key) { values.delete(key) },
  }
  const mcpManager = {
    register(name, config) {
      registrations.push({ name, config })
      return () => { registrations.push({ disposed: name }) }
    },
    list() { return [] },
  }
  const ctx = {
    credentials,
    mcpManager,
    webServer: {
      getOrigin() { return 'http://127.0.0.1:18765' },
      register(route) { routes.set(route.path, route.handler); return () => {} },
    },
    effect(effect) { effect() },
  }
  apply(ctx, { studioUrl })
  return { values, routes, registrations }
}

async function call(routes, path, body = {}, method = 'POST') {
  const res = result()
  await routes.get(path)(request(JSON.stringify(body), method), res)
  return { res, body: res.body ? JSON.parse(res.body) : null }
}

test('changing the target origin clears the bound OAuth session and MCP registration', async () => {
  const state = setup({ session: {
    studioUrl: ORIGIN_A,
    accessToken: 'old-access',
    refreshToken: 'old-refresh',
    clientId: 'old-client',
    expiresAt: Date.now() + 3600_000,
    scope: 'studio:read',
  } })
  await new Promise((resolve) => setImmediate(resolve))

  const changed = await call(state.routes, '/zly-studio/mcp/target', { url: ORIGIN_B })
  assert.equal(changed.res.statusCode, 200)
  assert.equal(changed.body.studioUrl, ORIGIN_B)
  assert.equal(changed.body.connected, false)
  assert.equal(changed.body.hasSession, false)
  assert.equal(state.values.has(SESSION_REF), false)
  assert.equal(state.values.has(TOKEN_REF), false)
  assert.ok(state.registrations.some((item) => item.disposed === 'zlystudio'))
})

test('startup restores the previously selected origin before reusing its session', async () => {
  const state = setup({ session: {
    studioUrl: ORIGIN_B,
    accessToken: 'access-b',
    refreshToken: 'refresh-b',
    clientId: 'client-b',
    expiresAt: Date.now() + 3600_000,
    scope: 'studio:read',
  } })
  await new Promise((resolve) => setImmediate(resolve))
  const status = await call(state.routes, '/zly-studio/mcp/status', {}, 'GET')
  assert.equal(status.body.studioUrl, ORIGIN_B)
  assert.equal(status.body.connected, true)
  assert.equal(state.values.get('ZLY_STUDIO_MCP_TARGET'), ORIGIN_B)
})

test('invalid target input leaves the active origin and session untouched', async () => {
  const state = setup({ session: {
    studioUrl: ORIGIN_A,
    accessToken: 'access-a',
    refreshToken: 'refresh-a',
    clientId: 'client-a',
    expiresAt: Date.now() + 3600_000,
    scope: 'studio:read',
  } })
  await new Promise((resolve) => setImmediate(resolve))
  const rejected = await call(state.routes, '/zly-studio/mcp/target', { url: `${ORIGIN_B}/workspace` })
  assert.equal(rejected.res.statusCode, 400)
  const status = await call(state.routes, '/zly-studio/mcp/status', {}, 'GET')
  assert.equal(status.body.studioUrl, ORIGIN_A)
  assert.equal(status.body.connected, true)
  assert.ok(state.values.has(SESSION_REF))
})

test('login uses the synchronized origin and rejects a stale expected origin before fetch', async (t) => {
  const state = setup()
  const originalFetch = globalThis.fetch
  const calls = []
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url: String(url), options })
    if (url === `${ORIGIN_B}/api/auth/login`) {
      return response({ body: { csrf_token: 'csrf' }, headers: { 'set-cookie': ['sid=session'] } })
    }
    if (url === `${ORIGIN_B}/api/mcp/oauth/register`) {
      return response({ body: { client_id: 'client-b' } })
    }
    if (url.startsWith(`${ORIGIN_B}/api/mcp/oauth/authorize?`)) {
      return response({ status: 302, location: `${ORIGIN_B}/mcp/authorize?request_id=req-b` })
    }
    if (url === `${ORIGIN_B}/api/mcp/authorization-requests/req-b`) {
      return response({ body: { redirect_url: `${ORIGIN_B}/callback?code=code-b` } })
    }
    if (url === `${ORIGIN_B}/api/mcp/oauth/token`) {
      return response({ body: { access_token: 'access-b', refresh_token: 'refresh-b', expires_in: 3600, scope: 'studio:read' } })
    }
    throw new Error(`unexpected fetch ${url}`)
  }
  t.after(() => { globalThis.fetch = originalFetch })

  await call(state.routes, '/zly-studio/mcp/target', { url: ORIGIN_B })
  const login = await call(state.routes, '/zly-studio/mcp/login', {
    username: 'alice', password: 'secret', expectedStudioUrl: ORIGIN_B,
  })
  assert.equal(login.res.statusCode, 200)
  assert.equal(login.body.studioUrl, ORIGIN_B)
  assert.ok(calls.every(({ url }) => url.startsWith(ORIGIN_B)))
  assert.equal(calls.find(({ url }) => url.endsWith('/api/auth/login')).options.redirect, 'error')
  assert.equal(calls.find(({ url }) => url.includes('/api/mcp/oauth/authorize?')).options.redirect, 'manual')
  assert.ok(calls.filter(({ url }) => url.endsWith('/api/mcp/oauth/token')).every(({ options }) => options.redirect === 'error'))
  assert.equal(calls.find(({ url }) => url.includes('/authorization-requests/')).options.redirect, 'error')

  const before = calls.length
  const stale = await call(state.routes, '/zly-studio/mcp/login', {
    username: 'alice', password: 'must-not-be-sent', expectedStudioUrl: ORIGIN_A,
  })
  assert.equal(stale.res.statusCode, 409)
  assert.equal(calls.length, before)
})

test('a temporary refresh failure marks the session disconnected while retaining retry state', async (t) => {
  const state = setup({ session: {
    studioUrl: ORIGIN_A,
    accessToken: 'access-a',
    refreshToken: 'refresh-a',
    clientId: 'client-a',
    expiresAt: Date.now() + 3600_000,
    scope: 'studio:read',
  } })
  await new Promise((resolve) => setImmediate(resolve))
  const originalFetch = globalThis.fetch
  let refreshOptions = null
  globalThis.fetch = async (_url, options) => {
    refreshOptions = options
    return response({ status: 503, body: 'temporary outage' })
  }
  t.after(() => { globalThis.fetch = originalFetch })

  const refreshed = await call(state.routes, '/zly-studio/mcp/refresh', { expectedStudioUrl: ORIGIN_A })
  assert.equal(refreshed.res.statusCode, 500)
  assert.equal(refreshOptions.redirect, 'error')
  const status = await call(state.routes, '/zly-studio/mcp/status', {}, 'GET')
  assert.equal(status.body.connected, false)
  assert.equal(status.body.hasSession, true)
  const stored = JSON.parse(state.values.get(SESSION_REF))
  assert.equal(stored.accessToken, '')
  assert.equal(stored.refreshToken, 'refresh-a')
})
