import { Component, type ErrorInfo, type ReactNode } from "react"

type Props = { children: ReactNode }
type State = { failed: boolean; detail: string }

/** 创作空间意外出现渲染异常时给出可恢复提示，避免整页白屏后无法继续操作。 */
export default class WorkspaceErrorBoundary extends Component<Props, State> {
  state: State = { failed: false, detail: "" }

  static getDerivedStateFromError(error: unknown): State {
    const detail = error instanceof Error ? error.message : String(error ?? "")
    return { failed: true, detail: detail.slice(0, 200) }
  }

  componentDidCatch(error: unknown, info: ErrorInfo) {
    console.error("创作空间渲染异常", error, info)
  }

  render() {
    if (!this.state.failed) return this.props.children
    return <div className="workspace-crash" role="alert">
      <strong>创作空间遇到了一个意外问题</strong>
      <p>{this.state.detail || "页面没能完成渲染，刷新后通常可以恢复；已发送的消息不会丢失。"}</p>
      <div className="workspace-crash-actions">
        <button type="button" onClick={() => { this.setState({ failed: false, detail: "" }) }}>重试渲染</button>
        <button type="button" onClick={() => window.location.reload()}>刷新页面</button>
      </div>
    </div>
  }
}