// The Team tab: pixel-agents' office engine, fed with the dashboard's own data.
// "@pa" is a checkout of https://github.com/pixel-agents-hq/pixel-agents (see build.mjs).
import { sheetToDirectionSprites } from '@pa/core/src/assets/characterSheet.ts'
import { TILE_SIZE } from '@pa/webview-ui/src/office/types.ts'
import { OfficeState } from '@pa/webview-ui/src/office/engine/officeState.ts'
import { startGameLoop } from '@pa/webview-ui/src/office/engine/gameLoop.ts'
import { renderFrame } from '@pa/webview-ui/src/office/engine/renderer.ts'
import { setFloorSprites } from '@pa/webview-ui/src/office/floorTiles.ts'
import { buildDynamicCatalog } from '@pa/webview-ui/src/office/layout/furnitureCatalog.ts'
import { overlayProjection } from '@pa/webview-ui/src/office/projection.ts'
import { setPetTemplates } from '@pa/webview-ui/src/office/sprites/petSpriteData.ts'
import { setCharacterTemplates } from '@pa/webview-ui/src/office/sprites/spriteData.ts'
import { setProviderCapabilities } from '@pa/webview-ui/src/office/toolUtils.ts'
import { setWallSprites } from '@pa/webview-ui/src/office/wallTiles.ts'
import assets from './.build/assets.json'
import castImage from './.build/cast.png'

type Person = { id: string; role: string; of: string | null; label: string; state: string; tool: string; doing: string }
type Room = { id: string; squad: boolean; title: string; folder: string; status: string; cost: number; people: Person[] }
type Placed = { col: number; row: number; width: number; height: number; seats: number; perRow: number }

const VOID = 255, WALL = 0, WOOD = 7, PLAIN = 1
const COLORS = { wall: { h: 214, s: 30, b: -100, c: -55 }, wood: { h: 25, s: 48, b: -43, c: -88 }, plain: { h: 209, s: 39, b: -25, c: -80 } }
const ROLES = ['lead', 'critic', 'coder', 'tester', 'reviewer', 'security', 'coach']
const HEADING_ROWS = 2
const CHIPS: Record<string, [string, string]> = {
  you: ['you', 'Your turn'], failed: ['failed', 'Failed'], changes: ['you', 'Sent it back'], pass: ['pass', 'Passed'],
}
const REST: Record<string, string> = { idle: 'Waiting', done: 'Done' }

async function loadSprites() {
  const image = new Image()
  image.src = castImage
  await image.decode()
  const canvas = document.createElement('canvas')
  canvas.width = image.width
  canvas.height = image.height
  const ctx = canvas.getContext('2d', { willReadFrequently: true })!
  ctx.drawImage(image, 0, 0)
  const cast = Array.from({ length: image.height / 96 }, (_, i) => sheetToDirectionSprites(ctx.getImageData(0, i * 96, 128, 96).data, 128))
  setCharacterTemplates(cast)
  setPetTemplates(assets.pets as never, assets.petNames)
  setFloorSprites(assets.floors)
  setWallSprites(assets.walls)
  buildDynamicCatalog({ catalog: assets.catalog, sprites: assets.furniture } as never)
  setProviderCapabilities({ readingTools: ['Read', 'Grep', 'Glob', 'WebFetch', 'WebSearch'], subagentToolNames: [] })
  return cast.length
}

/** Rooms side by side, wrapping onto a new row when the screen is full. */
function arrange(rooms: Room[], seats: Map<string, number>, screenCols: number) {
  const placed = new Map<string, Placed>()
  let col = 0, row = 0, tallest = 0, cols = screenCols
  for (const room of rooms) {
    const count = seats.get(room.id)!, perRow = Math.max(1, Math.min(4, count, Math.floor((screenCols - 2) / 4)))
    const width = perRow * 4 + 2, height = HEADING_ROWS + 3 + Math.ceil(count / perRow) * 5
    if (col && col + width > screenCols) { col = 0; row += tallest; tallest = 0 }
    placed.set(room.id, { col, row, width, height, seats: count, perRow })
    col += width + 1
    cols = Math.max(cols, col - 1)
    tallest = Math.max(tallest, height)
  }
  return { placed, cols, rows: row + tallest }
}

