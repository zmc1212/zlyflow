import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'
import Finals, { dedupeManagerAccounts, finalDeletePhrase, finalSelectionTarget, finalsFolderEntries, managerAccountKey, managerAccountLabel, managerAccountOptions, managerDefaultAccount, managerPublicationBlocksAccount, managerPublicationStatusLabel, preferredFinalsFolder, reconcileDeletedFinalTargets, reconcileSelectedFinalTargets, releaseFinalPreviews, toggleFinalSelectionTarget } from './Finals'
import { statusText, type AiTask, type BrowserAccount, type Detail, type ProjectFinalDeletionResult, type Workflow } from './api'

const detail: Detail = {
  projectId: 'fixture', projectName: '审看片夹具', episode: 'S01E01', path: '', documents: [], images: [], warnings: [],
  selection: { revision: 0, items: [], edits: {} },
  videos: [{ id: 'final', name: '成片_v001.mp4', path: 'final.mp4', absolutePath: '', kind: 'final', version: 'v001',
    unit: '', take: null, exists: true, availability: 'local', size: 30, url: '/fixture.mp4', assetId: '', sha256: 'a'.repeat(64), duration: 30, promptFile: '', sourceRecord: '' }],
  workflows: [{ version: 'v001', status: 'ready_for_review', fileId: 'workflow', finalFileId: 'final', workflowSha256: 'b'.repeat(64), reviewState: 'pending' }],
}
const render = (value = detail, activeTask = false, tasks: AiTask[] = [], selectedFinalIds: string[] = []) => renderToStaticMarkup(<Finals detail={value} activeTask={activeTask} tasks={tasks} selectedFinalIds={selectedFinalIds}
  onFinalSelectionChange={() => {}} onSelectAllFinals={() => {}} onReviewed={() => {}} onStarted={() => {}} onPublicationConfirmed={() => {}} />)
const buttonDisabled = (html: string, label: string) => {
  const button = (html.match(/<button\b[^>]*>[\s\S]*?<\/button>/g) || []).find(value => value.includes(label))
  return !!button && button.includes('disabled=""')
}
afterEach(() => vi.unstubAllGlobals())

