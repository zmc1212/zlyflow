import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { Tasks } from './Automation'
import { isActive, type AiTask } from './api'

const task: AiTask = {
  id: 'a'.repeat(32), projectId: 'fixture', projectName: '本地队列夹具', episode: 'S01E02', version: 'v001',
  target: 'publish', phase: 'publication', status: 'queued_for_publish', message: '制作已完成，等待发布',
  sessionId: 'original-session', createdAt: '2026-10-27T10:00:00+08:00', transport: 'app-server',
  publishQueue: { account: '本剧账号', state: 'queued', position: 2, waitingFor: '前一集 S01E01' },
}

const render = (value: AiTask) => renderToStaticMarkup(<Tasks tasks={[value]} reload={() => {}} onOpenShots={() => {}} />)

describe('publication queue controls', () => {
  it('explains the retained replacement edition while preserving the original task', () => {
    const html = render({ ...task, version: 'v017', status: 'blocked',
      versionTransitions: [{ fromVersion: 'v016', toVersion: 'v017', at: task.createdAt, reason: 'verified_replacement' }] })
    expect(html).toContain('已衔接当前采用成片')
    expect(html).toContain('原任务 v016 已衔接至 v017')
    expect(html).toContain('继续使用原会话')
    expect(html).toContain('旧版本及其质检记录保留')
  })
  it('shows the task model and supports switching models in the original session', () => {
    const html = render({ ...task, status: 'blocked', agentId: 'codex', model: 'gpt-6.1-terra' })
    expect(html).toContain('gpt-6.1-terra')
    expect(html).toContain('续跑模型')
    expect(html).toContain('刷新模型目录')
    expect(html).toContain('切换模型仍继续同一会话')
  })
  it('shows the account and queue position, with cancellation while waiting', () => {
    const html = render(task)
    expect(isActive(task.status)).toBe(true)
    expect(html).toContain('排队待发布')
    expect(html).toContain('第 2 位')
    expect(html).toContain('本剧账号')
    expect(html).toContain('前一集 S01E01')
    expect(html).toContain('取消发布排队')
    expect(html).not.toContain('继续原会话</span>')
  })

  it('does not claim active preparation while a manager publication is still queued', () => {
    const html = render({ ...task, publishChannel: 'manager' })
    expect(html).toContain('排队待发布')
    expect(html).toContain('已排队等待发布')
    expect(html).toContain('本集还在发布队列中等待，尚未开始准备')
    expect(html).toContain('正在等待 前一集 S01E01 完成发布或核对')
    expect(html).toContain('取消管理器发布排队')
    expect(html).not.toContain('正在准备管理器发布页')
  })

  it('shows the target Chrome and retry action when account verification pauses publishing', () => {
    const html = render({ ...task, publishChannel: 'manager', status: 'blocked', stage: 'browser_account',
      message: '当前登录为账号甲，任务要求账号乙。尚未点击发布。',
      publishQueue: { account: '账号乙', state: 'paused', releaseReason: 'account_unverified' },
      browserPreparation: { id: 'prepared', state: 'awaiting_publish_confirm', account: '账号乙' } })
    expect(html).toContain('抖音账号待核对')
    expect(html).toContain('计划发布账号：账号乙')
    expect(html).toContain('打开此账号的 Chrome')
    expect(html).toContain('重新准备')
    expect(html).toContain('已暂停本任务并释放发布队列')
    expect(html).not.toContain('确认并点击发布')
  })

  it('shows the topic names and counts actually selected in the Douyin editor', () => {
    const html = render({ ...task, publishChannel: 'manager', status: 'needs_user',
      browserPreparation: { id: 'prepared', state: 'awaiting_publish_confirm', tags: ['vibecode', '透视错觉'],
        topicSelection: { checkedAt: task.createdAt, input: 'native',
          selected: [{ name: 'vibecode', count: '985.8万' }, { name: '透视错觉', count: '53万' }] } } })
    expect(html).toContain('抖音话题及热度')
    expect(html).toContain('#vibecode（985.8万）')
    expect(html).toContain('#透视错觉（53万）')
    expect(html).not.toContain('沿用原话题')
  })

  it('retains a resume action when the previous publication needs verification', () => {
    const html = render({ ...task, status: 'needs_user', publishQueue: { account: '本剧账号', state: 'held' } })
    expect(html).toContain('发布现场已保留')
    expect(html).toContain('后续发布会等待')
    expect(html).toContain('继续发布</span>')
    expect(html).toContain('留空即可继续制作、自动排队发布与核验')
    expect(html).not.toContain('取消发布排队')
    expect(html).toContain('其他处理')
    expect(html).not.toContain('已经在浏览器完成发布')
    expect(html.indexOf('继续发布</span>')).toBeLessThan(html.indexOf('dm-task-events'))
  })

  it('routes unavailable external browser hosts to the original desktop chat', () => {
    const html = render({ ...task, status: 'blocked', stage: 'browser_connection',
      message: 'The browser access host is unavailable', publishQueue: { account: '本剧账号', state: 'held' } })
    expect(html).toContain('在 Codex 桌面继续')
    expect(html).toContain('后台发布通道未连接浏览器')
    expect(html).toContain('通道恢复后重试后台')
    expect(html).not.toContain('继续发布</span>')
    expect(html).toContain('只有真实回执核验后才更新结果')
  })

  it('routes the Chinese host denial wording to the desktop chat too', () => {
    const html = render({ ...task, status: 'blocked', stage: 'browser_connection',
      message: '当前执行器的浏览器访问宿主仍不可用，无法核验 Chrome 账号或平台状态；本次未上传或提交。',
      publishQueue: { account: '本剧账号', state: 'held' } })
    expect(html).toContain('在 Codex 桌面继续')
    expect(html).not.toContain('继续发布</span>')
  })

  it('offers the manager Chrome rescue for a stalled non-codex publication without a desktop handoff', () => {
    const html = render({ ...task, agentId: 'codebuddy', transport: 'acp', status: 'blocked',
      stage: 'browser_connection', message: '本执行器未接通浏览器/Computer Use/creator_ui 通道，需接通本执行器正常浏览器通道后继续',
      publishQueue: { account: '本剧账号', state: 'held' } })
    expect(html).toContain('改用管理器发布')
    expect(html).not.toContain('在 Codex 桌面继续')
    expect(html).not.toContain('继续发布</span>')
  })

  it('keeps normal resume for login and website permission failures', () => {
    for (const message of ['Chrome 需要重新登录', 'origin approval gate declined permission']) {
      const html = render({ ...task, status: 'blocked', stage: 'browser_connection', message,
        publishQueue: { account: '本剧账号', state: 'held' } })
      expect(html).toContain('继续发布</span>')
      expect(html).not.toContain('在 Codex 桌面继续')
    }
  })

  it('keeps manual completion available after interrupted or failed publication, including legacy tasks', () => {
    for (const status of ['needs_user', 'blocked', 'interrupted', 'failed']) {
      const html = render({ ...task, status, publishQueue: undefined })
      expect(html).toContain('其他处理')
      expect(html).toContain('继续发布</span>')
    }
  })

  it('offers manual completion for a manager publication that failed before clicking', () => {
    const html = render({ ...task, publishChannel: 'manager', status: 'blocked',
      publishQueue: { account: '本剧账号', state: 'held', holdsChannel: false },
      browserPreparation: { id: 'prep', state: 'failed', account: '本剧账号',
        lastError: '抖音 AI 智能推荐封面在 240 秒内没有生成（封面编辑器已关闭）' } })
    expect(html).toContain('手动标记已发布')
    expect(html).toContain('重新准备')
    expect(html).toContain('放弃本次准备')
    expect(html).not.toContain('发布结果待人工核对')
  })

  it('explains that a blocked preparation was saved as a Douyin draft and will be reused', () => {
    const html = render({ ...task, publishChannel: 'manager', status: 'blocked',
      publishQueue: { account: '本剧账号', state: 'held' },
      browserPreparation: { id: 'prep', state: 'failed', draft: { state: 'saved' } } })
    expect(html).toContain('已存入抖音草稿')
    expect(html).toContain('优先续用')
  })

  it('marks a preparation that continued from the previous draft', () => {
    const html = render({ ...task, publishChannel: 'manager', status: 'needs_user',
      browserPreparation: { id: 'prep', state: 'awaiting_publish_confirm', resumedFrom: 'draft_box' } })
    expect(html).toContain('本次准备已续用上次的发布草稿')
  })

  it('keeps manual completion hidden while the manager is still preparing or queued', () => {
    for (const status of ['starting', 'queued_for_publish']) {
      const html = render({ ...task, publishChannel: 'manager', status,
        browserPreparation: { id: 'prep', state: 'preparing' } })
      expect(html).not.toContain('手动标记已发布')
    }
  })

  it('does not offer manual completion during execution or before publication starts', () => {
    for (const status of ['running', 'waiting_for_input', 'stopping', 'queued_for_publish']) {
      expect(render({ ...task, status })).not.toContain('手动标记已发布')
    }
    expect(render({ ...task, target: 'review', status: 'blocked' })).not.toContain('手动标记已发布')
    expect(render({ ...task, phase: 'production', status: 'blocked', publishQueue: undefined })).not.toContain('手动标记已发布')
  })

  it('shows manual publication as complete, preserves evidence, and hides resubmission and session deletion', () => {
    const html = render({ ...task, status: 'completed', publishQueue: { account: '本剧账号', state: 'done' },
      manualPublication: { source: 'manager_user', confirmedAt: task.createdAt, account: '本剧账号',
        version: 'v001', receipt: '人工确认.json', url: 'https://www.douyin.com/video/123', note: '浏览器发布已完成' } })
    expect(html).toContain('已发布（人工确认）')
    expect(html).toContain('已手动标记为已发布')
    expect(html).toContain('查看已发布作品')
    expect(html).toContain('浏览器发布已完成')
    expect(html).toContain('原会话与发布记录已保留')
    expect(html).not.toContain('继续制作并发布')
    expect(html).not.toContain('续跑模型')
    expect(html).not.toContain('清理已发布的 Codex 会话')
    expect(html).not.toContain('手动标记已发布')
  })

  it('shows a manually confirmed manager publication as complete instead of waiting for verification', () => {
    const html = render({ ...task, publishChannel: 'manager', status: 'completed', stage: '人工标记已发布',
      message: '已由你确认本集本版本发布完成，已释放发布队列，后续发布可继续。',
      publishQueue: { account: '本剧账号', state: 'done' },
      browserPreparation: { id: 'prep', state: 'unverified', account: '本剧账号', title: '测试标题',
        publishClickCount: 1, clickAttemptedAt: task.createdAt, lastError: '发布后未能自动核验，请人工核对' },
      manualPublication: { source: 'manager_user', confirmedAt: task.createdAt, account: '本剧账号',
        version: 'v001', receipt: '人工确认.json', url: '', note: '作品管理显示已发布' } })
    expect(html).toContain('已发布（人工确认）')
    expect(html).toContain('你已人工核对创作者中心并登记发布结果')
    expect(html).not.toContain('发布结果待人工核对')
    expect(html).not.toContain('已有发布点击记录')
    expect(html).not.toContain('打开发布 Chrome')
  })

  it('explains an unsubmitted pause without claiming publication succeeded or blocking later tasks', () => {
    const html = render({ ...task, status: 'needs_user', message: '尚未点击发布，截图工具暂不可用',
      publishQueue: { account: '本剧账号', state: 'paused', releaseReason: 'not_submitted' } })
    expect(html).toContain('发布前暂停，已让出队列')
    expect(html).toContain('后续排队任务可自动继续')
    expect(html).toContain('本任务的原会话与草稿保留')
    expect(html).toContain('继续发布</span>')
    expect(html).not.toContain('后续发布会等待')
    expect(html).not.toContain('发布核验完成')
  })

  it('shows automatic session recovery with a stop action and no duplicate resume', () => {
    const html = render({ ...task, status: 'starting', stage: '正在自动恢复原会话',
      message: '原会话连接暂被占用，将在 2 秒后自动重连（2/5）。',
      sessionRecovery: { state: 'waiting', attempts: 1, maxAttempts: 5, startedAt: task.createdAt } })
    expect(html).toContain('自动恢复中')
    expect(html).toContain('正在自动恢复原会话')
    expect(html).toContain('2/5')
    expect(html).toContain('停止自动恢复')
    expect(html).not.toContain('续跑补充说明')
    expect(html).not.toContain('续跑模型')
    expect(html).not.toContain('继续制作并发布')
  })

  it('offers a manual retry after automatic reconnections are exhausted', () => {
    const html = render({ ...task, status: 'blocked', stage: '等待释放原会话',
      message: '已自动重连 5 次，仍未恢复。原 Codex 会话仍被另一个连接占用。',
      sessionRecovery: { state: 'exhausted', attempts: 5, maxAttempts: 5, startedAt: task.createdAt } })
    expect(html).toContain('已自动重连 5 次')
    expect(html).toContain('继续发布</span>')
    expect(html).not.toContain('停止自动恢复')
    expect(html).not.toContain('自动恢复中')
  })

  it('shows archived session recovery as active without another resume action', () => {
    const html = render({ ...task, status: 'starting', stage: '正在恢复归档的原会话',
      message: '检测到原会话已归档，正在核对会话并自动解除归档，随后继续本次任务。',
      sessionRecovery: { state: 'waiting', attempts: 0, maxAttempts: 5, startedAt: task.createdAt,
        unarchive: { sessionId: task.sessionId, state: 'running', startedAt: task.createdAt } } })
    expect(html).toContain('自动恢复中')
    expect(html).toContain('正在恢复归档的原会话')
    expect(html).toContain('自动解除归档')
    expect(html).toContain('停止自动恢复')
    expect(html).not.toContain('续跑补充说明')
    expect(html).not.toContain('继续制作并发布')
  })

  it('shows completed cleanup while keeping the task summary and hiding resume controls', () => {
    const html = render({ ...task, status: 'completed', publishQueue: { account: '本剧账号', state: 'done' },
      sessionCleanup: { state: 'completed', sessionId: task.sessionId, startedAt: task.createdAt } })
    expect(html).toContain('Codex 会话与缓存已清理')
    expect(html).toContain('归档并永久删除')
    expect(html).not.toContain('续跑补充说明')
    expect(html).not.toContain('继续制作并发布')
    expect(html).not.toContain('续跑模型')
  })

  it('offers a cleanup retry without another publication action', () => {
    const html = render({ ...task, status: 'completed', publishQueue: { account: '本剧账号', state: 'done' },
      sessionCleanup: { state: 'failed', sessionId: task.sessionId, startedAt: task.createdAt, lastError: '模拟删除被占用' } })
    expect(html).toContain('重试清理')
    expect(html).toContain('模拟删除被占用')
    expect(html).not.toContain('继续制作并发布')
  })

  it('offers cleanup for legacy completed publication tasks without queue metadata', () => {
    const html = render({ ...task, status: 'completed', publishQueue: undefined })
    expect(html).toContain('清理已发布的 Codex 会话')
  })
})