function buildLayout(rooms: Room[], placed: Map<string, Placed>, cols: number, rows: number) {
  const tiles = new Array(cols * rows).fill(VOID), tileColors = new Array(cols * rows).fill(null), furniture: object[] = []
  for (const room of rooms) {
    const p = placed.get(room.id)!, wall = p.row + HEADING_ROWS, bottom = p.row + p.height - 1, right = p.col + p.width - 1
    for (let r = wall; r <= bottom; r++) for (let c = p.col; c <= right; c++) {
      const edge = r === wall || r === bottom || c === p.col || c === right
      tiles[r * cols + c] = edge ? WALL : room.squad ? WOOD : PLAIN
      tileColors[r * cols + c] = edge ? COLORS.wall : room.squad ? COLORS.wood : COLORS.plain
    }
    const put = (type: string, col: number, row: number, uid = `${type}${col}`) => furniture.push({ uid: `${room.id}:${uid}`, type, col, row })
    for (let i = 0; i < p.seats; i++) {
      const c = p.col + 2 + (i % p.perRow) * 4, r = wall + 2 + Math.floor(i / p.perRow) * 5
      put('DESK_FRONT', c, r, `desk${i}`)
      put('PC_FRONT_OFF', c + 1, r, `pc${i}`)
      put('CUSHIONED_BENCH', c + 1, r + 2, `seat${i}`)
    }
    const inner = p.width - 2
    if (inner >= 5) { put('DOUBLE_BOOKSHELF', p.col + 1, wall - 1); put('CLOCK', p.col + 4, wall - 1) }
    if (inner >= 9) { put(room.squad ? 'WHITEBOARD' : 'LARGE_PAINTING', p.col + 6, wall - 1); put('SMALL_PAINTING', right - 2, wall - 1) }
    if (inner >= 13) { put('DOUBLE_BOOKSHELF', p.col + 10, wall - 1) }
    put('PLANT', right - 1, bottom - 2)
    put('PLANT_2', p.col + 1, bottom - 2)
  }
  const pets = rooms.some(r => r.squad) || rooms.length > 1 ? assets.petNames.map((name, i) => ({ id: name, petType: i })) : []
  return { version: 1, cols, rows, tiles, tileColors, furniture, pets }
}

function element(className: string, parent: HTMLElement) {
  const node = document.createElement('div')
  node.className = className
  parent.append(node)
  return node
}

