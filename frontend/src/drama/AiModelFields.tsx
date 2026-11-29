import { useEffect, useRef, useState } from 'react'
import { Alert, AutoComplete, Button, Form, Input, Select, Space, type FormInstance, type InputRef } from 'antd'
import { RotateCcw } from 'lucide-react'
import { api, errorText, type AiAgent, type AiModelCatalog } from './api'

export default function AiModelFields({ form, enabled, agents = [{ id: 'codex', name: 'Codex' }], lockedAgent = false, resume = false, onAgentChange }: {
  form: FormInstance; enabled: boolean; agents?: AiAgent[]; lockedAgent?: boolean; resume?: boolean; onAgentChange?: (agentId: string) => void
}) {
  const agentId = Form.useWatch('agentId', form) || 'codex'
  const executable = Form.useWatch('codexExe', { form, preserve: true })
  const connection = Form.useWatch(['agentConfigs', agentId], { form, preserve: true })
  const agentExe = Form.useWatch('agentExe', { form, preserve: true })
  const agentArgs = Form.useWatch('agentArgs', { form, preserve: true })
  const [catalog, setCatalog] = useState<AiModelCatalog | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const [refresh, setRefresh] = useState(0)
  const [search, setSearch] = useState('')
  const [dropdownOpen, setDropdownOpen] = useState(false)
  const inputRef = useRef<InputRef>(null)
  const revealAfterRefresh = useRef(false)
  useEffect(() => {
    setCatalog(null); setError(''); setSearch('')
    if (!enabled) { setLoading(false); setDropdownOpen(false); revealAfterRefresh.current = false; return }
    let active = true
    setLoading(true)
    // Editing the executable path must not launch a process for each keystroke.
    const timer = window.setTimeout(() => {
      api<AiModelCatalog>('/ai/models', 'POST', { agentId, codexExe: executable,
        agentExe: connection?.executable ?? agentExe, agentArgs: connection?.args ?? agentArgs }).then(value => {
        if (active) {
          if (value.agentId !== agentId) throw new Error('模型目录与当前执行器不匹配，请刷新')
          setCatalog(value)
        }
      }).catch(e => { if (active) { setError(errorText(e)); revealAfterRefresh.current = false } }).finally(() => { if (active) setLoading(false) })
    }, 400)
    return () => { active = false; window.clearTimeout(timer) }
  }, [enabled, agentId, executable, connection?.executable, connection?.args, agentExe, agentArgs, refresh])
  useEffect(() => {
    // Reopen after the refreshed options render, once the button's input blur has settled.
    if (!loading && catalog && revealAfterRefresh.current) {
      revealAfterRefresh.current = false
      inputRef.current?.focus(); setDropdownOpen(true)
    }
  }, [loading, catalog])
  const options = (catalog?.models || []).map(model => ({ value: model.id,
    label: `${model.name}${model.name !== model.id ? ` · ${model.id}` : ''}${model.isDefault ? '（推荐默认）' : ''}` }))
    .filter(option => option.label.toLowerCase().includes(search.toLowerCase()))
  return <>
    <Form.Item label="AI 执行器" name="agentId"><Select aria-label="AI 执行器" disabled={lockedAgent}
      options={agents.map(agent => ({ value: agent.id, label: agent.name }))}
      onChange={id => onAgentChange ? onAgentChange(id) : form.setFieldValue('model', form.getFieldValue(['agentConfigs', id, 'model']) || '')} /></Form.Item>
    <Form.Item label={resume ? '续跑模型' : '模型'} extra={<>
      {resume ? '留空保留本任务模型；切换模型仍继续同一会话。' : '留空沿用执行器配置，也可输入自定义模型 ID。仅作用于本管理器任务。'}
      <span role="status" aria-live="polite">{loading ? ' 正在读取模型目录…' : catalog && catalog.models.length > 0 ? ` 已读取 ${catalog.models.length} 个模型，点击输入框查看。` : ''}</span>
    </>}>
      <Space.Compact block>
        <Form.Item name="model" noStyle rules={[{ max: 255, message: '模型 ID 不能超过 255 字符' }]}>
          <AutoComplete style={{ flex: 1, minWidth: 0 }} options={options} allowClear
            open={dropdownOpen && !loading} onOpenChange={setDropdownOpen}
            onFocus={() => setSearch('')} onSearch={setSearch}
            onSelect={() => { setSearch(''); setDropdownOpen(false) }} onClear={() => setSearch('')}
            filterOption={false}
            notFoundContent={loading ? '正在读取模型目录…' : '可输入自定义模型 ID'}>
            <Input ref={inputRef} aria-label={resume ? '续跑模型' : '模型'} maxLength={255} placeholder={resume ? '保留本任务模型' : '选择或输入模型，留空沿用配置'} />
          </AutoComplete>
        </Form.Item>
        <Button aria-label="刷新模型目录" title="刷新模型目录" icon={<RotateCcw size={14} />} loading={loading} disabled={!enabled} onClick={() => {
          revealAfterRefresh.current = true
          setSearch(''); setDropdownOpen(false); setRefresh(value => value + 1)
        }} />
      </Space.Compact>
    </Form.Item>
    {error && <Alert type="warning" showIcon title="暂时无法读取模型目录" description={`${error}。可刷新重试，或填写已知的模型 ID。`} />}
    {!error && catalog && !catalog.models.length && <Alert type="info" showIcon title={catalog.notice || '执行器未返回可选模型，可沿用配置或填写模型 ID'} />}
  </>
}
