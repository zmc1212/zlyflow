import { useEffect, useRef, useState } from 'react'
import { Alert, Button, Empty, Modal, Space, Spin, message } from 'antd'
import { Chrome, CircleCheck, Plus, RefreshCw, Square, UserRound } from 'lucide-react'
import { api, errorText, type BrowserAccount, type BrowserAccountEnrollment, type BrowserAccountsResponse, type BrowserChannel } from './api'

export const browserAccountLabel = (account: BrowserAccount) => account.nickname?.trim() || account.account.trim()

const browserAccountKey = (value?: string) => (value || '').normalize('NFKC').trim().toLocaleLowerCase()

const sameBrowserAccountValue = (left?: string, right?: string) => {
  const a = browserAccountKey(left)
  const b = browserAccountKey(right)
  if (!a || !b) return false
  if (a === b) return true
  if (/^\d+$/.test(a) && /^\d+$/.test(b)) return a.replace(/^0+/, '') === b.replace(/^0+/, '')
  return false
}

export type BrowserAccountDisplay = { primary: string; handle: string; fallback: string }

/** Keep the routing key out of the visible identity unless it is the only useful distinction. */
export const browserAccountDisplay = (account: BrowserAccount): BrowserAccountDisplay => {
  const routingKey = account.account.trim()
  const nickname = account.nickname?.trim() || ''
  const douyinId = account.douyinId?.trim() || ''
  const handle = douyinId && !sameBrowserAccountValue(douyinId, nickname) && (!nickname || !sameBrowserAccountValue(douyinId, routingKey))
    ? douyinId
    : ''
  const primary = nickname || '昵称未读取'
  const fallback = nickname || handle || !routingKey ? '' : `账号：${routingKey}`
  return { primary, handle, fallback }
}

export const mergeBrowserAccount = (accounts: BrowserAccount[], added?: BrowserAccount | string) => {
  if (!added) return accounts
  const value: BrowserAccount = typeof added === 'string' ? { account: added } : added
  const key = value.account.trim().toLocaleLowerCase()
  if (!key) return accounts
  const index = accounts.findIndex(item => item.account.trim().toLocaleLowerCase() === key)
  if (index < 0) return [...accounts, { ...value, account: value.account.trim() }]
  return accounts.map((item, itemIndex) => itemIndex === index ? { ...item, ...value, account: value.account.trim() } : item)
}

type ManagerAccountsProps = {
  open: boolean
  onClose: () => void
  accounts?: BrowserAccount[]
  pending?: BrowserAccountEnrollment | null
  legacyAvailable?: boolean
  onAccountsChanged?: (accounts: BrowserAccount[]) => void
  onLegacyAvailableChanged?: (available: boolean) => void
  onPendingChanged?: (pending: BrowserAccountEnrollment | null) => void
}

