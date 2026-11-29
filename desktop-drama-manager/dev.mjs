/** Source development: Vite + Windows-safe Python reload + the real Tauri shell. */
import { spawn, spawnSync } from 'node:child_process'
import { createWriteStream, existsSync, mkdirSync, readFileSync, statSync } from 'node:fs'
import { createServer } from 'node:net'
import { delimiter as pathDelimiter, dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { setTimeout as delay } from 'node:timers/promises'

const desktop = dirname(fileURLToPath(import.meta.url))
const root = dirname(desktop)
const children = []
const logs = join(desktop, 'tmp', 'dev-logs', String(process.pid))
let stopping = false

function options(argv) {
  const result = {}
  for (let i = 0; i < argv.length; i++) {
    const key = argv[i]
    if (key === '--help') {
      console.log('用法：启动漫剧管理开发版.bat / 启动漫剧管理开发版.command [--python python3] [--data-dir 目录] [--api-port 7868] [--ui-port 5178] [--no-watch]')
      process.exit(0)
    }
    if (key === '--no-watch') { result.noWatch = true; continue }
    if (!['--python', '--data-dir', '--api-port', '--ui-port'].includes(key) || !argv[i + 1] || argv[i + 1].startsWith('--')) {
      throw new Error(`无法识别的参数或缺少参数值：${key}（使用 --help 查看用法）`)
    }
    result[key.slice(2)] = argv[++i]
  }
  for (const key of ['api-port', 'ui-port']) {
    if (result[key] && (!/^\d+$/.test(result[key]) || Number(result[key]) < 1024 || Number(result[key]) > 65535)) {
      throw new Error(`${key} 必须是 1024–65535 的端口号。`)
    }
  }
  return result
}

function pathPythons() {
  const names = process.platform === 'win32' ? ['python.exe', 'python3.exe'] : ['python3', 'python']
  const found = []
  for (const dir of (process.env.PATH || '').split(pathDelimiter).map((entry) => entry.trim().replace(/^"|"$/g, '')).filter(Boolean)) {
    for (const name of names) {
      const file = join(dir, name)
      try {
        found.push({ file, stub: process.platform === 'win32' && statSync(file).size === 0 })
      } catch { /* Not installed in this PATH entry. */ }
    }
  }
  // Zero-byte WindowsApps aliases open the Store when Python is absent; only probe them after real interpreters.
  return [...found.filter((item) => !item.stub), ...found.filter((item) => item.stub)].map((item) => item.file)
}

function venvPythons() {
  const windows = process.platform === 'win32'
  const bin = windows ? 'Scripts' : 'bin'
  const exe = windows ? 'python.exe' : 'python'
  return [join(desktop, '.venv-build', bin, exe), join(root, '.venv', bin, exe)]
}

function pythonFailure(check) {
  if (check.error) return check.error.code === 'ENOENT' ? '文件不存在' : check.error.message
  const missing = /ModuleNotFoundError: No module named '([^']+)'/.exec(check.stderr || '')
  if (missing) return `缺少 Python 包 ${missing[1]}`
  if (/AssertionError/.test(check.stderr || '')) return '版本低于 3.10'
  const last = (check.stderr || '').trim().split(/\r?\n/).pop()
  return last ? last.slice(0, 200) : `退出码 ${check.status}`
}

function pythonCommand(requested) {
  const candidates = requested ? [requested] : [
    process.env.ZLY_DRAMA_PYTHON,
    ...venvPythons(),
    ...pathPythons(),
    ...(process.platform === 'win32' ? ['py'] : []),
  ].filter(Boolean)
  const seen = new Set()
  const attempts = []
  for (const candidate of candidates) {
    const key = candidate === 'py' ? 'py' : resolve(candidate).toLowerCase()
    if (seen.has(key)) continue
    seen.add(key)
    const check = spawnSync(candidate, ['-X', 'utf8', '-c',
      'import sys,fastapi,uvicorn,cryptography,pydantic,multipart,requests,watchfiles; from PIL import Image; assert sys.version_info >= (3, 10); print(sys.executable)'],
    { encoding: 'utf8', windowsHide: true, timeout: 30000 })
    if (check.status === 0) return check.stdout.trim().split(/\r?\n/).filter(Boolean).pop()
    attempts.push(`- ${candidate}：${pythonFailure(check)}`)
  }
  const detail = attempts.length ? `\n已尝试：\n${attempts.join('\n')}` : ''
  const hint = process.platform === 'win32' ? ''
    : '\nmacOS 可执行 brew install python@3.12，或在项目根目录建立 .venv 后安装 backend/requirements.txt。'
  throw new Error(`找不到具有后端依赖的 Python 3.10+。请用 --python 或 ZLY_DRAMA_PYTHON 指定已安装 backend/requirements.txt 的 Python。${hint}${detail}`)
}

