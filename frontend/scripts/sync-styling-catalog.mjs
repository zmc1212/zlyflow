import { readFile, writeFile } from "node:fs/promises"

const site = "https://shisei.indaloop.app"
const snapshotPath = new URL("../src/canvas/styling/reference-catalog-data.json", import.meta.url)
const libraryKeys = ["costume", "scene", "light", "prop", "furniture"]
const garmentOrder = ["现代日常", "正式与礼服", "职业与制服", "节日与派对"]
const mediaFile = /^[\w-]+\.webp$/

async function sourceText(path) {
  const response = await fetch(`${site}${path}`, { signal: AbortSignal.timeout(25_000) })
  if (!response.ok) throw new Error(`Shisei ${path} returned HTTP ${response.status}`)
  return response.text()
}

const poseGroups = [
  ["躺姿", /\b(lying|reclining|supine|prone)\b/i],
  ["坐姿", /\b(sitting|seated|sits)\b/i],
  ["跪姿", /\b(kneeling|kneels|on one knee|on both knees)\b/i],
  ["蹲姿", /\b(squatting|crouching|squats|crouches)\b/i],
  ["站姿", /\b(standing|stands|upright|on tiptoe)\b/i],
]

const poseDetails = [
  ["转身回望", /look(?:s|ing)? back|over (?:her |his |their |the )?shoulder/i],
  ["举臂", /arm(?:s)? (?:raised|lifted|extended) (?:overhead|above)|(?:raised|raises|lifting) both arms/i],
  ["抱头", /both hands (?:behind|on top of|over) (?:her |his |their |the )?head/i],
  ["手靠头侧", /hand (?:on|at|behind|touching) (?:her |his |their |the )?(?:head|hair|temple|ear)/i],
  ["托腮", /chin|cheek resting/i],
  ["扶腰", /hands? (?:on|at|resting on|placed on) (?:her |his |their |the )?(?:waist|hip)/i],
  ["手撑地", /hand(?:s)? .*?(?:on the floor|planted on the ground|braced on the floor)/i],
  ["单膝屈起", /one knee (?:raised|bent)|one leg bent/i],
  ["交叉腿", /crossed legs|legs crossed|ankles crossed/i],
  ["向前俯身", /lean(?:ing|s)? forward|bent forward/i],
  ["向后倾", /lean(?:ing|s)? back|arched back(?:ward)?/i],
  ["抬腿", /one leg (?:raised|lifted|off the ground)|raising one leg/i],
  ["伸手", /reach(?:ing|es)? (?:out|forward|up)|arm extended/i],
]

function normalizePose(row, previousTitles) {
  // Use Shisei's original descriptions, not the inherited name, categories or orig_id.
  if (row.rating !== "general" || typeof row.id !== "string" || !/^[\w-]+$/.test(row.id) || !row.views) return null
  const views = Object.entries(row.views).filter(([, filename]) => typeof filename === "string" && mediaFile.test(filename))
  if (!views.length) return null
  const description = typeof row.desc_en === "string" ? row.desc_en : ""
  const category = previousTitles.get(row.id)?.category ?? (row.series === "duo" ? "双人姿势"
    : row.series === "upper" ? "半身姿势"
      : poseGroups.find(([, pattern]) => pattern.test(description))?.[0] ?? "其他姿势")
  const details = poseDetails.filter(([, pattern]) => pattern.test(description)).slice(0, 2).map(([label]) => label)
  const title = previousTitles.get(row.id)?.title || [category, ...details].join(" · ")
  const depth = views.flatMap(([angle]) => mediaFile.test(row.maps?.[angle] ?? "") ? [[angle, row.maps[angle]]] : [])
  return { id: row.id, title, category, description, views, depth }
}

async function fetchLibrary(key) {
  const body = await sourceText(`/${key}/`)
  const block = body.match(/<script id="libdata" type="application\/json">([\s\S]*?)<\/script>/)?.[1]
  if (!block) throw new Error(`Shisei library data is missing: ${key}`)
  const data = JSON.parse(block)
  if (data.lib !== key || !new RegExp(`^${key}/(?:grey|plain)$`).test(data.dir)
    || !Array.isArray(data.views) || !data.views.every((view) => typeof view === "string")
    || !Array.isArray(data.cats) || !Array.isArray(data.items)) {
    throw new Error(`Unrecognized Shisei library: ${key}`)
  }
  const categories = new Map(data.cats.map((category) => [category.key, category.name?.zh]))
  const items = data.items.flatMap((item) => {
    if (item.r !== "general" || !Array.isArray(item.v) || typeof item.id !== "string"
      || !/^[\w-]+$/.test(item.id) || typeof item.n?.zh !== "string") return []
    const views = item.v.map((filename) => typeof filename === "string" && mediaFile.test(filename) ? filename : null)
    if (!views.some(Boolean)) return []
    return [{
      id: item.id, title: item.n.zh, category: categories.get(item.cat) ?? "",
      search: [item.n.en, item.sub?.zh, item.sub?.en].filter(Boolean).join(" "),
      views, primary: Number.isInteger(item.m) ? item.m : undefined,
    }]
  })
  if (!items.length) throw new Error(`Shisei library contains no usable items: ${key}`)
  if (key === "costume") {
    const priority = (category) => {
      const index = garmentOrder.indexOf(category)
      return index < 0 ? garmentOrder.length : index
    }
    items.sort((a, b) => priority(a.category) - priority(b.category))
  }
  return { key, dir: data.dir, views: data.views, items }
}

const previous = JSON.parse(await readFile(snapshotPath, "utf8"))
const local = Array.isArray(previous)
  ? previous.filter((item) => item.role === "person" || item.role === "hair")
  : previous.local
const previousPoses = Array.isArray(previous)
  ? previous.filter((item) => item.role === "pose").map((item) => ({ ...item, id: item.id.replace(/^shisei-pose-/, "") }))
  : previous.poses
if (!Array.isArray(local) || !Array.isArray(previousPoses)) throw new Error("Unrecognized local styling catalog")
const previousTitles = new Map(previousPoses.map((item) => [item.id, item]))
const [poseSource, ...libraries] = await Promise.all([
  sourceText("/catalog.json").then(JSON.parse),
  ...libraryKeys.map(fetchLibrary),
])
if (!Array.isArray(poseSource)) throw new Error("Unrecognized Shisei pose catalog")
const poses = poseSource.map((pose) => normalizePose(pose, previousTitles)).filter(Boolean)
if (!poses.length || !poses.some((pose) => pose.depth.length)) throw new Error("Shisei pose views or depth maps are missing")
const duplicates = new Map()
for (const pose of poses) duplicates.set(pose.title, (duplicates.get(pose.title) ?? 0) + 1)
for (const pose of poses) {
  if (duplicates.get(pose.title) > 1) pose.title += ` · ${pose.id}`
}

const rows = (items, indent) => items.map((item) => " ".repeat(indent) + JSON.stringify(item)).join(",\n")
const libraryRows = libraries.map(({ items, ...meta }) => `${JSON.stringify(meta).slice(0, -1)},"items":[\n${rows(items, 4)}\n  ]}`).join(",\n  ")
await writeFile(snapshotPath, `{\n  "local":[\n${rows(local, 4)}\n  ],\n  "poses":[\n${rows(poses, 4)}\n  ],\n  "libraries":[\n  ${libraryRows}\n  ]\n}\n`, "utf8")
console.log(`Shisei: ${poses.length} poses, ${poses.reduce((count, pose) => count + pose.depth.length, 0)} depth views`)
console.log(libraries.map((lib) => `${lib.key}=${lib.items.length}`).join(" "))
