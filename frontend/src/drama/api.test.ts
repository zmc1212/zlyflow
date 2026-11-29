import { afterEach, describe, expect, it, vi } from 'vitest'
import { api, ApiError, loadDownloadRuntime } from './api'

afterEach(() => { vi.unstubAllGlobals() })

describe('download API readiness across backend reloads', () => {
  it('keeps an old backend with active work unavailable without attempting a download', async () => {
    const fetch = vi.fn()
      .mockResolvedValueOnce(Response.json({ shotReady: true }))
      .mockResolvedValueOnce(Response.json({ active_work: true }))
    vi.stubGlobal('fetch', fetch)
    expect(await loadDownloadRuntime()).toEqual({ ready: true, supported: false, activeWork: true })
    expect(fetch.mock.calls.map(call => call[0])).toEqual(['/api/drama/ai/settings', '/api/health'])
    expect(fetch.mock.calls.every(call => !call[1] || call[1].method === 'GET')).toBe(true)
  })

  it('detects the new backend on the next check without reopening the modal', async () => {
    const fetch = vi.fn()
      .mockResolvedValueOnce(Response.json({ shotReady: true }))
      .mockResolvedValueOnce(Response.json({ active_work: true }))
      .mockResolvedValueOnce(Response.json({ shotReady: true, downloadSupported: true }))
    vi.stubGlobal('fetch', fetch)
    expect((await loadDownloadRuntime()).supported).toBe(false)
    expect(await loadDownloadRuntime()).toEqual({ ready: true, supported: true, activeWork: null })
    expect(fetch).toHaveBeenCalledTimes(3)
  })

  it('keeps API support distinct from Codex configuration', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json({ shotReady: false, downloadSupported: true })))
    expect(await loadDownloadRuntime()).toEqual({ ready: false, supported: true, activeWork: null })
  })

  it('treats an older or disconnected health endpoint as an unknown activity state', async () => {
    const fetch = vi.fn()
      .mockResolvedValueOnce(Response.json({ shotReady: true }))
      .mockResolvedValueOnce(Response.json({ status: 'ok' }))
      .mockResolvedValueOnce(Response.json({ shotReady: true }))
      .mockRejectedValueOnce(new Error('connection reset'))
    vi.stubGlobal('fetch', fetch)
    expect((await loadDownloadRuntime()).activeWork).toBeNull()
    expect((await loadDownloadRuntime()).activeWork).toBeNull()
  })

  it('preserves HTTP status for a stale route instead of relying on English error text', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json({ detail: 'Method Not Allowed' }, { status: 405 })))
    const result = await api('/projects/fixture/episodes/S01E01/download', 'POST', { version: 'v005' }).catch(error => error)
    expect(result).toBeInstanceOf(ApiError)
    expect(result).toMatchObject({ status: 405 })
  })
})

describe('targeted browser channel', () => {
  it('passes the account in the launch body while supporting the existing account-less launch', async () => {
    const fetcher = vi.fn().mockImplementation(() => Promise.resolve(Response.json({ running: true })))
    vi.stubGlobal('fetch', fetcher)
    await api('/ai/browser-channel/launch', 'POST', { account: '账号 A/1' })
    await api('/ai/browser-channel/launch', 'POST')
    expect(JSON.parse(fetcher.mock.calls[0][1].body)).toEqual({ account: '账号 A/1' })
    expect(fetcher.mock.calls[1][1].body).toBeUndefined()
  })
})