function defaultDataDir() {
  const home = process.env.HOME || process.env.USERPROFILE || desktop
  if (process.platform === 'win32') return join(process.env.LOCALAPPDATA || join(desktop, 'tmp'), 'com.zly.dramamanager')
  if (process.platform === 'darwin') return join(home, 'Library', 'Application Support', 'com.zly.dramamanager')
  return join(process.env.XDG_DATA_HOME || join(home, '.local', 'share'), 'com.zly.dramamanager')
}

async function availablePort(preferred, strict, excluded) {  for (let port = preferred; port < Math.min(preferred + 30, 65536); port++) {
    if (port === excluded) {
      if (strict) break
      continue
    }
    const free = await new Promise((done) => {
      const server = createServer()
      server.once('error', () => done(false))
      server.listen(port, '127.0.0.1', () => server.close(() => done(true)))
    })
    if (free) return port
    if (strict) break
  }
  throw new Error(`端口 ${preferred} 已被占用，请用 --api-port / --ui-port 指定空闲端口。`)
}

function start(label, command, args, cwd, env, visible = false) {
  const logFile = join(logs, `${label}.log`)
  const output = visible ? null : createWriteStream(logFile, { flags: 'w' })
  const child = spawn(command, args, { cwd, env, windowsHide: true,
    stdio: visible ? ['ignore', 'inherit', 'inherit'] : ['ignore', 'pipe', 'pipe'] })
  const record = { child, label, logFile, error: null }
  children.push(record)
  child.once('error', (error) => { record.error = error })
  if (output) {
    child.stdout.pipe(output, { end: false })
    child.stderr.pipe(output, { end: false })
    child.once('close', () => output.end())
  }
  return record
}

async function ready(url, record, accept) {
  const deadline = Date.now() + 90000
  while (Date.now() < deadline && !stopping) {
    if (record.error || record.child.exitCode !== null) break
    try {
      const response = await fetch(url, { signal: AbortSignal.timeout(1500) })
      if (response.ok && accept(await response.text())) return
    } catch { /* Waiting for the server to bind. */ }
    await delay(400)
  }
  let detail = record.error?.message || ''
  try { detail += '\n' + readFileSync(record.logFile, 'utf8').split(/\r?\n/).slice(-16).join('\n') } catch { /* No log yet. */ }
  throw new Error(`${record.label} 启动失败，日志：${record.logFile}\n${detail}`)
}

async function syncEditingCli(env, dataDir) {
  mkdirSync(logs, { recursive: true })
  const buildEnv = { ...env, TAURI_CONFIG: JSON.stringify({ bundle: { active: false, resources: [], externalBin: [] } }) }
  const build = start('editing-cli', 'cargo', ['build', '--release', '--manifest-path',
    join(desktop, 'src-tauri', 'Cargo.toml'), '--bin', 'zly-edit'], desktop, buildEnv)
  const exitCode = await new Promise((done) => {
    build.child.once('error', () => done(1))
    build.child.once('exit', (code) => done(code ?? 1))
  })
  if (exitCode !== 0) {
    console.error(`剪辑 CLI 自动构建失败，其他功能仍可使用；日志：${build.logFile}`)
    return
  }
  const executable = join(env.CARGO_TARGET_DIR, 'release', process.platform === 'win32' ? 'zly-edit.exe' : 'zly-edit')
  const check = spawnSync(executable, ['--data-dir', dataDir, '--json', 'health'], {
    cwd: desktop, env, encoding: 'utf8', windowsHide: true, timeout: 15000,
  })
  if (check.status !== 0) {
    console.error(`剪辑 CLI 未能连接开发版后端：${check.stderr?.trim() || check.error?.message || '未知错误'}`)
    return
  }
  console.log('剪辑 CLI 已连接当前开发版后端和数据目录。')
}

function cleanup() {
  if (stopping) return
  stopping = true
  for (const { child } of children.toReversed()) {
    if (!child.pid || child.exitCode !== null) continue
    // Only terminate this launcher's own process trees; never kill by port or name.
    if (process.platform === 'win32') {
      spawnSync('taskkill', ['/F', '/T', '/PID', String(child.pid)], { windowsHide: true, stdio: 'ignore', timeout: 10000 })
    } else child.kill('SIGTERM')
  }
}

process.once('exit', cleanup)
for (const signal of ['SIGINT', 'SIGTERM', 'SIGHUP']) {
  process.once(signal, () => { cleanup(); process.exit(0) })
}

