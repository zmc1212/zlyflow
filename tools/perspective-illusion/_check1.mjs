import { chromium } from "playwright-core"

const url = "http://127.0.0.1:5173/workspace/as-3f7c332f3e234ac0ad960dd2f55083b5"

const RUN = async () => {
  const browser = await chromium.launch({
    executablePath: "C:/Users/Administrator/AppData/Local/ms-playwright/chromium-1243/chrome-win64/chrome.exe",
    headless: true,
  })
  const context = await browser.newContext({ viewport: { width: 1440, height: 960 }, locale: "zh-CN" })
  const page = await context.newPage()
  await context.request.post("http://127.0.0.1:5173/api/auth/login", {
    data: { username: "zlyadmin", password: "qlxing.1" },
  })
  await page.goto(url, { waitUntil: "networkidle" })
  await page.waitForSelector(".workspace-shell", { timeout: 20000 })
  await page.waitForTimeout(2500)
  console.log("url", page.url(), "title", await page.title())
  const info = await page.evaluate(() => {
    const q = (s) => document.querySelector(s)
    const rect = (s) => { const el = q(s); if (!el) return null; const r = el.getBoundingClientRect(); return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) } }
    const overflow = [...document.querySelectorAll(".workspace-shell *")]
      .filter((el) => el.scrollWidth > el.clientWidth + 2 && !["auto", "scroll"].includes(getComputedStyle(el).overflowX))
      .slice(0, 20)
      .map((el) => ({ tag: el.tagName, cls: String(el.className).slice(0, 50), text: el.textContent.trim().slice(0, 24), scrollW: el.scrollWidth, clientW: el.clientWidth }))
    return {
      viewport: [innerWidth, innerHeight],
      title: q(".workspace-title strong")?.textContent,
      titleRect: rect(".workspace-title strong"),
      topbar: rect(".workspace-topbar"),
      feed: rect(".workspace-feed"),
      composer: rect(".workspace-composer"),
      messages: [...document.querySelectorAll(".workspace-message")].map((m) => ({
        user: m.classList.contains("is-user"),
        rect: (() => { const r = m.getBoundingClientRect(); return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) } })(),
        text: m.textContent.trim().slice(0, 30),
      })),
      overflow,
      scroll: { top: q(".workspace-feed")?.scrollTop, height: q(".workspace-feed")?.scrollHeight, client: q(".workspace-feed")?.clientHeight },
    }
  })
  console.log(JSON.stringify(info, null, 2))
  await page.screenshot({ path: "D:/zlyun/Toonflow/本地视频工作台/tmp/check-1.png" })
  await browser.close()
}
RUN().catch((error) => { console.error(error); process.exit(1) })