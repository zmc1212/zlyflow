import { useEffect, useState } from "react"
import {
  Alert,
  Button,
  Divider,
  Input,
  Modal,
  Space,
  Spin,
  Switch,
  Tag,
  message
} from "antd"
import { FolderOpen, FolderSearch, RefreshCw } from "lucide-react"
import { isDesktopRuntime, openPath, pickDirectory } from "./desktop"
import {
  readEnvironment,
  readLlmSettings,
  saveEnvironment,
  saveLlmSettings,
  testLlmSettings,
  type EnvironmentInfo,
  type LlmSettings
} from "./api"

type Props = {
  open: boolean
  onClose: () => void
  onChanged?: () => void
}

const errorText = (error: unknown) =>
  error instanceof Error ? error.message : "操作失败，请重试"

export default function SettingsModal({ open, onClose, onChanged }: Props) {
  const [loading, setLoading] = useState(false)
  const [loadError, setLoadError] = useState("")
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState(false)
  const [testText, setTestText] = useState("")
  const [environment, setEnvironment] = useState<EnvironmentInfo | null>(null)
  const [llm, setLlm] = useState<LlmSettings | null>(null)
  const [exportDir, setExportDir] = useState("")
  const [asrModel, setAsrModel] = useState("")
  const [enabled, setEnabled] = useState(true)
  const [baseUrl, setBaseUrl] = useState("")
  const [model, setModel] = useState("")
  const [apiKey, setApiKey] = useState("")

  const load = async () => {
    setLoading(true)
    setLoadError("")
    try {
      const [nextEnvironment, nextLlm] = await Promise.all([
        readEnvironment(),
        readLlmSettings()
      ])
      setEnvironment(nextEnvironment)
      setLlm(nextLlm)
      setExportDir(nextEnvironment.export_dir)
      setAsrModel(nextEnvironment.asr_model)
      setEnabled(nextLlm.enabled)
      setBaseUrl(nextLlm.base_url)
      setModel(nextLlm.model)
      setApiKey("")
    } catch (error) {
      setLoadError(errorText(error))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    if (open) void load()
    // Settings are refreshed every time the dialog opens.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])

  async function chooseExportDir() {
    const path = await pickDirectory("选择成片导出目录")
    if (path) setExportDir(path)
  }

  async function save() {
    if (!exportDir.trim()) {
      message.warning("请填写成片导出目录")
      return
    }
    setSaving(true)
    try {
      await saveEnvironment(exportDir.trim(), asrModel.trim())
      await saveLlmSettings({
        enabled,
        base_url: baseUrl.trim(),
        model: model.trim(),
        api_key: apiKey.trim() || null,
        asr_model: asrModel.trim()
      })
      message.success("设置已保存")
      onChanged?.()
      await load()
      setApiKey("")
    } catch (error) {
      message.error(errorText(error))
    } finally {
      setSaving(false)
    }
  }

  async function testConnection() {
    setTesting(true)
    setTestText("")
    try {
      const result = await testLlmSettings(baseUrl.trim(), apiKey.trim())
      setTestText(
        `连接成功，发现 ${result.count} 个模型${result.models.length ? `：${result.models.slice(0, 6).join("、")}` : ""}`
      )
    } catch (error) {
      setTestText(`连接失败：${errorText(error)}`)
    } finally {
      setTesting(false)
    }
  }

  return (
    <Modal
      open={open}
      title="本机设置"
      width={640}
      okText="保存设置"
      cancelText="关闭"
      confirmLoading={saving}
      onOk={() => void save()}
      onCancel={onClose}
      destroyOnHidden
    >
      {loading ? (
        <div className="sa-settings-loading">
          <Spin description="正在读取本机设置…" />
        </div>
      ) : loadError ? (
        <Alert
          type="error"
          showIcon
          title="设置加载失败"
          description={loadError}
          action={
            <Button size="small" onClick={() => void load()}>
              重试
            </Button>
          }
        />
      ) : (
        <div className="sa-settings">
          <section className="sa-settings-section">
            <h3>成片导出</h3>
            <p>导出的 MP4 会写到这里，文件始终留在本机。</p>
            <div className="sa-settings-row">
              <Input
                aria-label="成片导出目录"
                value={exportDir}
                placeholder="D:\\成片"
                onChange={(event) => setExportDir(event.target.value)}
              />
              {isDesktopRuntime() && (
                <Button
                  icon={<FolderSearch size={14} />}
                  onClick={() => void chooseExportDir()}
                >
                  选择
                </Button>
              )}
              <Button
                icon={<FolderOpen size={14} />}
                disabled={!isDesktopRuntime() || !exportDir}
                onClick={() => void openPath(exportDir)}
              >
                打开
              </Button>
            </div>
            <Space size={6} wrap>
              <Tag color={environment?.ffmpeg ? "green" : "red"}>
                {environment?.ffmpeg ? "FFmpeg 就绪" : "缺少 FFmpeg"}
              </Tag>
              <Tag color={environment?.ffprobe ? "green" : "red"}>
                {environment?.ffprobe ? "FFprobe 就绪" : "缺少 FFprobe"}
              </Tag>
              <span className="sa-muted">
                数据目录：{environment?.data_dir || "—"}
              </span>
            </Space>
          </section>
          <Divider />
          <section className="sa-settings-section">
            <div className="sa-settings-heading">
              <h3>AI 语音转写</h3>
              <Switch
                aria-label="启用语音转写服务"
                checked={enabled}
                onChange={setEnabled}
              />
            </div>
            <p>
              使用任意 OpenAI 兼容的
              <code>/audio/transcriptions</code>
              接口为时间线生成字幕。只会上传提取出的音频，不上传视频画面。
            </p>
            {llm && !llm.asr_available && (
              <Alert
                type="warning"
                showIcon
                title="语音转写暂不可用"
                description={
                  llm.asr_unavailable_reason ||
                  "请填写服务地址、API Key 与转写模型。"
                }
              />
            )}
            <div className="sa-settings-field">
              <label htmlFor="sa-base-url">服务地址</label>
              <Input
                id="sa-base-url"
                value={baseUrl}
                placeholder="https://api.example.com/v1"
                onChange={(event) => setBaseUrl(event.target.value)}
              />
            </div>
            <div className="sa-settings-field">
              <label htmlFor="sa-api-key">API Key</label>
              <Input.Password
                id="sa-api-key"
                value={apiKey}
                placeholder={
                  llm?.has_api_key
                    ? `已保存 ${llm.api_key_masked || ""}，留空不修改`
                    : "填写服务凭据"
                }
                onChange={(event) => setApiKey(event.target.value)}
              />
            </div>
            <div className="sa-settings-grid">
              <div className="sa-settings-field">
                <label htmlFor="sa-chat-model">对话模型（服务校验用）</label>
                <Input
                  id="sa-chat-model"
                  value={model}
                  onChange={(event) => setModel(event.target.value)}
                />
              </div>
              <div className="sa-settings-field">
                <label htmlFor="sa-asr-model">转写模型</label>
                <Input
                  id="sa-asr-model"
                  value={asrModel}
                  placeholder={llm?.asr_model_default || "语音转写模型"}
                  onChange={(event) => setAsrModel(event.target.value)}
                />
              </div>
            </div>
            <div className="sa-settings-actions">
              <Button
                icon={<RefreshCw size={14} />}
                loading={testing}
                onClick={() => void testConnection()}
              >
                测试连接
              </Button>
              {testText && <span className="sa-test-result">{testText}</span>}
            </div>
            <p className="sa-muted">
              清空转写模型会恢复默认值。转写按服务商计费，生成长音频前请确认额度。
            </p>
          </section>
        </div>
      )}
    </Modal>
  )
}
