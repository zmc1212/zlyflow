import { useCallback, useEffect, useState } from "react"
import {
  Alert,
  Button,
  Dropdown,
  Input,
  Modal,
  Skeleton,
  Tooltip,
  message
} from "antd"
import type { MenuProps } from "antd"
import {
  Clapperboard,
  Clock3,
  Copy,
  MoreHorizontal,
  Plus,
  RefreshCw,
  Settings2,
  Trash2,
  Film
} from "lucide-react"
import { useNavigate } from "react-router-dom"
import ThemeToggle from "../components/ThemeToggle"
import {
  copyProject,
  createProject,
  deleteProject,
  listProjects,
  renameProject,
  type StandaloneProject
} from "./api"
import SettingsModal from "./SettingsModal"

const errorText = (error: unknown) =>
  error instanceof Error ? error.message : "操作失败，请重试"

function durationText(seconds: number) {
  const total = Math.max(0, Math.round(seconds || 0)),
    hours = Math.floor(total / 3600),
    minutes = Math.floor((total % 3600) / 60),
    rest = total % 60
  return hours
    ? `${hours}:${String(minutes).padStart(2, "0")}:${String(rest).padStart(2, "0")}`
    : `${minutes}:${String(rest).padStart(2, "0")}`
}

function updatedText(value: string) {
  const date = new Date(value.replace(" ", "T"))
  if (Number.isNaN(date.getTime())) return value
  return new Intl.DateTimeFormat("zh-CN", {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit"
  }).format(date)
}