export async function create(root: HTMLElement, openRun: (session: string) => void) {
  const castSize = await loadSprites()
  const calm = matchMedia('(prefers-reduced-motion: reduce)').matches
  root.replaceChildren()
  const canvas = document.createElement('canvas')
  canvas.setAttribute('role', 'img')
  root.append(canvas)
  const overlay = element('office-labels', root)

  let office: OfficeState | null = null
  let rooms: Room[] = [], shape = '', cols = 1, rows = 1, zoom = 3
  const order: string[] = []
  const seatCount = new Map<string, number>()
  const seatOf = new Map<string, number>()
  const numbers = new Map<string, number>()
  const shown = new Map<string, { person: Person; id: number; helperOf?: number; state: string; tool: string }>()
  const labels = new Map<string, HTMLElement>()
  const headings = new Map<string, HTMLElement>()

  const numberOf = (key: string) => numbers.get(key) ?? (numbers.set(key, numbers.size + 1), numbers.size)
  const isHelper = (room: Room, p: Person) => room.squad && p.role === 'helper'
  const lookOf = (room: Room, p: Person, id: number) => {
    const known = ROLES.indexOf(p.role)
    return known > 0 || (known === 0 && room.squad) ? known : ROLES.length + (id * 5) % (castSize - ROLES.length)
  }

  function seatFor(room: Room, key: string) {
    if (!seatOf.has(key)) {
      const taken = new Set([...seatOf].filter(([k]) => k.startsWith(room.id + '/')).map(([, s]) => s))
      let free = 0
      while (taken.has(free)) free++
      seatOf.set(key, free)
    }
    return seatOf.get(key)!
  }

  function layOut(force = false) {
    const width = root.clientWidth, dpr = devicePixelRatio || 1
    zoom = Math.max(1, Math.round((width >= 1000 ? 3 : 2) * dpr))
    const screenCols = Math.floor(width * dpr / (TILE_SIZE * zoom))
    const next = JSON.stringify([screenCols, zoom, rooms.map(r => [r.id, r.squad, seatCount.get(r.id)])])
    if (next === shape && !force) return
    shape = next
    const plan = arrange(rooms, seatCount, screenCols)
    cols = plan.cols
    rows = plan.rows
    canvas.width = Math.round(width * dpr)
    canvas.height = rows * TILE_SIZE * zoom
    canvas.style.width = width + 'px'
    canvas.style.height = canvas.height / dpr + 'px'
    office = new OfficeState(buildLayout(rooms, plan.placed, cols, rows) as never)
    shown.clear()
    const view = overlayProjection({ cols, rows }, { width, height: canvas.height / dpr }, zoom, { x: 0, y: 0 }, dpr)
    for (const room of rooms) {
      const p = plan.placed.get(room.id)!, head = headings.get(room.id)!
      head.style.left = view.toScreenX(p.col * TILE_SIZE) + 'px'
      head.style.top = view.toScreenY(p.row * TILE_SIZE) + 'px'
      head.style.width = p.width * TILE_SIZE * zoom / dpr + 'px'
    }
  }

  function seat(room: Room, first: boolean) {
    const present = new Set<string>()
    for (const p of [...room.people].sort((a, b) => +isHelper(room, a) - +isHelper(room, b))) {
      const key = `${room.id}/${p.id}`, id = numberOf(key)
      present.add(key)
      let entry = shown.get(key)
      if (!entry) {
        if (isHelper(room, p)) {
          const parent = numberOf(`${room.id}/${p.of}`)
          entry = { person: p, id: office!.addSubagent(parent, p.id), helperOf: parent, state: '', tool: '' }
        } else {
          office!.addAgent(id, lookOf(room, p, id), 0, `${room.id}:seat${seatFor(room, key)}`, first || calm)
          entry = { person: p, id, state: '', tool: '' }
          if (p.state !== 'working') office!.restAgent(id)
        }
        shown.set(key, entry)
      }
      entry.person = p
      if (entry.state !== p.state) { office!.setAgentActive(entry.id, p.state === 'working'); entry.state = p.state }
      if (entry.tool !== p.tool) { office!.setAgentTool(entry.id, p.tool || null); entry.tool = p.tool }
    }
    for (const [key, entry] of shown) {
      if (!key.startsWith(room.id + '/') || present.has(key)) continue
      if (entry.helperOf !== undefined) office!.removeSubagent(entry.helperOf, entry.person.id)
      else { office!.removeAgent(entry.id); seatOf.delete(key) }
      shown.delete(key)
    }
  }

  function describe() {
    for (const [key, label] of labels) if (!shown.has(key)) { label.remove(); labels.delete(key) }
    for (const [key, { person: p, id, helperOf }] of shown) {
      if (helperOf !== undefined) continue // named on the label of the one it helps
      const helpers = [...shown.values()].filter(e => e.helperOf === id).map(e => e.person.label).join(', ')
      const label = labels.get(key) ?? element('office-label', overlay)
      labels.set(key, label)
      const chip = CHIPS[p.state], doing = p.state === 'working' ? p.doing || 'Thinking' : REST[p.state] ?? ''
      const text = [chip?.[1], p.label, doing, helpers].join('|')
      if (label.dataset.text === text) continue
      label.dataset.text = text
      label.dataset.state = p.state
      label.replaceChildren()
      if (chip) element('office-chip ' + chip[0], label).textContent = chip[1]
      element('office-name', label).textContent = p.label
      if (doing) element('office-doing', label).textContent = doing
      if (helpers) element('office-helpers', label).textContent = `With ${helpers}`
    }
    canvas.setAttribute('aria-label', `Pixel office with ${rooms.length} jobs and ${shown.size} agents. Their names and work are listed as text.`)
  }

  function head(room: Room) {
    let node = headings.get(room.id)
    if (!node) headings.set(room.id, node = element('office-heading', overlay))
    const working = room.people.filter(p => p.state === 'working').length
    const facts = [room.folder !== room.title && room.folder, `${working} working`, '$' + room.cost.toFixed(2)].filter(Boolean).join(', ')
    if (node.dataset.text === room.title + facts) return
    node.dataset.text = room.title + facts
    node.replaceChildren()
    const title = document.createElement(room.squad ? 'button' : 'h2')
    title.textContent = room.title
    title.title = room.squad ? 'Open this run' : room.title
    if (room.squad) title.onclick = () => openRun(room.id)
    node.append(title)
    element('office-facts', node).textContent = facts
  }

  function update(latest: Room[]) {
    for (const room of latest) if (!order.includes(room.id)) order.push(room.id)
    rooms = [...latest].sort((a, b) => +b.squad - +a.squad || order.indexOf(a.id) - order.indexOf(b.id))
    for (const [id, node] of headings) if (!rooms.some(r => r.id === id)) { node.remove(); headings.delete(id) }
    for (const room of rooms) {
      head(room)
      const wanted = Math.max(2, room.people.filter(p => !isHelper(room, p)).length)
      seatCount.set(room.id, Math.max(wanted, seatCount.get(room.id) ?? 0))
    }
    const before = office
    layOut()
    for (const room of rooms) seat(room, before !== office)
    describe()
    if (before !== office) loop.redraw() // resizing cleared the canvas
  }

  function placeLabels() {
    const dpr = devicePixelRatio || 1
    const view = overlayProjection({ cols, rows }, { width: canvas.width / dpr, height: canvas.height / dpr }, zoom, { x: 0, y: 0 }, dpr)
    for (const [key, entry] of shown) {
      const ch = office!.characters.get(entry.id), label = labels.get(key)
      if (!ch || !label) continue
      label.style.transform = `translate(${Math.round(view.toScreenX(ch.x))}px, ${Math.round(view.toScreenY(ch.y + 9))}px) translateX(-50%)`
    }
  }

  const loop = startGameLoop(canvas, {
    update: dt => office?.update(calm ? 0 : dt),
    render: ctx => {
      if (!office) return
      renderFrame(ctx, {
        canvasWidth: canvas.width, canvasHeight: canvas.height, zoom, panX: 0, panY: 0, layout: office.shownLayout(),
        tileMap: office.shownTileMap(), furniture: office.furniture, characters: office.getCharacters(), pets: office.getPets(),
      })
      placeLabels()
    },
  })
  const resize = new ResizeObserver(() => { if (rooms.length) update(rooms) })
  resize.observe(root)
  return { update, stop: () => { loop.stop(); resize.disconnect() } }
}
