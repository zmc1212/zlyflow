import { chromium } from "playwright-core"

const RUN = async () => {
  const browser = await chromium.launch({
    executablePath: "C:/Users/Administrator/AppData/Local/ms-playwright/chromium-1243/chrome-win64/chrome.exe",
    headless: true,
  })
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, locale: "zh-CN" })
  const page = await context.newPage()
  await context.request.post("http://127.0.0.1:5173/api/auth/login", { data: { username: "zlyadmin", password: "qlxing.1" } })
  await page.goto("http://127.0.0.1:5173/workspace", { waitUntil: "networkidle" })
  await page.waitForSelector(".workspace-session-row", { timeout: 20000 })
  const rows = await page.$$(".workspace-session-row")
  await rows[9].click()
  await page.waitForTimeout(1800)
  const info = await page.evaluate(() => {
    const strong = document.querySelector(".workspace-title strong")
    const cs = getComputedStyle(strong)
    const ul = document.querySelector(".workspace-markdown ul")
    return {
      title: {
        text: strong.textContent,
        len: strong.textContent.length,
        clientW: strong.clientWidth,
        scrollW: strong.scrollWidth,
        ellipsis: cs.textOverflow,
        overflow: cs.overflow,
      },
      listStyle: ul ? getComputedStyle(ul).listStyleType : null,
      markerColor: ul ? getComputedStyle(ul.querySelector("li"), "::marker").color : null,
      questionRect: (() => { const q = document.querySelector(".workspace-question"); if (!q) return null; const b = q.getBoundingClientRect(); return { x: Math.round(b.x), y: Math.round(b.y), w: Math.round(b.width), h: Math.round(b.height) } })(),
    }
  })
  console.log(JSON.stringify(info, null, 2))
  await page.evaluate(() => {
    const q = document.querySelector(".workspace-question")
    if (q) q.scrollIntoView({ block: "center" })
  })
  await page.waitForTimeout(400)
  await page.screenshot({ path: "D:/zlyun/Toonflow/本地视频工作台/tmp/check-card2.png" })
  await browser.close()
}
RUN().catch((error) => { console.error(error); process.exit(1) })