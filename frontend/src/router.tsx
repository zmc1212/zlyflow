import { lazy, Suspense, useState } from "react"
import { Navigate, Route, Routes, useLocation, useNavigate } from "react-router-dom"
import AdminSettings from "./admin/AdminSettings"
import type { AuthStatus } from "./api"
import { CenteredStatus, CredentialScreen, PasswordChangeScreen } from "./auth/AuthScreens"
import LoginModal from "./auth/LoginModal"
import { initialGeneratePath } from "./generation/initial-route"
import {
  DIRECTOR2_REDIRECT_ROUTE_PATHS,
  director2RedirectTarget,
  PATHS,
  ROUTE_PATTERNS,
  STUDIO_ROUTE_PATHS,
  isGuestStudioPath,
  loginRedirectFrom,
} from "./paths"

const App = lazy(() => import("./App"))
const CanvasEditorWindow = lazy(() => import("./canvas/CanvasEditorWindow"))
const DirectorCanvasWindow = lazy(() => import("./director2/DirectorCanvasWindow"))
const McpPage = lazy(() => import("./mcp/McpPage"))
const McpAuthorizePage = lazy(() => import("./mcp/McpAuthorizePage"))

export { PATHS, ROUTE_PATTERNS, STUDIO_ROUTE_PATHS } from "./paths"
export {
  ADMIN_TABS,
  SUPER_ADMIN_ONLY_TABS,
  adminTabPath,
  canAccessAdminTab,
  directorBatchPath,
  directorProjectPath,
  generateJobPath,
  isAdminPath,
  isAdminTab,
  isAuthScreenPath,
  loginRedirectFrom,
  locationFromState,
  parseGeneratePath,
  resolveAuthRedirect,
  studioWorkspaceFromPath,
} from "./paths"
export type { AdminTab, GenerateMediaType, LoginRedirectState, StudioWorkspace } from "./paths"

function Director2Redirect() {
  const location = useLocation()
  return <Navigate to={director2RedirectTarget(location)} replace />
}

export function AppRoutes({
  auth,
  onAuthenticated,
  onLogout,
  logoutPending,
}: {
  auth: AuthStatus
  onAuthenticated: (nextAuth: AuthStatus) => void
  onLogout: () => void
  logoutPending: boolean
}) {
  const navigate = useNavigate()
  const location = useLocation()
  const [loginTarget, setLoginTarget] = useState<string | null>(null)
  const studioSession = auth.authenticated && auth.user && auth.csrf_token && !auth.setup_required && !auth.user.must_change_password
    ? { user: auth.user, csrfToken: auth.csrf_token }
    : null
  // 登录后没有显式返回地址时，按该账号最近使用的图片/视频落点；无记录仍是视频。
  const defaultGeneratePath = initialGeneratePath(studioSession?.user.id)

  const requestLogin = (target?: string) => setLoginTarget(target || `${location.pathname}${location.search}${location.hash}`)
  const closeLogin = () => {
    setLoginTarget(null)
    if (location.pathname === PATHS.login) {
      const destination = loginRedirectFrom(location.state)
      navigate(isGuestStudioPath(destination.split(/[?#]/)[0]) ? destination : PATHS.generateVideo, { replace: true })
    }
  }
  const finishLogin = (nextAuth: AuthStatus) => {
    const fallback = initialGeneratePath(nextAuth.user?.id)
    const destination = loginTarget ?? loginRedirectFrom(location.state, fallback)
    setLoginTarget(null)
    onAuthenticated(nextAuth)
    if (location.pathname === PATHS.login || loginTarget) navigate(destination, { replace: location.pathname === PATHS.login })
  }

  return <>
    <LoginModal open={!studioSession && (location.pathname === PATHS.login || loginTarget !== null)} onClose={closeLogin} onAuthenticated={finishLogin} />
    {(
    <Routes>
      <Route path={PATHS.setup} element={<CredentialScreen setup onAuthenticated={onAuthenticated} />} />
      <Route
        path={PATHS.password}
        element={
          auth.user && auth.csrf_token ? (
            <PasswordChangeScreen
              auth={auth}
              onChanged={onAuthenticated}
              onLogout={onLogout}
              logoutPending={logoutPending}
            />
          ) : (
            <Navigate to={PATHS.login} replace />
          )
        }
      />
      <Route path={PATHS.admin} element={<Navigate to={PATHS.adminAccounts} replace />} />
      <Route
        path={ROUTE_PATTERNS.adminTab}
        element={
          auth.user && auth.csrf_token ? (
            <AdminSettings user={auth.user} csrfToken={auth.csrf_token} />
          ) : (
            <Navigate to={PATHS.login} replace />
          )
        }
      />
      <Route path={PATHS.home} element={<Navigate to={defaultGeneratePath} replace />} />
      <Route path={PATHS.mcp} element={studioSession ? <Suspense fallback={<CenteredStatus label="正在加载 MCP 连接" />}><McpPage user={studioSession.user} csrfToken={studioSession.csrfToken} onLogout={onLogout} logoutPending={logoutPending} /></Suspense> : <Navigate to={PATHS.login} replace />} />
      <Route path={PATHS.mcpAuthorize} element={studioSession ? <Suspense fallback={<CenteredStatus label="正在读取授权请求" />}><McpAuthorizePage user={studioSession.user} csrfToken={studioSession.csrfToken} /></Suspense> : <Navigate to={PATHS.login} replace />} />
      {DIRECTOR2_REDIRECT_ROUTE_PATHS.map((path) => (
        <Route key={path} path={path} element={<Director2Redirect />} />
      ))}
      <Route path={ROUTE_PATTERNS.directorLegacyRecipe} element={<Navigate to={PATHS.director} replace />} />
      {/* 无限画布编辑页在独立浏览器窗口中渲染：不套全局顶栏与侧栏，画布占满整个视口。 */}
      <Route
        path={ROUTE_PATTERNS.canvasProject}
        element={studioSession
          ? <Suspense fallback={<CenteredStatus label="正在加载无限画布" />}>
              <CanvasEditorWindow csrfToken={studioSession.csrfToken} user={studioSession.user} onLogout={onLogout} logoutPending={logoutPending} />
            </Suspense>
          : <Navigate to={PATHS.login} replace />}
      />
      {/* 导演台资产画布同样单独成窗：不渲染项目阶段导航与全局壳层，画布占满视口。 */}
      <Route
        path={ROUTE_PATTERNS.directorAssetCanvas}
        element={studioSession
          ? <Suspense fallback={<CenteredStatus label="正在加载资产画布" />}><DirectorCanvasWindow csrfToken={studioSession.csrfToken} /></Suspense>
          : <Navigate to={PATHS.login} replace />}
      />
      <Route
        element={
            <Suspense fallback={<CenteredStatus label="正在加载创作工作台" />}>
              <App
                user={studioSession?.user ?? null}
                csrfToken={studioSession?.csrfToken ?? ""}
                onRequestLogin={requestLogin}
                onOpenAdmin={!studioSession || studioSession.user.role === "employee" ? undefined : () => navigate(PATHS.adminAccounts)}
                onLogout={onLogout}
                logoutPending={logoutPending}
              />
            </Suspense>
        }
      >
        {[PATHS.login, ...STUDIO_ROUTE_PATHS.filter((path) => path !== ROUTE_PATTERNS.canvasProject)].map((path) => (
          <Route key={path} path={path} element={<></>} />
        ))}
      </Route>
      <Route path="*" element={<Navigate to={defaultGeneratePath} replace />} />
    </Routes>
  )}</>
}
