import { useEffect, useRef, useState } from 'react'
import { Alert, AutoComplete, Button, DatePicker, Drawer, Empty, Form, Input, InputNumber, Radio, Select, Space, Spin, Switch, Table, Tag, message } from 'antd'
import dayjs, { type Dayjs } from 'dayjs'
import utc from 'dayjs/plugin/utc'
import 'dayjs/locale/zh-cn'
import datePickerLocale from 'antd/es/date-picker/locale/zh_CN'
import { CalendarClock, Chrome, Settings } from 'lucide-react'
import AiModelFields from './AiModelFields'
import { dedupeManagerAccounts, managerAccountLabel, managerAccountOptions } from './Finals'
import { api, coverSourceOptions, errorText, type AiSettings, type AiTask, type BrowserAccount, type BrowserChannel, type CoverSource, type Episode, type ProjectDetail, type PublishOption, type PublishOptions } from './api'

dayjs.extend(utc)
export const beijingTime = (value?: string) => dayjs(value).utcOffset(480).locale('zh-cn')
export const publishTimeText = (value: string) => beijingTime(value).format('YYYY-MM-DD HH:mm')
// A calendar selection always represents the Beijing wall clock shown beside it.
export const publishTimeISO = (value: Dayjs) => value.format('YYYY-MM-DDTHH:mm:ss') + '+08:00'
// A ready version can be reserved as is; a needsAccount version becomes schedulable once the user fills the account.
export const schedulableVersion = (versions: PublishOption['versions']) => versions.find(version => version.ready || version.needsAccount)
export const scheduleDefaults = (episodes: Episode[], options: PublishOption[], startAt: Dayjs, interval: number) => episodes.map((episode, index) => ({
  episode: episode.id, version: schedulableVersion(options.find(item => item.episode === episode.id)?.versions || [])?.version,
  publishAt: startAt.add(index * interval, 'minute'),
}))
export const scheduleManagerAccount = (version?: PublishOption['versions'][number], entry?: { account?: string }) =>
  (version?.account || entry?.account || '').trim()
export const scheduleManagerAccountOptions = (profiles: BrowserAccount[], legacyAccount = '') =>
  managerAccountOptions(profiles, legacyAccount).map(profile => ({ value: profile.account, label: managerAccountLabel(profile), title: profile.account }))

