import { useEffect, useState } from 'react'
import { Alert, Button, Form, Input, InputNumber, Radio, Select, message } from 'antd'
import { ExternalLink, ShieldCheck } from 'lucide-react'
import { api, errorText } from './api'
import { setVisibleInterval } from '../visibleInterval'

type Field = { type?: string; title?: string; description?: string; enum?: unknown[]; enumNames?: string[]; oneOf?: { const: unknown; title?: string }[]; anyOf?: { const: unknown; title?: string }[]; minimum?: number; maximum?: number; minLength?: number; maxLength?: number; items?: Field }
type Question = { id: string; header: string; question: string; isOther?: boolean; isSecret?: boolean; options?: { label: string; description: string }[] }
type Request = { id: string; kind: string; title: string; reason: string; method: string; cwd?: string; command?: string; permissions?: object; scopeSummary?: string[]; network?: { host?: string; protocol?: string }; path?: string; questions?: Question[]; canAccept: boolean; unsupported?: string; serverName?: string; mode?: string; url?: string; origin?: string; schema?: { properties: Record<string, Field>; required?: string[] } }
function choices(field: Field) {
  if (field.enum) return field.enum.map((value, index) => ({ value: value as string, label: field.enumNames?.[index] || String(value) }))
  return (field.oneOf || field.anyOf || []).filter(x => 'const' in x).map(x => ({ value: x.const as string, label: x.title || String(x.const) }))
}

function RequestCard({ request, taskId, onAnswered }: { request: Request; taskId: string; onAnswered: () => void }) {
  const [form] = Form.useForm()
  const [busy, setBusy] = useState(false)
  const fields = request.schema?.properties || {}
  async function reply(action: string) {
    setBusy(true)
    try {
      const values = action === 'answer' || action === 'accept' && request.kind === 'mcp' && request.mode !== 'url' ? await form.validateFields() : {}
      const answers = values.answers ? Object.fromEntries(Object.entries(values.answers).map(([key, value]) => [key, Array.isArray(value) ? value[0] : value])) : undefined
      await api(`/ai/tasks/${taskId}/requests/${request.id}/reply`, 'POST', { action, answers, content: values.content })
      onAnswered()
    } catch (error) { message.error(errorText(error)) } finally { setBusy(false) }
  }
  return <section className="dm-approval-request" aria-label={request.title}>
    <div className="dm-approval-heading"><ShieldCheck size={19} /><h3>{request.title}</h3></div>
    {request.reason && <p>{request.reason}</p>}
    {request.network?.host && <p>请求连接：<strong>{request.network.protocol}://{request.network.host}</strong></p>}
    {request.cwd && <p className="dm-muted">执行目录：{request.cwd}</p>}
    {request.path && <p>修改范围：{request.path}</p>}
    {request.command && <pre className="dm-approval-details">{request.command}</pre>}
    {request.scopeSummary && request.scopeSummary.length > 0 && <ul>{request.scopeSummary.map((scope, index) => <li key={index}>{scope}</li>)}</ul>}
    {request.permissions && <details><summary>查看请求的权限范围</summary><pre className="dm-approval-details">{JSON.stringify(request.permissions, null, 2)}</pre></details>}
    {request.origin && <p>服务授权网站：<strong>{request.origin}</strong></p>}
    {request.url && <a href={request.url} target="_blank" rel="noopener noreferrer" className="dm-approval-link"><ExternalLink size={14} /> 打开服务授权页面</a>}
    {!request.canAccept && <Alert type="warning" showIcon title={request.unsupported || '当前版本暂不支持此交互，请在 Codex 中处理。'} />}
    <Form layout="vertical" form={form}>
      {request.kind === 'questions' && request.questions?.map(question => <Form.Item key={question.id} name={['answers', question.id]} label={question.question} rules={[{ required: true, message: '请明确选择或填写回答' }]}>
        {question.options?.length ? <Select aria-label={question.question} placeholder="请选择，不会自动代选" mode={question.isOther ? 'tags' : undefined} maxCount={question.isOther ? 1 : undefined} options={question.options.map(option => ({ value: option.label, label: option.label, title: option.description }))} disabled={!request.canAccept} /> : <Input.TextArea rows={2} maxLength={12000} disabled={!request.canAccept} />}
      </Form.Item>)}
      {request.kind === 'mcp' && request.mode !== 'url' && Object.entries(fields).map(([name, field]) => {
        const options = choices(field.type === 'array' ? field.items || {} : field)
        return <Form.Item key={name} name={['content', name]} label={field.title || name} extra={field.description} rules={[{ required: request.schema?.required?.includes(name), message: '请填写必填项' }]}>
          {options.length ? <Select options={options} mode={field.type === 'array' ? 'multiple' : undefined} placeholder="请选择" disabled={!request.canAccept} /> : field.type === 'boolean' ? <Radio.Group options={[{ label: '是', value: true }, { label: '否', value: false }]} disabled={!request.canAccept} /> : field.type === 'number' || field.type === 'integer' ? <InputNumber min={field.minimum} max={field.maximum} precision={field.type === 'integer' ? 0 : undefined} disabled={!request.canAccept} /> : <Input maxLength={field.maxLength || 12000} disabled={!request.canAccept} />}
        </Form.Item>
      })}
    </Form>
    <div className="dm-inline">
      {request.kind === 'questions' ? <Button type="primary" loading={busy} disabled={!request.canAccept} onClick={() => void reply('answer')}>提交我的回答</Button> : <><Button type="primary" loading={busy} disabled={!request.canAccept} onClick={() => void reply('accept')}>{request.mode === 'url' ? '我已完成服务授权' : '允许本次请求'}</Button><Button disabled={busy} onClick={() => void reply('decline')}>拒绝此请求</Button></>}
    </div>
    <p className="dm-muted dm-approval-note">只回复当前请求；未处理不会自动批准或视为拒绝。网站权限不等于作品已发布。</p>
  </section>
}

export default function ApprovalRequests({ taskId, active, onAnswered }: { taskId: string; active: boolean; onAnswered: () => void }) {
  const [requests, setRequests] = useState<Request[]>([])
  const [error, setError] = useState('')
  useEffect(() => {
    let alive = true, pending = false
    setRequests([]); setError('')
    async function load() {
      if (pending) return
      pending = true
      try { const result = await api<Request[]>(`/ai/tasks/${taskId}/requests`); if (alive) { setRequests(result); setError('') } } catch (e) { if (alive) setError(errorText(e)) } finally { pending = false }
    }
    void load()
    const stop = active ? setVisibleInterval(() => void load(), 1500) : undefined
    return () => { alive = false; stop?.() }
  }, [taskId, active])
  return <div className="dm-approval-list">{error && <Alert type="error" showIcon title="无法读取待处理请求" description={error} />}{requests.map(request => <RequestCard key={request.id} request={request} taskId={taskId} onAnswered={() => { setRequests(old => old.filter(x => x.id !== request.id)); onAnswered() }} />)}</div>
}
