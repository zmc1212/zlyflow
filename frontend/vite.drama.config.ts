import { existsSync, renameSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const output = fileURLToPath(new URL('./drama-dist', import.meta.url))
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
  build: { outDir: 'drama-dist', emptyOutDir: true, rollupOptions: { input: fileURLToPath(new URL('./drama.html', import.meta.url)) } },
  server: { host: '127.0.0.1', port: 5178, strictPort: true, proxy: { '/api': { target: 'http://127.0.0.1:7868', changeOrigin: false, timeout: 900000 } } }
})