export default function ProjectListPage() {
  const navigate = useNavigate()
  const [projects, setProjects] = useState<StandaloneProject[]>([])
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState("")
  const [busyId, setBusyId] = useState("")
  const [dialog, setDialog] = useState<"create" | "rename" | null>(null)
  const [renameTarget, setRenameTarget] = useState<StandaloneProject | null>(
    null
  )
  const [name, setName] = useState("")
  const [saving, setSaving] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    setLoadError("")
    try {
      setProjects(await listProjects())
    } catch (error) {
      setLoadError(errorText(error))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  function openCreate() {
    setName("")
    setRenameTarget(null)
    setDialog("create")
  }

  function openRename(project: StandaloneProject) {
    setName(project.name)
    setRenameTarget(project)
    setDialog("rename")
  }

  async function submitDialog() {
    const value = name.trim()
    if (!value) {
      message.warning("请填写工程名称")
      return
    }
    setSaving(true)
    try {
      if (dialog === "rename" && renameTarget) {
        await renameProject(renameTarget.id, value)
        message.success("工程已重命名")
      } else {
        const project = await createProject(value)
        navigate(`/projects/${project.id}`)
        return
      }
      setDialog(null)
      await load()
    } catch (error) {
      message.error(errorText(error))
    } finally {
      setSaving(false)
    }
  }

  async function copy(project: StandaloneProject) {
    setBusyId(project.id)
    try {
      await copyProject(project.id)
      message.success("已创建工程副本")
      await load()
    } catch (error) {
      message.error(errorText(error))
    } finally {
      setBusyId("")
    }
  }

  function remove(project: StandaloneProject) {
    Modal.confirm({
      title: `删除「${project.name}」？`,
      content:
        "工程记录与字幕转写结果会从本机数据库中删除。原始素材和已导出的 MP4 不会被删除。",
      okText: "删除工程",
      okButtonProps: { danger: true },
      cancelText: "取消",
      onOk: async () => {
        try {
          await deleteProject(project.id)
          message.success("工程已删除")
          await load()
        } catch (error) {
          message.error(errorText(error))
          throw error
        }
      }
    })
  }

  function projectMenu(project: StandaloneProject): MenuProps {
    return {
      items: [
        { key: "rename", label: "重命名" },
        { key: "copy", label: "创建副本", icon: <Copy size={13} /> },
        { type: "divider" },
        {
          key: "delete",
          label: "删除工程",
          danger: true,
          icon: <Trash2 size={13} />
        }
      ],
      onClick: ({ key, domEvent }) => {
        domEvent.stopPropagation()
        if (key === "rename") openRename(project)
        if (key === "copy") void copy(project)
        if (key === "delete") remove(project)
      }
    }
  }

  return (
    <div className="sa-shell">
      <header className="sa-topbar">
        <div className="sa-brand">
          <span className="sa-brand-mark">
            <Clapperboard size={18} />
          </span>
          <div>
            <strong>ZLY 智能剪辑</strong>
            <span>本机剪辑工具</span>
          </div>
        </div>
        <div className="sa-topbar-actions">
          <Tooltip title="刷新工程列表">
            <Button
              type="text"
              aria-label="刷新工程列表"
              icon={<RefreshCw size={16} />}
              onClick={() => void load()}
            />
          </Tooltip>
          <Tooltip title="本机设置">
            <Button
              type="text"
              aria-label="本机设置"
              icon={<Settings2 size={16} />}
              onClick={() => setSettingsOpen(true)}
            />
          </Tooltip>
          <ThemeToggle />
        </div>
      </header>
      <main className="sa-main">
        <div className="sa-projects">
          <div className="sa-page-head">
            <div>
              <h1>我的剪辑工程</h1>
              <p>
                所有工程、素材引用和字幕都存在这台电脑上，随时可以继续。
              </p>
            </div>
            <Button
              type="primary"
              size="large"
              icon={<Plus size={16} />}
              onClick={openCreate}
            >
              新建工程
            </Button>
          </div>
          {loadError && (
            <Alert
              type="error"
              showIcon
              title="无法读取本机工程"
              description={loadError}
              action={
                <Button size="small" onClick={() => void load()}>
                  重试
                </Button>
              }
            />
          )}
          {loading ? (
            <div className="sa-project-grid">
              {Array.from({ length: 3 }, (_, index) => (
                <div className="sa-project-card is-loading" key={index}>
                  <Skeleton active paragraph={{ rows: 2 }} />
                </div>
              ))}
            </div>
          ) : projects.length ? (
            <div className="sa-project-grid">
              {projects.map((project) => (
                <article
                  className="sa-project-card"
                  key={project.id}
                  role="button"
                  tabIndex={0}
                  aria-label={`打开工程：${project.name}`}
                  onClick={() => navigate(`/projects/${project.id}`)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" || event.code === "Space") {
                      event.preventDefault()
                      navigate(`/projects/${project.id}`)
                    }
                  }}
                >
                  <div className="sa-project-cover">
                    {project.cover ? (
                      <img src={project.cover} alt="" loading="lazy" />
                    ) : (
                      <div className="sa-project-cover-empty">
                        <Film size={26} strokeWidth={1.3} />
                        <span>{project.clip_count ? "时间线待预览" : "空白工程"}</span>
                      </div>
                    )}
                    <span className="sa-project-duration">
                      {durationText(project.duration)}
                    </span>
                  </div>
                  <div className="sa-project-body">
                    <div className="sa-project-title">
                      <strong title={project.name}>{project.name}</strong>
                      <Dropdown
                        menu={projectMenu(project)}
                        trigger={["click"]}
                        disabled={busyId === project.id}
                      >
                        <Button
                          type="text"
                          size="small"
                          aria-label={`管理工程：${project.name}`}
                          icon={<MoreHorizontal size={16} />}
                          onClick={(event) => event.stopPropagation()}
                        />
                      </Dropdown>
                    </div>
                    <div className="sa-project-meta">
                      <span>
                        <Clock3 size={12} />
                        {updatedText(project.updated_at)}
                      </span>
                      <span>{project.clip_count} 个片段</span>
                      <span>{project.asset_count} 个素材</span>
                    </div>
                    {project.issue && (
                      <span className="sa-project-issue">{project.issue}</span>
                    )}
                  </div>
                </article>
              ))}
            </div>
          ) : (
            <div className="sa-empty">
              <Clapperboard size={40} strokeWidth={1.2} />
              <strong>从第一条时间线开始</strong>
              <p>
                新建工程后，引用本机的视频、图片和音频，就能开始粗剪、加字幕并导出成片。
              </p>
              <Button
                type="primary"
                icon={<Plus size={15} />}
                onClick={openCreate}
              >
                新建工程
              </Button>
            </div>
          )}
        </div>
      </main>
      <Modal
        open={!!dialog}
        title={dialog === "rename" ? "重命名工程" : "新建剪辑工程"}
        okText={dialog === "rename" ? "保存名称" : "创建并开始"}
        cancelText="取消"
        confirmLoading={saving}
        onOk={() => void submitDialog()}
        onCancel={() => setDialog(null)}
        destroyOnHidden
      >
        <Input
          autoFocus
          aria-label="工程名称"
          maxLength={80}
          placeholder="例如：城市夜行 · 第一集"
          value={name}
          onChange={(event) => setName(event.target.value)}
          onPressEnter={() => void submitDialog()}
        />
      </Modal>
      <SettingsModal
        open={settingsOpen}
        onClose={() => setSettingsOpen(false)}
      />
    </div>
  )
}
