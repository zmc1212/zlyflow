// Clean only this application's build output; verify the target before deletion.
import { execFileSync } from 'node:child_process'
import { existsSync, rmSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const frontend = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const output = resolve(frontend, 'drama-dist')
if (dirname(output) !== frontend) throw new Error('Build output is outside frontend')
if (existsSync(output)) {
  if (process.platform === 'win32') {
    execFileSync('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command',
      'Remove-Item -LiteralPath $env:ZLY_DRAMA_CLEAN_OUTPUT -Recurse -Force -ErrorAction Stop'],
    { env: { ...process.env, ZLY_DRAMA_CLEAN_OUTPUT: output }, windowsHide: true, stdio: 'inherit' })
  } else rmSync(output, { recursive: true, force: true })
}
if (existsSync(output)) throw new Error(`Build output could not be removed: ${output}`)
