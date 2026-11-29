import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { Tasks } from './Automation'
import { beijingTime, publishTimeISO, publishTimeText, scheduleDefaults, scheduleManagerAccount, scheduleManagerAccountOptions } from './PublicationSchedules'
import { type AiTask, type BrowserAccount, type Episode, type PublishOption } from './api'

const task: AiTask = { id: 'b'.repeat(32), projectId: 'fixture', projectName: '预约测试', episode: 'S01E01',
  version: 'v001', target: 'publish', phase: 'publication', status: 'scheduled_for_publish', sessionId: '',
  createdAt: '2026-10-28T10:00:00+08:00', message: '本地预约',
  schedule: { publishAt: '2099-10-29T02:00:00Z', snapshot: { account: '本剧账号', workflowSha256: 'fixture', files: [] } } }
const render = (value = task) => renderToStaticMarkup(<Tasks schedulesOnly tasks={[value]} reload={() => {}} onOpenShots={() => {}} />)

describe('episode publication schedules', () => {
  it('resolves the configured workflow account before a row override', () => {
    expect(scheduleManagerAccount({ version: 'v001', ready: true, account: '固定账号', reason: '' }, { account: '输入账号' })).toBe('固定账号')
    expect(scheduleManagerAccount({ version: 'v001', ready: false, account: '', reason: '' }, { account: '输入账号' })).toBe('输入账号')
  })
  it('builds named manager account choices and preserves a legacy scheduled account', () => {
    const profiles: BrowserAccount[] = [{ account: 'creator-a', nickname: '甲号', douyinId: 'douyin-a' }]
    expect(scheduleManagerAccountOptions(profiles).map(option => option.label)).toEqual(['甲号 · 抖音号：douyin-a'])
    expect(scheduleManagerAccountOptions(profiles, 'old-schedule-account').map(option => option.value))
      .toEqual(['creator-a', 'old-schedule-account'])
    expect(scheduleManagerAccountOptions([{ account: '123456789', nickname: '数字 UID 的昵称', douyinId: '123456789' }])[0].label)
      .toBe('数字 UID 的昵称')
    expect(scheduleManagerAccountOptions([{ account: '123456789', douyinId: '123456789' }])[0].label)
      .toContain('昵称未读取，请打开并核对账号后刷新')
  })
  it('uses Beijing wall time for display and calendar submission regardless of host timezone', () => {
    expect(publishTimeText('2026-10-29T02:00:00Z')).toBe('2026-10-29 10:00')
    expect(publishTimeISO(beijingTime('2026-10-29T02:30:00Z'))).toBe('2026-10-29T10:30:00+08:00')
  })
  it('keeps selected episode order and chooses the newest eligible edition', () => {
    const episodes = [{ id: 'S01E03' }, { id: 'S01E05' }] as Episode[]
    const choices: PublishOption[] = [{ episode: 'S01E03', title: '', versions: [
      { version: 'v003', ready: false, reason: '已发布', account: '' }, { version: 'v002', ready: true, reason: '', account: '本剧账号' }] }]
    const entries = scheduleDefaults(episodes, choices, beijingTime('2026-10-29T02:00:00Z'), 90)
    expect(entries.map(entry => entry.episode)).toEqual(['S01E03', 'S01E05'])
    expect(entries.map(entry => entry.version)).toEqual(['v002', undefined])
    expect(entries.map(entry => publishTimeISO(entry.publishAt))).toEqual(['2026-10-29T10:00:00+08:00', '2026-10-29T11:30:00+08:00'])
  })
  it('defaults to a needsAccount edition and lets the drawer collect the account before reservation', () => {
    const episodes = [{ id: 'S01E01' }] as Episode[]
    const choices: PublishOption[] = [{ episode: 'S01E01', title: '', versions: [
      { version: 'v002', ready: false, needsAccount: true, reason: '工作流尚未确定发布账号，请补充账号后继续原会话', account: '' }] }]
    const entries = scheduleDefaults(episodes, choices, beijingTime('2026-10-29T02:00:00Z'), 60)
    expect(entries.map(entry => entry.version)).toEqual(['v002'])
  })
  it('defaults to an imported final that is registered when the reservation is saved', () => {
    const episodes = [{ id: 'S01E04' }] as Episode[]
    const choices: PublishOption[] = [{ episode: 'S01E04', title: '', versions: [
      { version: 'v002', ready: false, needsAccount: true, needsRegistration: true, reason: '本集成片尚未登记工作流，预约时自动登记并写入发布账号', account: '' }] }]
    const entries = scheduleDefaults(episodes, choices, beijingTime('2026-10-29T02:00:00Z'), 60)
    expect(entries.map(entry => entry.version)).toEqual(['v002'])
  })
  it('shows scheduled time, account, local execution requirements, and cancel/reschedule controls', () => {
    const html = render()
    expect(html).toContain('等待定时发布')
    expect(html).toContain('2099-10-29 10:00')
    expect(html).toContain('本剧账号')
    expect(html).toContain('电脑唤醒')
    expect(html).toContain('保存改期')
    expect(html).toContain('取消预约')
    expect(html).not.toContain('停止 AI 执行')
    expect(html).not.toContain('继续制作并发布')
  })
  it('allows a missed or cancelled timer to be explicitly rescheduled', () => {
    const html = render({ ...task, status: 'schedule_missed' })
    expect(html).toContain('预约需要处理')
    expect(html).toContain('重新预约')
    expect(html).not.toContain('取消预约')
  })
  it('keeps the original session for publication verification once a scheduled task has started', () => {
    const html = render({ ...task, status: 'needs_user', sessionId: 'original-session',
      publishQueue: { account: '本剧账号', state: 'held' } })
    expect(html).toContain('继续发布</span>')
    expect(html).not.toContain('保存改期')
    expect(html).not.toContain('重新预约')
  })
  it('keeps prepared timers editable without offering an early publication resume', () => {
    const html = render({ ...task, sessionId: 'cover-session', schedule: { ...task.schedule!, autoCovers: true } })
    expect(html).toContain('已有合格图片直接复用')
    expect(html).toContain('保存改期')
    expect(html).toContain('取消预约')
    expect(html).not.toContain('继续发布与核验')
    expect(html).not.toContain('续跑模型')
  })
  it('shows the saved platform recommendation choice without claiming local covers were prepared', () => {
    const html = render({ ...task, coverSource: 'douyin_recommended', schedule: { ...task.schedule!, autoCovers: false } })
    expect(html).toContain('抖音 AI 智能推荐第一张图')
    expect(html).toContain('分别应用为横、竖封面')
    expect(html).toContain('不生成本地封面')
    expect(html).not.toContain('已有合格图片直接复用')
    expect(html).not.toContain('继续发布与核验')
  })
  it('identifies active cover preparation and cancels the whole reservation', () => {
    const html = render({ ...task, phase: 'cover_preparation', status: 'running', sessionId: 'cover-session',
      schedule: { ...task.schedule!, autoCovers: true, needsCoverPreparation: true } })
    expect(html).toContain('正在自动准备封面')
    expect(html).toContain('取消预约并停止补封面')
    expect(html).not.toContain('继续发布与核验')
  })
  it('shows the manager-channel timer copy for authorized automatic clicking', () => {
    const html = render({ ...task, publishChannel: 'manager', autoPublish: true,
      schedule: { ...task.schedule!, publishChannel: 'manager', autoPublish: true } })
    expect(html).toContain('自动点击发布一次')
    expect(html).toContain('定时 · 管理器发布')
  })
  it('keeps a semi-automatic manager timer worded as waiting for confirmation', () => {
    const html = render({ ...task, publishChannel: 'manager', autoPublish: false,
      schedule: { ...task.schedule!, publishChannel: 'manager', autoPublish: false } })
    expect(html).toContain('等待你确认')
    expect(html).not.toContain('自动点击发布一次')
  })
  it('resumes failed cover work in its own phase', () => {
    const html = render({ ...task, phase: 'cover_preparation', status: 'blocked', sessionId: 'cover-session',
      schedule: { ...task.schedule!, autoCovers: true, needsCoverPreparation: true } })
    expect(html).toContain('继续补齐封面')
    expect(html).not.toContain('继续发布与核验')
  })
})