export function PublishScheduleDrawer({ project, episodes, settingsOpen, onClose, onSettings, onCreated, onOpenAccounts, managerAccounts: registeredAccountsProp }: {
  project: ProjectDetail; episodes: Episode[]; settingsOpen: boolean; onClose: () => void; onSettings: () => void; onCreated: (tasks: AiTask[]) => void;
  onOpenAccounts?: () => void; managerAccounts?: BrowserAccount[]
}) {
  const [form] = Form.useForm()
  const [settings, setSettings] = useState<AiSettings | null>(null)
  const [options, setOptions] = useState<PublishOption[]>([])
  const [knownAccounts, setKnownAccounts] = useState<string[]>([])
  const [managerChannels, setManagerChannels] = useState<Record<string, BrowserChannel>>({})
  const [managerChannelBusy, setManagerChannelBusy] = useState('')
  const [coverSource, setCoverSource] = useState<CoverSource>('local')
  const [channel, setChannel] = useState<'agent' | 'manager'>('agent')
  const [autoPublish, setAutoPublish] = useState(true)
  const [loading, setLoading] = useState(true), [busy, setBusy] = useState(false), [error, setError] = useState('')
  const [startAt, setStartAt] = useState<Dayjs | null>(beijingTime().add(1, 'day').hour(10).minute(0).second(0))
  const [interval, setInterval] = useState<number | null>(60)
  const defaults = useRef({ startAt, interval })
  const autoCoverApplied = useRef(false)
  const selectedEntries = Form.useWatch('entries', form)
  const selectedAgent = Form.useWatch('agentId', form) || 'codex'
  const agentReady = settings?.agents?.find(agent => agent.id === selectedAgent)?.ready ?? settings?.ready ?? false
  const managerSupported = settings?.scheduledManagerPublishSupported === true && settings.browserChannel?.chromeReady === true
  const managerIdentitySupported = settings?.managerAccountProfilesSupported === true
  const managerAccountSettingsSupported = settings?.managerAccountSettingsSupported === true
  const registeredManagerProfiles = registeredAccountsProp || []
  const registeredManagerAccounts = dedupeManagerAccounts(registeredManagerProfiles)
  const managerDirectoryEnabled = managerAccountSettingsSupported
  const episodeKey = episodes.map(episode => episode.id).join(',')
  useEffect(() => {
    if (settingsOpen) return
    let active = true
    setLoading(true); setError('')
    Promise.all([api<AiSettings>('/ai/settings'), api<PublishOptions>(`/projects/${project.id}/publish-options?coverSource=${coverSource}`)]).then(([config, choices]) => {
      if (!active) return
      setSettings(config); setOptions(choices.episodes); setKnownAccounts(choices.knownAccounts || [])
      if (!autoCoverApplied.current && config.coverSourceSelectionSupported === true) {
        autoCoverApplied.current = true
        setCoverSource('douyin_recommended')
        return
      }
      if (!config.publishSchedulingSupported) throw new Error('当前版本尚未支持定时发布，请更新后再预约。')
      if (!config.publishCoverPreparationSupported) throw new Error('当前版本尚未支持自动补封面，请等活动任务结束后更新再预约。')
      form.setFieldsValue({ agentId: config.agentId || 'codex', model: config.model, codexExe: config.codexExe, agentConfigs: config.agentConfigs,
        ...form.getFieldsValue(true),
        entries: (form.getFieldValue('entries') || scheduleDefaults(episodes, choices.episodes, defaults.current.startAt || beijingTime().add(1, 'hour'), defaults.current.interval || 60))
          .map((entry: { episode: string; version?: string }) => ({ ...entry, version: entry.version || schedulableVersion(choices.episodes.find(item => item.episode === entry.episode)?.versions || [])?.version })) })
    }).catch(e => { if (active) setError(errorText(e)) }).finally(() => { if (active) setLoading(false) })
    return () => { active = false }
    // Batch timing edits are applied explicitly, without resetting individual row edits.
  }, [project.id, episodeKey, settingsOpen, coverSource, form])
  useEffect(() => {
    if (channel !== 'manager' || !managerDirectoryEnabled || !registeredManagerAccounts.length) return
    const entries = form.getFieldValue('entries') || []
    const defaultAccount = registeredManagerAccounts[0].account
    const next = entries.map((entry: { episode: string; version?: string; account?: string }) => {
      if (entry.account) return entry
      const version = options.find(item => item.episode === entry.episode)?.versions.find(value => value.version === entry.version)
      return version?.needsAccount ? { ...entry, account: defaultAccount } : entry
    })
    if (JSON.stringify(next) !== JSON.stringify(entries)) form.setFieldValue('entries', next)
  }, [channel, managerDirectoryEnabled, registeredManagerAccounts, options, form])
  useEffect(() => {
    // The dedicated Chrome channel always picks the Douyin-recommended cover on the publish page.
    if (channel === 'manager') setCoverSource('douyin_recommended')
  }, [channel])
  const managerAccountKey = (account: string) => account.trim().toLocaleLowerCase()
  function selectedVersionAt(index: number) {
    const episode = episodes[index]
    const selected = selectedEntries?.[index]?.version
    return options.find(item => item.episode === episode.id)?.versions.find(version => version.version === selected)
  }
  function managerAccountAt(index: number, entries = selectedEntries) {
    return scheduleManagerAccount(selectedVersionAt(index), entries?.[index])
  }
  const selectedManagerAccounts = [...new Set(episodes.map((_, index) => managerAccountAt(index)).filter(Boolean))]
  function managerChannelFor(account: string) {
    return managerChannels[managerAccountKey(account)]
  }
  async function launchManagerChannel(account: string) {
    const target = account.trim()
    if (!target) {
      setError('请先选择版本并填写发布账号，再打开对应账号的管理器 Chrome')
      return
    }
    setManagerChannelBusy(managerAccountKey(target)); setError('')
    try {
      const result = await api<BrowserChannel>('/ai/browser-channel/launch', 'POST', { account: target })
      setManagerChannels(current => ({ ...current, [managerAccountKey(target)]: result }))
      if (result.identityStatus === 'verified') message.success(result.message || `已确认管理器 Chrome 登录账号「${result.observedAccount || target}」`)
      else if (result.identityStatus === 'mismatch') message.warning(result.message || `当前 Chrome 账号为「${result.observedAccount || '未知'}」，需要「${target}」`)
      else message.info(result.message || `已打开管理器 Chrome，请登录账号「${target}」后再核对`)
    } catch (e) { setError(errorText(e)) } finally { setManagerChannelBusy('') }
  }
  function applyInterval() {
    if (!startAt || !interval) return
    const entries = form.getFieldValue('entries') || []
    form.setFieldValue('entries', entries.map((entry: object, index: number) => ({ ...entry, publishAt: startAt.add(index * interval, 'minute') })))
  }
  async function create() {
    setBusy(true); setError('')
    try {
      const values = await form.validateFields()
      if (coverSource === 'douyin_recommended' && !settings?.coverSourceSelectionSupported) throw new Error('当前版本尚未支持抖音推荐封面，请更新后再预约。')
      const created = await api<AiTask[]>('/ai/publish-schedules', 'POST', { projectId: project.id,
        agentId: channel === 'manager' ? undefined : values.agentId,
        model: channel === 'manager' ? '' : values.model || '', instruction: values.instruction || '', coverSource,
        publishChannel: channel, autoPublish: channel === 'manager' ? autoPublish : false,
        entries: values.entries.map((entry: { episode: string; version: string; account?: string; publishAt: Dayjs }) => ({ ...entry, account: entry.account || '', publishAt: publishTimeISO(entry.publishAt) })) })
      message.success(`已预约 ${created.length} 集抖音发布`); onCreated(created)
    } catch (e) { setError(errorText(e)) } finally { setBusy(false) }
  }
  const unavailable = episodes.some(episode => !schedulableVersion(options.find(item => item.episode === episode.id)?.versions || []))
  return <Drawer title={`定时发布到抖音 · 已选 ${episodes.length} 集`} open onClose={onClose} size={860}
    extra={<Button icon={<Settings size={14} />} onClick={onSettings}>AI 设置</Button>}
    footer={<div className="dm-schedule-footer"><span className="dm-muted">全部时间均为北京时间（UTC+8）</span><Button type="primary" icon={<CalendarClock size={15} />} loading={busy}
      disabled={loading || (channel === 'agent' && (!agentReady || !settings?.publishSchedulingSupported || !settings.publishCoverPreparationSupported)) || unavailable} onClick={() => void create()}>确认预约 {episodes.length} 集</Button></div>}>
    <p className="dm-muted">{project.name} · 选择已有成片的后期版本和发布封面，到点再发布。</p>
    <div className="dm-inline"><strong>发布通道</strong><Radio.Group value={channel} onChange={e => setChannel(e.target.value)} disabled={loading || busy}
      options={[{ value: 'agent', label: 'AI 执行器会话' }, { value: 'manager', label: '管理器专用 Chrome', disabled: !managerSupported }]} /></div>
    {channel === 'manager' ? <>
      <Alert type="info" showIcon title="到点后由管理器专用 Chrome 自动发布"
        description={`不启动 AI 会话，由管理器自己的发布 Chrome 打开抖音发布页：上传成片、填写文案、选择抖音 AI 智能推荐首图设置横竖封面。${autoPublish ? '准备完成后按本次授权自动点击发布一次，并读取创作者中心结果落回执。' : '准备完成后停在发布按钮前，等待你在任务页点击“确认发布”。'}`} />
      <div className="dm-inline"><strong>到点自动点击发布</strong><Switch checked={autoPublish} onChange={setAutoPublish} checkedChildren="已授权" unCheckedChildren="人工确认" disabled={loading || busy} /></div>
      {autoPublish && <p className="dm-muted">开启后到点即真实发布，无法在管理器内撤回；登录失效、验证码或封面推荐不可用时会保留现场并停止，不会重复点击。</p>}
      {managerIdentitySupported
        ? <Alert type="info" showIcon title="运行前准备管理器 Chrome 账号"
          description={selectedManagerAccounts.length ? '可先按目标账号打开专用 Chrome；这里显示最近一次打开结果，发布前会再次核对当前账号，并在上传前阻止账号不匹配。预约提交不受缓存状态影响。' : '先选择后期版本；有目标账号后可在下方打开对应账号的 Chrome。'} />
        : <p className="dm-muted">当前版本尚未启用账号核对；预约前请人工确认专用 Chrome 已登录本批次使用的抖音账号。</p>}
      {managerIdentitySupported && selectedManagerAccounts.length > 0 && <Space wrap>
        {selectedManagerAccounts.map(account => {
          const identity = managerChannelFor(account)
          return <Space size="small" key={account}><Tag>{`目标账号：${account}`}</Tag>
            <Button size="small" icon={<Chrome size={14} />} loading={managerChannelBusy === managerAccountKey(account)} disabled={loading || busy}
              onClick={() => void launchManagerChannel(account)}>{identity?.identityStatus === 'verified' ? '重新核对账号' : '打开并核对账号'}</Button>
            {identity?.identityStatus === 'verified' && <Tag color="success">已核对：{identity.observedAccount || account}</Tag>}
            {identity?.identityStatus === 'mismatch' && <Tag color="error">当前：{identity.observedAccount || '未知'}</Tag>}
            {identity?.identityStatus === 'unverified' && <Tag color="warning">未确认当前登录账号</Tag>}
            {identity?.message && <span className="dm-muted">{identity.message}</span>}
          </Space>
        })}
      </Space>}
    </> : <p className="dm-muted">AI 执行器通道由所选 Agent 打开浏览器完成发布；只有具备浏览器操作能力的执行器（如 Codex）可自动发布。</p>}
    <div className="dm-inline"><strong>发布封面</strong><Select aria-label="预约封面来源" value={coverSource} onChange={setCoverSource} disabled={loading || busy || channel === 'manager'} style={{ width: 340 }}
      options={coverSourceOptions.map(option => ({ ...option, disabled: option.value === 'douyin_recommended' && !settings?.coverSourceSelectionSupported }))} /></div>
    <Alert type="info" showIcon title={coverSource === 'douyin_recommended' ? '到点后使用抖音 AI 智能推荐首图' : '缺封面自动补齐，已有合格图片直接复用'}
      description={`${coverSource === 'douyin_recommended' ? '不提前生成本地封面；到点后从发布页选择推荐第一张图，分别保存为横、竖封面并核验。推荐不可用时保留现场并提示。' : '确认预约即开始准备缺失封面和必要文案，不用另行确认。'}请保持管理器运行、电脑唤醒与 Chrome 登录；上传、排队或验证码可能推迟实际发布。重启时过期或休眠迟到超过 5 分钟的预约需重新排期。`} />
    {error && <Alert type="error" showIcon title={error} />}
    {settings && channel === 'agent' && !agentReady && <Alert type="warning" showIcon title="请先配置 AI 执行器" action={<Button onClick={onSettings}>AI 设置</Button>} />}
    {loading ? <Spin description="正在核对各集可发布版本…" /> : <Form form={form} layout="vertical" className="dm-form">
      <div className="dm-schedule-batch"><strong>按间隔批量填入</strong><Space wrap><DatePicker locale={datePickerLocale} aria-label="批量首集发布时间" value={startAt} onChange={setStartAt} showTime={{ format: 'HH:mm' }} format="YYYY-MM-DD HH:mm" allowClear={false} />
        <InputNumber aria-label="发布间隔分钟" value={interval} onChange={setInterval} min={1} max={10080} precision={0} suffix="分钟" />
        <Button disabled={!startAt || !interval} onClick={applyInterval}>填入各集时间</Button></Space></div>
      <Table<Episode> rowKey="id" dataSource={episodes} pagination={false} size="small" scroll={{ x: 650 }} columns={[
        { title: '集数', width: 160, render: (_, episode) => <><strong>{episode.id}</strong><div className="dm-muted">{episode.title}</div></> },
        { title: '后期版本与账号', width: 270, render: (_, episode, index) => {
          const versions = options.find(item => item.episode === episode.id)?.versions || []
          const selectedVersion = versions.find(version => version.version === selectedEntries?.[index]?.version)
          return <><Form.Item name={['entries', index, 'episode']} hidden><Input /></Form.Item><Form.Item name={['entries', index, 'version']} rules={[{ required: true, message: '请选择可发布版本' }]}>
            <Select aria-label={`${episode.id} 后期版本`} options={versions.map(version => ({ value: version.version, disabled: !version.ready && !version.needsAccount,
              label: version.ready ? `${version.version} · ${version.account}${version.needsCoverPreparation ? ' · 自动补封面' : ''}`
                : `${version.version} · ${version.needsRegistration ? '外部成片 · 填账号后自动登记工作流' : version.needsAccount ? '需填发布账号' : '不可预约'}`, title: version.reason }))} /></Form.Item>
            {selectedVersion?.needsAccount && <>
              <Form.Item name={['entries', index, 'account']} rules={[{ required: true, message: '请选择本剧发布账号' }]} className="dm-schedule-account">
                {channel === 'manager' && managerDirectoryEnabled
                  ? <Select aria-label={`${episode.id} 管理器发布账号`} showSearch optionFilterProp="label"
                    disabled={!registeredManagerAccounts.length && !selectedEntries?.[index]?.account}
                    placeholder="选择已登记的管理器账号"
                    options={scheduleManagerAccountOptions(registeredManagerProfiles, selectedEntries?.[index]?.account || '')} />
                  : <AutoComplete aria-label={`${episode.id} 发布账号`} options={knownAccounts.map(account => ({ value: account }))} maxLength={80}
                    placeholder={channel === 'manager' ? '发布账号（需与专用 Chrome 登录一致）' : '发布账号'} />}
              </Form.Item>
              {channel === 'manager' && managerDirectoryEnabled && onOpenAccounts && <Button size="small" onClick={onOpenAccounts}>管理器账号</Button>}
            </>}
            {selectedVersion?.needsRegistration && <Tag color="processing">预约时自动登记本集成片工作流</Tag>}
            {selectedVersion?.needsCoverPreparation && <Tag color="processing">预约后自动准备封面{selectedVersion.missingCovers?.length ? `：${selectedVersion.missingCovers.map(kind => kind === 'landscape' ? '横版' : '竖版').join('、')}` : '与登记'}</Tag>}
            {!versions.some(version => version.ready || version.needsAccount) && <div className="dm-schedule-unavailable">{versions[0]?.reason || '本集还没有可用的成片文件，请先导出或导入成片后再预约。'}</div>}</>
        } },
        { title: '发布时间（北京时间）', width: 230, render: (_, episode, index) => <Form.Item name={['entries', index, 'publishAt']} rules={[{ required: true, message: '请设置发布时间' },
          { validator: (_, value: Dayjs | null) => !value || dayjs(publishTimeISO(value)).isAfter(dayjs()) ? Promise.resolve() : Promise.reject(new Error('请选择未来时间')) }]}>
          <DatePicker locale={datePickerLocale} aria-label={`${episode.id} 发布时间`} showTime={{ format: 'HH:mm' }} format="YYYY-MM-DD HH:mm" allowClear={false} /></Form.Item> },
      ]} />
      {unavailable && <Alert type="warning" showIcon title="部分集数尚不可预约" description="需要已有成片并确定发布账号；只有缺账号的版本可以在上方“发布账号”中填写本剧账号后预约，外部导入的成片会在预约时自动登记工作流，缺失封面将自动补齐。已发布、待核对、质检阻断、成片缺失或已有任务的集数请先处理原任务，或返回取消勾选。" />}
      {channel === 'agent' && <AiModelFields form={form} enabled={!settingsOpen && !!settings?.modelSelectionSupported} agents={settings?.agents} />}
      <Form.Item label="发布补充要求（可选）" name="instruction"><Input.TextArea rows={2} maxLength={12000} placeholder="例如：沿用本剧账号与合集，发布已有成片。" /></Form.Item>
    </Form>}
  </Drawer>
}