describe('final human review controls', () => {
  it('uses registered manager profiles, keeps legacy accounts, and de-duplicates aliases', () => {
    const profiles: BrowserAccount[] = [
      { account: 'creator-main', nickname: '主号', douyinId: 'douyin-001' },
      { account: 'creator-main-alias', nickname: '主号别名', douyinId: 'douyin-001' },
      { account: 'creator-b', nickname: '乙号', douyinId: 'douyin-002' },
    ]
    expect(dedupeManagerAccounts(profiles).map(profile => profile.account)).toEqual(['creator-main', 'creator-b'])
    expect(managerAccountLabel(profiles[0])).toBe('主号 · 抖音号：douyin-001')
    expect(managerAccountLabel({ account: '123456789', nickname: '数字 UID 的昵称', douyinId: '123456789' })).toBe('数字 UID 的昵称')
    expect(managerAccountLabel({ account: '123456789', douyinId: '123456789' })).toBe('123456789 · 昵称未读取，请打开并核对账号后刷新')
    expect(managerAccountLabel({ account: 'creator-c', douyinId: '123456789' })).toBe('creator-c · 抖音号：123456789 · 昵称未读取，请打开并核对账号后刷新')
    expect(managerDefaultAccount('', profiles)).toBe('creator-main')
    expect(managerDefaultAccount('CREATOR-MAIN', profiles)).toBe('creator-main')
    expect(managerDefaultAccount('old-workflow-account', profiles)).toBe('old-workflow-account')
    expect(managerAccountOptions(profiles, 'old-workflow-account').map(profile => profile.account)).toEqual(['creator-main', 'creator-b', 'old-workflow-account'])
    expect(managerAccountOptions(profiles, 'creator-main')).toHaveLength(2)
    expect(managerAccountOptions(profiles, 'creator-main-alias')[0].account).toBe('creator-main-alias')
    expect(managerPublicationBlocksAccount([{ account: 'creator-main', status: 'published' }], 'creator-main-alias', profiles)).toBe(true)
  })

  it('normalizes manager accounts and blocks a duplicate account with an ended, waiting, or unknown outcome', () => {
    expect(managerAccountKey('  Ａccount  ')).toBe('account')
    expect(managerPublicationBlocksAccount([
      { account: '账号 A', status: 'published' },
      { account: '账号 B', status: 'waiting' },
      { account: '账号 C', status: '' },
    ], '账号 a')).toBe(true)
    expect(managerPublicationBlocksAccount([{ account: '账号 A', status: 'not_submitted' }], '账号 a')).toBe(false)
    expect(managerPublicationBlocksAccount([{ account: '账号 A', status: 'published' }], '账号 B')).toBe(false)
    expect(managerPublicationStatusLabel('needs-check')).toBe('待核对')
  })

  it('shows separate review and publish actions and requires review first', () => {
    const html = render()
    expect(html).toContain('标记已审')
    expect(html).toContain('AI 发布')
    expect(html).toContain('删除成片')
    expect(html).toContain('视频号发布')
    expect(html).toContain('显示浏览器窗口')
    expect(html).toContain('自动生成并写入工作流，不再阻塞发布')
    expect(html).toContain('待审看')
    expect(buttonDisabled(html, 'AI 发布')).toBe(true)
    expect(buttonDisabled(html, '视频号发布')).toBe(true)
  })
  it('shows approved status and enables publication only after review', () => {
    const html = render({ ...detail, workflows: [{ ...detail.workflows[0], reviewState: 'approved',
      humanReview: { reviewedAt: '2026-10-30T12:00:00+08:00', version: 'v001', path: 'final.mp4', sha256: 'a'.repeat(64) } }] })
    expect(html).toContain('已审看')
    expect(html).toContain('已标记已审')
    expect(html).toContain('审看时间')
    expect(statusText('reviewed')).toBe('已审看')
  })
  it('lets the user approve quality holds and publish after manual approval', () => {
    const workflow = { ...detail.workflows[0], status: 'needs_revision', qualityHold: { active: true, reason: '坐姿前景膝腿，待用户裁决' } }
    const pending = render({ ...detail, workflows: [workflow] })
    expect(pending).toContain('质检提示，可人工审看后放行')
    expect(pending).toContain(workflow.qualityHold.reason)
    expect(buttonDisabled(pending, 'AI 发布')).toBe(true)
    expect(buttonDisabled(pending, '视频号发布')).toBe(true)
    const reviewed = render({ ...detail, workflows: [{ ...workflow, reviewState: 'approved' }] })
    expect(reviewed).toContain('人工已放行，质检意见已保留')
    expect(reviewed).toMatch(/<button(?![^>]*disabled)[^>]*>.*?AI 发布<\/span><\/button>/)
  })
  it('explains stale media, active tasks, and missing workflows', () => {
    expect(render({ ...detail, workflows: [{ ...detail.workflows[0], reviewState: 'stale' }] })).toContain('成片已变化，待重新审看')
    const submitted = render({ ...detail, workflows: [{ ...detail.workflows[0], reviewReason: '本版已有发布、待核对或替代记录，请处理原任务' }] })
    expect(submitted).toContain('本版已有发布、待核对或替代记录')
    expect(buttonDisabled(submitted, '标记已审')).toBe(true)
    expect(buttonDisabled(submitted, 'AI 发布')).toBe(true)
    expect(buttonDisabled(submitted, '视频号发布')).toBe(true)
    expect(render(detail, true)).toContain('请先处理原任务')
    expect(render({ ...detail, workflows: [{ version: 'v001', status: 'ready_for_review', fileId: 'workflow' }] })).toContain('成片审看暂不可用')
  })
  it('lets imported finals without a workflow be reviewed and explains registration', () => {
    const html = render({ ...detail, workflows: [] })
    expect(html).toContain('外部导入的成片')
    expect(html).toMatch(/<button(?![^>]*disabled)[^>]*>.*?标记已审<\/span><\/button>/)
    expect(buttonDisabled(html, 'AI 发布')).toBe(true)
    expect(buttonDisabled(html, '视频号发布')).toBe(true)
    const taken = render({ ...detail, workflows: [{ ...detail.workflows[0], finalFileId: 'other-final' }] })
    expect(taken).toContain('本版已有工作流记录，但未登记本成片')
    expect(buttonDisabled(taken, '标记已审')).toBe(true)
    expect(buttonDisabled(taken, 'AI 发布')).toBe(true)
    expect(buttonDisabled(taken, '视频号发布')).toBe(true)
  })
  it('asks for the publishing account when the reviewed workflow has none', () => {
    const missing = render({ ...detail, workflows: [{ ...detail.workflows[0], reviewState: 'approved',
      humanReview: { reviewedAt: '2026-11-15T17:15:27+08:00', version: 'v001', path: 'final.mp4', sha256: 'a'.repeat(64) } }] })
    expect(missing).toContain('aria-label="v001 发布账号"')
    expect(missing).toContain('发布账号（工作流尚未确定，必填）')
    expect(missing).toMatch(/<button(?![^>]*disabled)[^>]*>.*?AI 发布<\/span><\/button>/)
    const registered = render({ ...detail, workflows: [{ ...detail.workflows[0], reviewState: 'approved',
      publishingAccount: '已有账号',
      humanReview: { reviewedAt: '2026-11-15T17:15:27+08:00', version: 'v001', path: 'final.mp4', sha256: 'a'.repeat(64) } }] })
    expect(registered).not.toContain('发布账号（工作流尚未确定，必填）')
  })
  it('offers manual publication for a submitted edition whose publish task already ended', () => {
    const workflow: Workflow = { ...detail.workflows[0], status: 'reviewing', reviewState: 'approved',
      publication: { status: 'reviewing', method: 'manager_chrome_cdp', publishClickedAt: '2026-11-18T12:28:11+08:00' } }
    const task: AiTask = { id: 'task', projectId: 'fixture', projectName: '审看片夹具', episode: 'S01E01', version: 'v001',
      target: 'publish', phase: 'publication', status: 'completed', stage: '发布核验完成', message: '发布核验完成',
      sessionId: 'session', createdAt: '2026-11-18T12:22:53+08:00', updatedAt: '2026-11-18T12:28:18+08:00' }
    const html = render({ ...detail, workflows: [workflow] }, false, [task])
    expect(html).toMatch(/<button(?![^>]*disabled)[^>]*>.*?标记已发布<\/span><\/button>/)
    const confirmed = render({ ...detail, workflows: [{ ...workflow, status: 'published',
      publication: { ...workflow.publication, confirmedAt: '2026-11-19T10:00:00+08:00' } }] }, false,
      [{ ...task, manualPublication: { source: 'manager_user', confirmedAt: '2026-11-19T10:00:00+08:00',
        account: 'tiana16919', version: 'v001', receipt: 'r.json', url: '', note: '' } }])
    expect(confirmed).not.toMatch(/<button[^>]*>.*?标记已发布<\/span><\/button>/)
    expect(confirmed).toContain('人工确认发布时间')
    expect(render({ ...detail, workflows: [workflow] }, false, [{ ...task, status: 'running' }]))
      .not.toMatch(/<button[^>]*>.*?标记已发布<\/span><\/button>/)
    expect(render({ ...detail, workflows: [workflow] })).not.toMatch(/<button[^>]*>.*?标记已发布<\/span><\/button>/)
  })
  it('offers discarding a pending publication after the work was deleted on the platform', () => {
    const workflow: Workflow = { ...detail.workflows[0], status: 'reviewing', reviewState: 'approved',
      publication: { status: 'reviewing', method: 'manager_chrome_cdp', publishClickedAt: '2026-11-28T20:10:00+08:00' } }
    const task: AiTask = { id: 'task', projectId: 'fixture', projectName: '审看片夹具', episode: 'S01E01', version: 'v001',
      target: 'publish', phase: 'publication', status: 'completed', stage: '发布核验完成', message: '发布核验完成',
      sessionId: 'session', createdAt: '2026-11-28T20:05:00+08:00', updatedAt: '2026-11-28T20:12:00+08:00' }
    const html = render({ ...detail, workflows: [workflow] }, false, [task])
    expect(html).toMatch(/<button(?![^>]*disabled)[^>]*>.*?作废记录<\/span><\/button>/)
    // 任务仍在运行或没有发布记录时不提供作废入口
    expect(render({ ...detail, workflows: [workflow] }, false, [{ ...task, status: 'running' }]))
      .not.toMatch(/<button[^>]*>.*?作废记录<\/span><\/button>/)
    expect(render({ ...detail, workflows: [workflow] })).not.toMatch(/<button[^>]*>.*?作废记录<\/span><\/button>/)
    // 已作废记录：不再显示入口，也不再占用账号
    const cancelled = render({ ...detail, workflows: [{ ...workflow, status: 'ready_to_publish',
      publication: { status: 'cancelled', method: 'manager_user' } }] }, false, [task])
    expect(cancelled).not.toMatch(/<button[^>]*>.*?作废记录<\/span><\/button>/)
    expect(cancelled).not.toMatch(/<button[^>]*>.*?标记已发布<\/span><\/button>/)
    expect(managerPublicationBlocksAccount([{ account: '账号 A', status: 'cancelled' }], '账号 a')).toBe(false)
    expect(managerPublicationBlocksAccount([{ account: '账号 A', status: 'cancelled', taskId: 'task' }], '账号 a')).toBe(false)
    expect(managerPublicationStatusLabel('cancelled')).toBe('已作废')
  })
  it('offers controlled per-card selection and per-episode select all', () => {
    const html = render()
    expect(html).toContain('全选本集成片')
    expect(html).toContain('本集已选 0 / 1 个')
    expect(html).toContain('选择成片 成片_v001.mp4')
    expect(html).toContain('v001 · 30 B')
    expect(html).not.toContain('dm-finals-batch')
    const selected = render(detail, false, [], ['final'])
    expect(selected).toContain('本集已选 1 / 1 个')
    expect(selected).toMatch(/<input\b[^>]*aria-label="选择成片 成片_v001\.mp4"[^>]*checked=""/)
  })
  it('releases preview media before deletion and restores it after a failed request', () => {
    const video = {
      isConnected: true,
      getAttribute: vi.fn(() => '/fixture.mp4'),
      pause: vi.fn(),
      removeAttribute: vi.fn(),
      load: vi.fn(),
      setAttribute: vi.fn(),
    }
    vi.stubGlobal('document', { querySelectorAll: vi.fn(() => [video]) })
    const restore = releaseFinalPreviews()
    expect(video.pause).toHaveBeenCalledOnce()
    expect(video.removeAttribute).toHaveBeenCalledWith('src')
    expect(video.load).toHaveBeenCalledOnce()
    restore()
    expect(video.setAttribute).toHaveBeenCalledWith('src', '/fixture.mp4')
    expect(video.load).toHaveBeenCalledTimes(2)
  })
  it('does not restore a preview that was unmounted by successful deletion', () => {
    const video = {
      isConnected: false,
      getAttribute: vi.fn(() => '/fixture.mp4'),
      pause: vi.fn(),
      removeAttribute: vi.fn(),
      load: vi.fn(),
      setAttribute: vi.fn(),
    }
    vi.stubGlobal('document', { querySelectorAll: vi.fn(() => [video]) })
    releaseFinalPreviews()()
    expect(video.setAttribute).not.toHaveBeenCalled()
  })
  it('disables final selection while the episode is occupied', () => {
    const html = render(detail, true)
    const checkbox = html.match(/<input\b[^>]*aria-label="选择成片 成片_v001\.mp4"[^>]*>/)?.[0]
    expect(checkbox).toContain('disabled=""')
  })
  it('keeps cross-episode selection deterministic when details refresh', () => {
    const final = detail.videos[0]
    const first = finalSelectionTarget(detail, final)
    const other = { ...first, episode: 'S01E02', fileId: 'other-final', name: '其他集成片.mp4' }
    expect(finalDeletePhrase(2)).toBe('删除2个成片')
    expect(toggleFinalSelectionTarget([other], first, true)).toEqual([other, first])
    expect(toggleFinalSelectionTarget([other, first], first, true)).toEqual([other, first])
    expect(toggleFinalSelectionTarget([other, first], first, false)).toEqual([other])
    expect(reconcileSelectedFinalTargets([other, first], detail)).toEqual([other, first])
    expect(reconcileSelectedFinalTargets([other, first], { ...detail, videos: [] })).toEqual([other])
  })
  it('removes successful cross-episode deletions immediately and keeps failures for retry', () => {
    const first = finalSelectionTarget(detail, detail.videos[0])
    const other = { ...first, episode: 'S01E02', fileId: 'other-final', name: '其他集成片.mp4' }
    const failed = { ...first, fileId: 'failed-final', name: '删除失败.mp4' }
    const unrelated = { ...other, projectId: 'other-project' }
    const result: ProjectFinalDeletionResult = {
      projectId: 'fixture',
      deletions: [{ episode: other.episode, fileId: other.fileId, name: other.name, sizeBytes: 18,
        deletion: { deletedAt: '2026-11-26T12:00:00+08:00', file: { ...detail.videos[0], sizeBytes: 18 },
          removed: { generationOutputs: [], workflows: [], selectionItem: false, retentionLedger: false } } }],
      failures: [{ episode: failed.episode, fileId: failed.fileId, name: failed.name, message: '文件被占用' }],
    }
    expect(reconcileDeletedFinalTargets([other, first, failed, unrelated], result)).toEqual([first, failed, unrelated])
  })
  it('does not offer batch deletion when there are no local finals', () => {
    const html = render({ ...detail, videos: [], workflows: [] })
    expect(html).toContain('dm-finals-empty')
    expect(html).not.toContain('dm-finals-batch')
  })
  it('keeps the tencent channel available for douyin-published versions and blocks duplicates', () => {
    const douyinPublished: Workflow = { ...detail.workflows[0], status: 'published', reviewState: 'approved',
      reviewReason: '本版已有发布、待核对或替代记录，请处理原任务',
      humanReview: { reviewedAt: '2026-11-18T15:13:50+08:00', version: 'v001', path: 'final.mp4', sha256: 'a'.repeat(64) } }
    const html = render({ ...detail, workflows: [douyinPublished] })
    // 抖音按钮被平台守卫禁用，视频号发布按钮保持可用（平台隔离）
    expect(html).toContain('本版已有发布、待核对或替代记录')
    expect(html).toMatch(/<button(?![^>]*disabled)[^>]*>.*?视频号发布<\/span><\/button>/)
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>.*?AI 发布<\/span><\/button>/)
    const alreadyPublished = render({ ...detail, workflows: [{ ...douyinPublished,
      channels: { tencent: { status: 'published', mode: 'publish', account: 'wechat_channels' } } }] })
    expect(alreadyPublished).toMatch(/<button[^>]*disabled=""[^>]*>.*?视频号发布<\/span><\/button>/)
    const publishing = render({ ...detail, workflows: [{ ...douyinPublished,
      channels: { tencent: { status: 'publishing', mode: 'publish', account: 'wechat_channels' } } }] })
    expect(publishing).toContain('正在发布到视频号')
  })
})

