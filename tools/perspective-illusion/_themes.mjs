import { chromium } from "playwright-core"

const url = "http://127.0.0.1:5173/workspace/as-3f7c332f3e234ac0ad960dd2f55083b5"

const shoot = async (browser, { width, height, theme, out }) => {
  const context = await browser.newContext({ viewport: { width, height }, locale: "zh-CN" })
  const page = await context.newPage()
  await context.request.post("http://127.0.0.1:5173/api/auth/login", {
    data: { username: "zlyadmin", password: "qlxing.1" },
  })
  await page.addInitScript((mode) => { window.localStorage.setItem("zly-ai-video-studio.theme", mode) }, theme)
  await page.goto(url, { waitUntil: "networkidle" })
  await page.waitForSelector(".workspace-shell", { timeout: 20000 })
  await page.waitForTimeout(1800)
  await page.screenshot({ path: out })
  const info = await page.evaluate(() => ({
    theme: document.documentElement.dataset.theme,
    feed: (() => { const el = document.querySelector(".workspace-feed"); return { h: el.clientHeight, sh: el.scrollHeight } })(),
    composerMode: (() => { const el = document.querySelector(".workspace-composer"); return el ? getComputedStyle(el).backgroundColor : null })(),
  }))
  console.log(theme, width, JSON.stringify(info))
  await context.close()
}

const RUN = async () => {
  const browser = await chromium.launch({
    executablePath: "C:/Users/Administrator/AppData/Local/ms-playwright/chromium-1243/chrome-win64/chrome.exe",
    headless: true,
  })
  await shoot(browser, { width: 1280, height: 800, theme: "dark", out: "D:/zlyun/Toonflow/本地视频工作台/tmp/check-1280.png" })
  await shoot(browser, { width: 1440, height: 960, theme: "light", out: "D:/zlyun/Toonflow/本地视频工作台/tmp/check-light.png" })
  await browser.close()
}
RUN().catch((error) => { console.error(error); process.exit(1) })