async function main() {
  const args = options(process.argv.slice(2))
  if (Number(process.versions.node.split('.')[0]) < 20) throw new Error('本地开发需要 Node.js 20 或更新版本。')
  const vite = join(root, 'frontend', 'node_modules', 'vite', 'bin', 'vite.js')
  const tauri = join(desktop, 'node_modules', '@tauri-apps', 'cli', 'tauri.js')
  if (!existsSync(vite)) throw new Error('缺少前端依赖，请先执行 pnpm --dir frontend install。')
  if (!existsSync(tauri)) throw new Error('缺少桌面依赖，请先执行 npm --prefix desktop-drama-manager ci。')
  const cargo = spawnSync('cargo', ['--version'], { windowsHide: true, encoding: 'utf8' })
  if (cargo.status !== 0) {
    throw new Error(process.platform === 'win32'
      ? '缺少 Rust MSVC 工具链，请先安装 Rust 和 Visual Studio C++ Build Tools。'
      : '缺少 Rust 工具链，请安装 Rust（https://rustup.rs）并执行 xcode-select --install。')
  }
  const python = pythonCommand(args.python || process.env.ZLY_DRAMA_PYTHON)
  const apiPort = await availablePort(Number(args['api-port'] || 7868), Boolean(args['api-port']))
  const uiPort = await availablePort(Number(args['ui-port'] || 5178), Boolean(args['ui-port']), apiPort)
  const uiUrl = `http://127.0.0.1:${uiPort}`
  const dataDir = resolve(args['data-dir'] || process.env.ZLY_DRAMA_DATA_DIR || defaultDataDir())
  const env = { ...process.env, PYTHONUTF8: '1', PYTHONUNBUFFERED: '1',
    ZLY_DRAMA_DATA_DIR: dataDir, ZLY_DRAMA_API_PORT: String(apiPort), ZLY_DRAMA_UI_PORT: String(uiPort),
    CARGO_TARGET_DIR: process.env.CARGO_TARGET_DIR || join(desktop, 'tmp', 'target-build') }
  mkdirSync(logs, { recursive: true })
  console.log(`ZLY 漫剧管理 · 本地开发版\n前端：${uiUrl}\n后端：http://127.0.0.1:${apiPort}\n数据：${dataDir}\nPython：${python}\n日志：${logs}`)
  console.log('前端保存即热更新；Python 自动重启；Rust 自动增量编译。首次编译桌面壳可能需要几分钟。')
  const backendArgs = ['-X', 'utf8', '-B', join(root, 'backend', 'dev_reloader.py'),
    '--host', '127.0.0.1', '--port', String(apiPort), '--entrypoint', join(root, 'backend', 'drama_main.py'),
    '--watch-dir', join(root, 'backend'), '--data-dir', dataDir, '--idle-timeout', '0']
  const ffmpeg = join(desktop, 'src-tauri', 'resources', 'ffmpeg')
  const ffmpegExe = process.platform === 'win32' ? 'ffmpeg.exe' : 'ffmpeg'
  const ffprobeExe = process.platform === 'win32' ? 'ffprobe.exe' : 'ffprobe'
  if (existsSync(join(ffmpeg, ffmpegExe)) && existsSync(join(ffmpeg, ffprobeExe))) backendArgs.push('--ffmpeg-dir', ffmpeg)
  const backend = start('backend', python, backendArgs, root, env)
  const frontend = start('vite', process.execPath, [vite, '--config', 'vite.drama.config.ts'], join(root, 'frontend'), env)
  await Promise.all([
    ready(`http://127.0.0.1:${apiPort}/api/health`, backend, (body) => {
      const health = JSON.parse(body)
      return health.status === 'ok' && health.product === 'ZLY 漫剧管理'
    }),
    ready(`${uiUrl}/drama.html`, frontend, (body) => body.includes('/@vite/client')),
  ])
  await syncEditingCli(env, dataDir)
  console.log('源码服务已就绪，正在打开桌面窗口。关闭桌面窗口或按 Ctrl+C 会停止本次启动的服务。')
  const config = JSON.parse(readFileSync(join(desktop, 'src-tauri', 'tauri.dev.conf.json'), 'utf8'))
  config.build.devUrl = uiUrl
  const tauriArgs = [tauri, 'dev', '--config', JSON.stringify(config)]
  if (args.noWatch) tauriArgs.push('--no-watch')
  const native = start('tauri', process.execPath, tauriArgs, desktop, env, true)
  const exitCode = await new Promise((done, reject) => {
    native.child.once('error', reject)
    native.child.once('exit', (code) => done(code ?? 1))
  })
  if (exitCode !== 0) throw new Error(`桌面壳退出（${exitCode}），请查看上方编译输出。`)
}

export { pythonCommand, syncEditingCli }

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try { await main() } catch (error) {
    console.error(`\n启动失败：${error.message}`)
    process.exitCode = 1
  } finally { cleanup() }
}