describe('open finals folder helper', () => {
  const file = (id: string, absolutePath: string, exists = true) => ({ ...detail.videos[0], id, absolutePath, exists })
  it('collects distinct folders of existing finals with one sample file each', () => {
    const entries = finalsFolderEntries({ ...detail, videos: [
      file('a', 'G:/ws/剧目/03_交付成片/S01E01/a_v001.mp4'),
      file('b', 'G:/ws/剧目/03_交付成片/S01E01/b_v002.mp4'),
      file('missing', 'G:/ws/剧目/03_交付成片/S01E01/c_v003.mp4', false),
      file('c', 'G:/ws/剧目/02_分集制作/S01E01/04_生成素材/视频/v001/c_v001.mp4'),
    ] })
    expect(entries.map(entry => entry.folder)).toEqual(['G:/ws/剧目/03_交付成片/S01E01', 'G:/ws/剧目/02_分集制作/S01E01/04_生成素材/视频/v001'])
    expect(entries[0].first.id).toBe('a')
    expect(entries[1].first.id).toBe('c')
  })
  it('keeps Windows backslash folders distinct and deduplicates', () => {
    const entries = finalsFolderEntries({ ...detail, videos: [
      file('a', 'G:\\ws\\剧目\\03_交付成片\\S01E01\\a_v001.mp4'),
      file('b', 'G:\\ws\\剧目\\03_交付成片\\S01E01\\b_v002.mp4'),
      file('c', 'G:\\ws\\剧目\\02_分集制作\\S01E01\\04_生成素材\\视频\\v001\\c_v001.mp4'),
    ] })
    expect(entries.map(entry => entry.folder)).toEqual(['G:\\ws\\剧目\\03_交付成片\\S01E01', 'G:\\ws\\剧目\\02_分集制作\\S01E01\\04_生成素材\\视频\\v001'])
    expect(entries[0].first.id).toBe('a')
  })
  it('prefers the delivery folder and falls back to the first folder', () => {
    const withDelivery = finalsFolderEntries({ ...detail, videos: [
      file('c', 'G:/ws/剧目/02_分集制作/S01E01/04_生成素材/视频/v001/c_v001.mp4'),
      file('a', 'G:/ws/剧目/03_交付成片/S01E01/a_v001.mp4'),
    ] })
    expect(preferredFinalsFolder(withDelivery)?.first.id).toBe('a')
    const withoutDelivery = finalsFolderEntries({ ...detail, videos: [
      file('c', 'G:/ws/剧目/02_分集制作/S01E01/04_生成素材/视频/v001/c_v001.mp4'),
      file('d', 'G:/ws/剧目/03_交付成片/S01E01/d_v002.mp4', false),
    ] })
    expect(preferredFinalsFolder(withoutDelivery)?.first.id).toBe('c')
    expect(preferredFinalsFolder([])).toBeNull()
  })
})