export default function ManagerAccounts({ open, onClose, accounts = [], pending: externalPending = null, legacyAvailable = false, onAccountsChanged, onLegacyAvailableChanged, onPendingChanged }: ManagerAccountsProps) {
  const [pending, setPending] = useState<BrowserAccountEnrollment | null>(externalPending)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [launching, setLaunching] = useState('')
  const timer = useRef<number | null>(null)

  useEffect(() => {
    setPending(externalPending || null)
  }, [externalPending?.id, externalPending?.status])

  useEffect(() => {
    if (pending?.id && timer.current === null) scheduleCheck(pending.id)
  }, [pending?.id])

  useEffect(() => () => {
    if (timer.current !== null) window.clearTimeout(timer.current)
  }, [])

  function setEnrollment(value: BrowserAccountEnrollment | null) {
    setPending(value)
    onPendingChanged?.(value)
  }

  function applyResult(result: BrowserAccountsResponse) {
    const merged = mergeBrowserAccount(result.accounts || accounts, result.addedAccount)
    if (result.accounts || result.addedAccount) onAccountsChanged?.(merged)
    if (result.legacyAvailable !== undefined) onLegacyAvailableChanged?.(result.legacyAvailable)
    const nextPending = result.pending
      ? { ...result.pending, browserRunning: result.pending.browserRunning ?? result.browserRunning }
      : null
    setEnrollment(nextPending)
    if (result.message) setNotice(result.message)
    return merged
  }

  function scheduleCheck(id: string) {
    if (timer.current !== null) window.clearTimeout(timer.current)
    timer.current = window.setTimeout(() => { timer.current = null; void checkEnrollment(id) }, 1500)
  }

  async function checkEnrollment(id: string) {
    if (!id) return
    setBusy('check'); setError('')
    try {
      const result = await api<BrowserAccountsResponse>(`/ai/browser-accounts/enroll/${encodeURIComponent(id)}/check`, 'POST')
      applyResult(result)
      if (result.pending?.id === id) scheduleCheck(id)
      else if (result.addedAccount) message.success(result.message || `已识别并登记账号「${typeof result.addedAccount === 'string' ? result.addedAccount : browserAccountLabel(result.addedAccount)}」`)
    } catch (e) {
      setError(errorText(e))
      // A temporary backend restart must not discard the enrollment; retry while the
      // server still reports the same pending id, and let the user reopen the window.
      if (pending?.id === id) scheduleCheck(id)
    } finally { setBusy('') }
  }

  async function startEnrollment() {
    if (pending || busy) return
    setBusy('start'); setError(''); setNotice('')
    try {
      const result = await api<BrowserAccountsResponse>('/ai/browser-accounts/enroll', 'POST')
      applyResult(result)
      if (result.pending?.id) scheduleCheck(result.pending.id)
      else if (result.addedAccount) message.success(result.message || '管理器账号已登记')
      else if (result.message) message.info(result.message)
    } catch (e) { setError(errorText(e)) } finally { setBusy('') }
  }

  async function cancelEnrollment() {
    if (!pending?.id || busy) return
    const id = pending.id
    if (timer.current !== null) { window.clearTimeout(timer.current); timer.current = null }
    setBusy('cancel'); setError('')
    try {
      const result = await api<BrowserAccountsResponse>(`/ai/browser-accounts/enroll/${encodeURIComponent(id)}`, 'DELETE')
      applyResult(result)
      message.info(result.message || '已取消新增账号')
    } catch (e) { setError(errorText(e)) } finally { setBusy('') }
  }

  async function reopenEnrollment() {
    if (!pending?.id || busy) return
    setBusy('reopen'); setError('')
    try {
      const result = await api<BrowserAccountsResponse>('/ai/browser-accounts/enroll', 'POST')
      applyResult(result)
      if (result.pending?.id) scheduleCheck(result.pending.id)
      else if (result.addedAccount) message.success(result.message || '管理器账号已登记')
    } catch (e) { setError(errorText(e)) } finally { setBusy('') }
  }

  async function importLegacy() {
    if (busy) return
    setBusy('legacy'); setError(''); setNotice('')
    try {
      const result = await api<BrowserAccountsResponse>('/ai/browser-accounts/import-legacy', 'POST')
      applyResult(result)
      if (result.addedAccount && result.legacyAvailable === undefined) onLegacyAvailableChanged?.(false)
      if (result.addedAccount) message.success(result.message || '已识别并登记原有登录账号')
      else if (result.message) message.info(result.message)
    } catch (e) { setError(errorText(e)) } finally { setBusy('') }
  }

  async function launchAccount(account: BrowserAccount) {
    const target = account.account.trim()
    if (!target || launching) return
    setLaunching(target); setError('')
    try {
      const result = await api<BrowserChannel>('/ai/browser-channel/launch', 'POST', { account: target })
      if (result.identityStatus === 'verified') {
        message.success(result.message || `已确认管理器 Chrome 登录账号「${result.observedAccount || target}」`)
        try {
          const directory = await api<BrowserAccountsResponse>('/ai/browser-accounts')
          if (Array.isArray(directory.accounts)) onAccountsChanged?.(directory.accounts)
          if (directory.legacyAvailable !== undefined) onLegacyAvailableChanged?.(directory.legacyAvailable)
        } catch {
          // The identity check succeeded even if the follow-up directory refresh races a restart.
          setNotice('已确认登录账号。昵称列表暂未刷新，请稍后重新打开 Chrome。')
        }
      }
      else if (result.identityStatus === 'mismatch') message.warning(result.message || `当前 Chrome 账号为「${result.observedAccount || '未知'}」，需要「${target}」`)
      else message.info(result.message || `已打开管理器 Chrome，请登录账号「${target}」`)
    } catch (e) { setError(errorText(e)) } finally { setLaunching('') }
  }

  return <Modal title="管理器账号" open={open} onCancel={onClose} footer={null} width={620} zIndex={1100} destroyOnHidden={false}>
    <p className="dm-muted">每个账号使用独立的 Chrome 配置。点击「新增账号」，在弹出的抖音页面扫码登录，管理器会自动登记。</p>
    {error && <Alert type="error" showIcon closable title="账号操作未完成" description={error} onClose={() => setError('')} />}
    {notice && <Alert type="info" showIcon closable title="管理器账号" description={notice} onClose={() => setNotice('')} />}
    {pending && <Alert type="info" showIcon title="正在等待抖音扫码登录"
      description={pending.message || (pending.browserRunning === false ? '登录窗口当前未运行，请点击“重新打开登录窗口”后扫码。' : '已打开专用 Chrome。请在窗口中完成扫码，管理器会自动识别账号并登记。')}
      action={<Space size="small"><Button size="small" icon={<RefreshCw size={13} />} loading={busy === 'reopen'} disabled={!!busy} onClick={() => void reopenEnrollment()}>重新打开登录窗口</Button><Button size="small" danger icon={<Square size={13} />} loading={busy === 'cancel'} disabled={!!busy} onClick={() => void cancelEnrollment()}>取消新增</Button></Space>} />}
    <div className="dm-inline" style={{ margin: '14px 0' }}>
      <Button type="primary" icon={<Plus size={15} />} loading={busy === 'start'} disabled={!!pending || !!busy} onClick={() => void startEnrollment()}>新增账号</Button>
      {legacyAvailable && <Button title="导入原有登录" icon={<UserRound size={14} />} loading={busy === 'legacy'} disabled={!!pending || !!busy} onClick={() => void importLegacy()}>识别原有账号</Button>}
      {busy === 'check' && <span className="dm-muted"><Spin size="small" /> 正在检测扫码结果…</span>}
    </div>
    {accounts.length ? <div className="dm-form">
      <strong>已登记账号</strong>
      {accounts.map(account => {
        const display = browserAccountDisplay(account)
        return <div className="dm-inline" key={account.account} style={{ justifyContent: 'space-between', marginTop: 10 }}>
          <Space size="small"><UserRound size={16} /><strong>{display.primary}</strong>{display.fallback && <span className="dm-muted">{display.fallback}</span>}{display.handle && <span className="dm-muted">抖音号：{display.handle}</span>}</Space>
          <Button size="small" icon={<Chrome size={14} />} loading={launching === account.account.trim()} disabled={!!launching || !!busy}
            onClick={() => void launchAccount(account)}>打开 Chrome</Button>
        </div>
      })}
    </div> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="还没有登记管理器账号" />}
    <p className="dm-muted" style={{ marginTop: 16 }}><CircleCheck size={14} style={{ verticalAlign: '-2px', marginRight: 4 }} />登录保存在各自的本机 Chrome 配置中。发布前会再次核对任务的目标账号。</p>
  </Modal>
}
