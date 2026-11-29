import { describe, expect, it } from 'vitest'
import { browserAccountDisplay, browserAccountLabel, mergeBrowserAccount } from './ManagerAccounts'
import { type BrowserAccount, type BrowserAccountEnrollment } from './api'

describe('manager account settings', () => {
  it('normalizes the displayed identity without duplicating a handle', () => {
    expect(browserAccountLabel({ account: 'douyin_a', nickname: '', douyinId: 'douyin_a' })).toBe('douyin_a')
    expect(browserAccountLabel({ account: 'douyin_b', nickname: '账号 B', douyinId: '1002' })).toBe('账号 B')
  })

  it('uses a verified nickname first and only shows a distinct Douyin handle', () => {
    expect(browserAccountDisplay({ account: 'route-a', nickname: '账号 Ａ', douyinId: 'douyin-a' })).toEqual({
      primary: '账号 Ａ', handle: 'douyin-a', fallback: '',
    })
    expect(browserAccountDisplay({ account: '123456789', nickname: '账号 A', douyinId: '123456789' })).toEqual({
      primary: '账号 A', handle: '', fallback: '',
    })
  })

  it('does not repeat a numeric routing key while the nickname is unavailable', () => {
    expect(browserAccountDisplay({ account: '00123456789', douyinId: '123456789' })).toEqual({
      primary: '昵称未读取', handle: '123456789', fallback: '',
    })
    expect(browserAccountDisplay({ account: 'creator-route', douyinId: 'creator-id' })).toEqual({
      primary: '昵称未读取', handle: 'creator-id', fallback: '',
    })
    expect(browserAccountDisplay({ account: '123456789' })).toEqual({
      primary: '昵称未读取', handle: '', fallback: '账号：123456789',
    })
  })

  it('keeps the pending enrollment identity available for polling and recovery', () => {
    const pending: BrowserAccountEnrollment = { id: 'enroll-1', status: 'waiting_scan', browserRunning: false }
    expect(pending.id).toBe('enroll-1')
    expect(pending.status).toBe('waiting_scan')
    expect(pending.browserRunning).toBe(false)
  })

  it('merges a newly detected account by normalized handle', () => {
    const existing = [{ account: 'douyin_a', nickname: '旧名称' }]
    expect(mergeBrowserAccount(existing, { account: ' DOUYIN_A ', nickname: '新名称', douyinId: '1001' })).toEqual([
      { account: 'DOUYIN_A', nickname: '新名称', douyinId: '1001' },
    ])
    expect(mergeBrowserAccount(existing, 'douyin_b')).toEqual([...existing, { account: 'douyin_b' }])
  })
})
