import { existsSync, renameSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const output = fileURLToPath(new URL('./drama-dist', import.meta.url))
const apiPort = Number(process.env.ZLY_DRAMA_API_PORT || 7868)
const uiPort = Number(process.env.ZLY_DRAMA_UI_PORT || 5178)
export default defineConfig({
  plugins: [react(), {
    name: 'drama-entry',
    configureServer(server) {
      server.middlewares.use((req, _res, next) => {
        const path = (req.url || '').split('?')[0]
        if ((req.headers.accept || '').includes('text/html') && !path.startsWith('/api') && !/\.[a-z0-9]+$/i.test(path)) req.url = '/drama.html'
        next()
      })
    },
    closeBundle() {
      if (existsSync(`${output}/drama.html`)) renameSync(`${output}/drama.html`, `${output}/index.html`)
    }
  }],
  build: {
    outDir: 'drama-dist', emptyOutDir: true,
    rollupOptions: {
      input: fileURLToPath(new URL('./drama.html', import.meta.url)),
      output: {
        // antd and its rc-* runtime are the biggest stable dependency block; keeping them
        // in their own chunk lets app-only changes reuse the cached vendor chunk.
        manualChunks(id: string) {
          if (!id.includes('node_modules')) return undefined
          const normalized = id.replaceAll('\\', '/')
          return /node_modules\/(antd|@ant-design|@rc-component|rc-[a-z-]+|dayjs)\//.test(normalized) ? 'antd' : 'vendor'
        },
      },
    },
  },
  server: { host: '127.0.0.1', port: uiPort, strictPort: true, proxy: { '/api': { target: `http://127.0.0.1:${apiPort}`, changeOrigin: false, timeout: 900000 } } }
})
