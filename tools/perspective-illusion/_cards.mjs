import { chromium } from "playwright-core"

const RUN = async () => {
  const browser = await chromium.launch({
    executablePath: "C:/Users/Administrator/AppData/Local/ms-playwright/chromium-1243/chrome-win64/chrome.exe",
    headless: true,
  })
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, locale: "zh-CN" })
  const page = await context.newPage()
  await context.request.post("http://127.0.0.1:5173/api/auth/login", {
    data: { username: "zlyadmin", password: "qlxing.1" },
  })
  await page.goto("http://127.0.0.1:5173/workspace", { waitUntil: "networkidle" })
  await page.waitForSelector(".workspace-session-row", { timeout: 20000 })
  await page.waitForTimeout(1000)

  const total = await page.$$eval(".workspace-session-row", (els) => els.length)
  let cardShot = false
  for (let i = 0; i < total; i++) {
    const rows = await page.$$(".workspace-session-row")
    if (!rows[i]) continue
    await rows[i].click()
    await page.waitForTimeout(1500)
    const stat = await page.evaluate(() => {
      const overflow = [...document.querySelectorAll(".workspace-shell *")]
        .filter((el) => el.scrollWidth > el.clientWidth + 2 && getComputedStyle(el).overflowX !== "auto" && getComputedStyle(el).overflowX !== "scroll")
        .filter((el) => el.closest(".workspace-session") === null)
        .slice(0, 6)
        .map((el) => ({ tag: el.tagName, cls: String(el.className).slice(0, 40), sw: el.scrollWidth, cw: el.clientWidth }))
      return {
        question: document.querySelectorAll(".workspace-question").length,
        citation: document.querySelectorAll(".workspace-citations").length,
        web: document.querySelectorAll(".workspace-web-result").length,
        table: document.querySelectorAll(".workspace-markdown table").length,
        pre: document.querySelectorAll(".workspace-markdown pre").length,
        overflow,
      }
    })
    console.log(i, JSON.stringify(stat))
    if (!cardShot && stat.question) {
      const q = await page.evaluate(() => {
        const card = document.querySelector(".workspace-question")
        const opt = document.querySelector(".workspace-question-option")
        const r = (el) => { const b = el.getBoundingClientRect(); return { w: Math.round(b.width), h: Math.round(b.height) } }
        return { card: r(card), option: opt ? r(opt) : null, opts: document.querySelectorAll(".workspace-question-option").length }
      })
      console.log("card", JSON.stringify(q))
      await page.screenshot({ path: "D:/zlyun/Toonflow/本地视频工作台/tmp/check-card.png" })
      cardShot = true
    }
  }
  await browser.close()
}
RUN().catch((error) => { console.error(error); process.exit(1) })