describe('existing video download task', () => {
  it('identifies downloads separately and offers a return to refreshed shots', () => {
    const html = render({ ...task, target: 'download', version: 'all', status: 'blocked', publishQueue: undefined,
      download: { scope: 'episode', items: [] } })
    expect(html).toContain('下载原片到本地')
    expect(html).toContain('全部原片版本')
    expect(html).toContain('返回分镜选片')
    expect(html).toContain('仅补下载和校验已有视频')
    expect(html).toContain('继续原会话')
    expect(html).not.toContain('继续制作并发布')
    expect(html).not.toContain('单镜头返修')
  })
})

describe('ACP agent tasks', () => {
  it('retains the agent identity and never offers Codex session deletion', () => {
    const html = render({ ...task, agentId: 'qoder', transport: 'acp', status: 'completed',
      model: 'qoder-model', message: '制作完成，权限已授权', publishQueue: { account: '本剧账号', state: 'done' } })
    expect(html).toContain('qoder')
    expect(html).toContain('qoder-model')
    expect(html).not.toContain('清理已发布的 Codex 会话')
    expect(html).not.toContain('旧版非交互执行器')
  })

  it('explains agent-managed access instead of claiming a Codex sandbox', () => {
    const html = render({ ...task, agentId: 'acp', transport: 'acp', status: 'blocked',
      agentCapabilities: { resume: false }, execution: { sandbox: 'agent-managed', fullAccess: false,
        approvalPolicy: 'on-request', writableRoots: [] } })
    expect(html).toContain('ACP 权限与沙箱由当前 Agent 管理')
    expect(html).not.toContain('权限范围：本剧目录与管理端工程库可写')
    expect(html).toContain('disabled=""')
  })
})