export function TaskScheduleControls({ task, reload }: { task: AiTask; reload: () => void }) {
  const [value, setValue] = useState<Dayjs | null>(null), [busy, setBusy] = useState(false)
  useEffect(() => { setValue(beijingTime(task.schedule?.publishAt)) }, [task.id, task.schedule?.publishAt])
  if (!task.schedule) return null
  const editable = ['scheduled_for_publish', 'schedule_missed', 'schedule_cancelled'].includes(task.status) && !task.publishQueue
  async function save(cancel = false) {
    if (!task.schedule || (!cancel && !value)) return
    setBusy(true)
    try {
      if (cancel) await api(`/ai/tasks/${task.id}/stop`, 'POST')
      else await api(`/ai/tasks/${task.id}/schedule`, 'PUT', { publishAt: publishTimeISO(value!), expectedPublishAt: task.schedule.publishAt })
      message.success(cancel ? '已取消预约' : '发布时间已更新'); reload()
    } catch (e) { message.error(errorText(e)) } finally { setBusy(false) }
  }
  return <div className="dm-schedule-task"><div className="dm-inline"><CalendarClock size={17} /><strong>{publishTimeText(task.schedule.publishAt)}（北京时间）</strong><Tag>{task.schedule.snapshot.account}</Tag></div>
    <p className="dm-muted">{task.schedule.publishChannel === 'manager'
      ? (task.schedule.autoPublish === false
        ? '到点后由管理器专用 Chrome 准备发布页（上传、文案、AI 推荐封面），停在发布按钮前等待你确认。'
        : '到点后由管理器专用 Chrome 自动准备并按预约授权自动点击发布一次，结果以创作者中心核验为准。')
      : task.coverSource === 'douyin_recommended' ? '到点后选择抖音 AI 智能推荐第一张图，分别应用为横、竖封面；不生成本地封面。'
        : task.schedule.autoCovers ? '预约后自动准备缺失封面，已有合格图片直接复用；到点后继续原会话发布。' : '到点后进入发布队列。'}请保持管理器运行和电脑唤醒，成片或账号变化时停止核对。</p>
    {task.schedule.needsCoverPreparation && <Tag color="processing">{task.phase === 'cover_preparation' ? '正在自动准备封面' : '缺封面已安排自动补齐'}</Tag>}
    {editable && <Space wrap><DatePicker locale={datePickerLocale} aria-label="修改预约时间" value={value} onChange={setValue} showTime={{ format: 'HH:mm' }} format="YYYY-MM-DD HH:mm" allowClear={false} />
      <Button loading={busy} disabled={!value || !dayjs(publishTimeISO(value)).isAfter(dayjs())} onClick={() => void save()}>{task.status === 'scheduled_for_publish' ? '保存改期' : '重新预约'}</Button>
      {task.status === 'scheduled_for_publish' && <Button danger loading={busy} onClick={() => void save(true)}>取消预约</Button>}</Space>}
  </div>
}

export function EmptySchedules() {
  return <div className="dm-empty"><Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="还没有定时发布预约" /><p className="dm-muted">打开一集点击“定时发布”，也可右键集数或从“更多操作”进入；多集请用“批量排期”。</p></div>
}
