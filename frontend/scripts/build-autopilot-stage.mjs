// Explicit staging build: the real API and the Auto Creatives 2.0 screen.
import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import path from 'node:path'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const env = {
  ...process.env,
  VITE_AUTOPILOT_V2_ENABLED: '1',
  VITE_USE_MOCK: '0',
  VITE_STAGE_BANNER: '1',
  VITE_API_BASE: '/api',
}
console.log('Staging build: autopilot=enabled, mock=disabled, API=/api')
for (const args of [
  [path.join(root, 'node_modules/typescript/bin/tsc'), '-b'],
  [path.join(root, 'node_modules/vite/bin/vite.js'), 'build'],
]) {
  const result = spawnSync(process.execPath, args, { cwd: root, env, stdio: 'inherit' })
  if (result.error) throw result.error
  if (result.status !== 0) process.exit(result.status ?? 1)
}
