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
  await page.waitForTimeout(1500)
  const info = await page.evaluate(() => {
    const r = (el) => { if (!el) return null; const b = el.getBoundingClientRect(); return { x: Math.round(b.x), y: Math.round(b.y), w: Math.round(b.width), h: Math.round(b.height), right: Math.round(b.right) } }
    const topbar = document.querySelector(".workspace-topbar")
    const kids = [...topbar.children].map((el) => ({ cls: String(el.className).slice(0, 30), rect: r(el) }))
    const space = topbar.querySelector(".ant-space")
    const chip = document.querySelector(".workspace-tool-chip")
    const model = document.querySelector(".workspace-model-select")
    return {
      shell: r(document.querySelector(".workspace-shell")),
      main: r(document.querySelector(".workspace-main")),
      topbar: r(topbar),
      topbarKids: kids,
      space: r(space),
      spaceItems: space ? [...space.children].map((el) => ({ label: el.textContent.trim().slice(0, 8), rect: r(el) })) : null,
      chip: chip ? { rect: r(chip), cls: chip.className, status: chip.dataset.status } : null,
      chipSmall: chip ? r(chip.querySelector("small")) : null,
      model: model ? { rect: r(model), maxW: getComputedStyle(model).maxWidth } : null,
      toolbar: r(document.querySelector(".workspace-composer-toolbar")),
      toolbarKids: [...document.querySelector(".workspace-composer-toolbar").children].map((el) => ({ cls: String(el.className).slice(0, 24) || el.tagName, text: el.textContent.trim().slice(0, 12), rect: r(el) })),
    }
  })
  console.log(JSON.stringify(info, null, 2))
  await browser.close()
}
RUN().catch((error) => { console.error(error); process.exit(1) })