import { useCallback, useEffect, useState } from "react"
import { Alert, Button, Spin } from "antd"
import { ArrowLeft } from "lucide-react"
import { useNavigate, useParams, useSearchParams } from "react-router-dom"
import SmartEditPane from "../director2/smart-edit/SmartEditPane"
import SettingsModal from "./SettingsModal"
import {
  readEnvironment,
  readLlmSettings,
  readProject,
  type EnvironmentInfo,
  type LlmSettings,
  type StandaloneProject
} from "./api"
import {
  openPath,
  pickMediaFiles,
  pickMediaFolder,
  revealPath
} from "./desktop"

const errorText = (error: unknown) =>
  error instanceof Error ? error.message : "操作失败，请重试"

export default function EditorPage() {
  const { projectId = "" } = useParams()
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const returnPath = searchParams.get('return') || '/?view=edits'
  const back = () => navigate(returnPath.startsWith('/?') ? returnPath : '/')
  const [project, setProject] = useState<StandaloneProject | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState("")
  const [environment, setEnvironment] = useState<EnvironmentInfo | null>(null)
  const [llm, setLlm] = useState<LlmSettings | null>(null)
  const [settingsOpen, setSettingsOpen] = useState(false)

  const load = useCallback(async () => {
    if (!projectId) {
      setLoadError("缺少工程 ID")
      setLoading(false)
      return
    }
    setLoading(true)
    setLoadError("")
    try {
      setProject(await readProject(projectId))
    } catch (error) {
      setLoadError(errorText(error))
    } finally {
      setLoading(false)
    }
  }, [projectId])

  const loadSettings = useCallback(async () => {
    try {
      const [nextEnvironment, nextLlm] = await Promise.all([
        readEnvironment(),
        readLlmSettings()
      ])
      setEnvironment(nextEnvironment)
      setLlm(nextLlm)
    } catch {
      // Editing works without AI settings; the subtitle panel reports details.
    }
  }, [])

  useEffect(() => {
    void load()
    void loadSettings()
  }, [load, loadSettings])

  if (loading)
    return (
      <div className="sa-editor-loading">
        <Spin description="正在打开剪辑工程…" />
      </div>
    )

  if (loadError || !project)
    return (
      <div className="sa-editor-loading">
        <Alert
          type="error"
          showIcon
          title="无法打开工程"
          description={loadError || "工程不存在"}
          action={
            <div className="sa-inline-actions">
              <Button onClick={() => void load()}>重试</Button>
              <Button type="primary" onClick={() => navigate("/")}>
                返回工程列表
              </Button>
            </div>
          }
        />
        <Button
          type="link"
          icon={<ArrowLeft size={14} />}
          onClick={() => navigate("/")}
        >
          返回工程列表
        </Button>
      </div>
    )

  return (
    <div className="sa-editor">
      <div className="sa-editor-body">
        <SmartEditPane
          csrfToken=""
          projectId={project.id}
          episodeId={null}
          standalone
          projectName={project.name}
          onBack={back}
          onOpenSettings={() => setSettingsOpen(true)}
          exportDir={environment?.export_dir || ""}
          asrAvailable={llm?.asr_available ?? false}
          asrReason={llm?.asr_unavailable_reason || ""}
          pickMedia={(kind) =>
            kind === "folder" ? pickMediaFolder() : pickMediaFiles()
          }
          revealPath={(path) => void revealPath(path)}
          openPath={(path) => void openPath(path)}
        />
      </div>
      <SettingsModal
        open={settingsOpen}
        onClose={() => setSettingsOpen(false)}
        onChanged={() => void loadSettings()}
      />
    </div>
  )
}
