import ChatTrajectory from "../chat/trajectory"
import { loadWorkspaceTrajectory } from "./api"

/**
 * 创作空间的运行轨迹入口：数据来自 `/api/workspace-assistant/sessions/{id}/trajectory`，
 * 渲染统一交给公共层 `chat/trajectory`（导演台、画布用的是同一个抽屉）。
 */
export default function WorkspaceTrajectory({ open, sessionId, onClose }: {
  open: boolean
  sessionId: string | null
  onClose: () => void
}) {
  return <ChatTrajectory
    open={open}
    onClose={onClose}
    title="运行轨迹"
    load={() => {
      if (!sessionId) return Promise.reject(new Error("还没有会话"))
      return loadWorkspaceTrajectory(sessionId)
    }}
  />
}