import { chromium } from "playwright-core"
const RUN = async () => {
  const browser = await chromium.launch({ executablePath: "C:/Users/Administrator/AppData/Local/ms-playwright/chromium-1243/chrome-win64/chrome.exe", headless: true })
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, locale: "zh-CN" })
  const page = await context.newPage()
  await context.request.post("http://127.0.0.1:5173/api/auth/login", { data: { username: "zlyadmin", password: "qlxing.1" } })
  await page.goto("http://127.0.0.1:5173/workspace", { waitUntil: "networkidle" })
  await page.waitForSelector(".workspace-session-row", { timeout: 20000 })
  const rows = await page.$$(".workspace-session-row")
  await rows[9].click()
  await page.waitForTimeout(1500)
  const info = await page.evaluate(() => {
    const ul = document.querySelector(".workspace-markdown ul")
    const li = ul?.querySelector("li")
    const ol = document.querySelector(".workspace-markdown ol")
    const cs = (el) => el ? { listStyle: getComputedStyle(el).listStyleType, paddingLeft: getComputedStyle(el).paddingLeft, display: getComputedStyle(el).display, margin: getComputedStyle(el).margin } : null
    return { ul: cs(ul), li: cs(li), ol: cs(ol), marker: li ? getComputedStyle(li, "::marker").content : null }
  })
  console.log(JSON.stringify(info, null, 2))
  await browser.close()
}
RUN().catch((e) => { console.error(e); process.exit(1) })
