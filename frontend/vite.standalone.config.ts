import { existsSync, renameSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { defineConfig, type Plugin } from "vite"
import react from "@vitejs/plugin-react"

const entry = fileURLToPath(new URL("./standalone.html", import.meta.url))
const outputDir = fileURLToPath(new URL("./standalone-dist", import.meta.url))

// 开发服务器根路径默认返回工作台 index.html；独立剪辑的 SPA 路由需要所有无扩展名导航都落到 standalone.html。
function standaloneDevEntry(): Plugin {
  return {
    name: "standalone-dev-entry",
    configureServer(server) {
      server.middlewares.use((req, _res, next) => {
        const url = (req.url || "").split("?")[0]
        const acceptsHtml = (req.headers.accept || "").includes("text/html")
        const reserved = url.startsWith("/api") || url.startsWith("/@") || url.startsWith("/src") || url.startsWith("/node_modules")
        const hasExtension = /\.[a-z0-9]+$/i.test(url)
        if ((req.method === "GET" || req.method === "HEAD") && acceptsHtml && !reserved && (!hasExtension || url === "/standalone.html")) {
          req.url = "/standalone.html"
        }
        next()
      })
    }
  }
}

export default defineConfig({
  plugins: [
    react(),
    standaloneDevEntry(),
    {
      name: "standalone-index",
      closeBundle() {
        const built = `${outputDir}/standalone.html`
        if (existsSync(built)) renameSync(built, `${outputDir}/index.html`)
      }
    }
  ],
  build: {
    outDir: "standalone-dist",
    emptyOutDir: true,
    rollupOptions: { input: entry }
  },
  server: {
    host: "127.0.0.1",
    port: 5174,
    strictPort: true,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:7866",
        changeOrigin: true,
        timeout: 900000,
        proxyTimeout: 900000
      }
    }
  }
})
