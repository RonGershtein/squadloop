// Runs at build time: turns pixel-agents' artwork into .build/assets.json and .build/cast.png.
import fs from 'node:fs'
import path from 'node:path'
import { PNG } from 'pngjs'
import { buildFurnitureCatalog } from '@pa/core/src/assets/build.ts'
import { decodeAllFloors, decodeAllFurniture, decodeAllWalls } from '@pa/core/src/assets/loader.ts'
import { decodePetPng } from '@pa/core/src/assets/pngDecoder.ts'
import { newProfile, randomize } from '@pa/core/src/characters/profiles.ts'
import { CharacterRenderer } from '@pa/core/src/characters/renderer.ts'
import { colorArt, EYE_FOLDERS, startingUtop } from '@pa/core/src/characters/slots.ts'
import { decodeWardrobe, parseWardrobeManifest } from '@pa/core/src/characters/wardrobe.ts'

const [, , source, out] = process.argv
const art = path.join(source, 'core/src/characters/art'), assets = path.join(source, 'webview-ui/public/assets')
const files = new Map<string, any>()
for (const file of fs.readdirSync(art, { recursive: true, encoding: 'utf-8' }) as string[]) {
  if (!file.endsWith('.png')) continue
  const png = PNG.sync.read(fs.readFileSync(path.join(art, file)))
  files.set(file.split(path.sep).join('/').replace(/\.png$/, ''), { width: png.width, height: png.height, data: new Uint8ClampedArray(png.data) })
}
const renderer = new CharacterRenderer(decodeWardrobe(parseWardrobeManifest(JSON.parse(fs.readFileSync(path.join(art, 'wardrobe.json'), 'utf-8'))), files, EYE_FOLDERS))

function dress(parts: object, colors: Record<string, string>, skin?: string) {
  const p: any = { ...newProfile(), shoes: 'sneakers', pants: 'jeans', ...parts }
  p.utop = startingUtop(p.body)
  if (p.full) p.top = p.pants = undefined
  for (const [key, hex] of Object.entries(colors)) p.colors[key] = renderer.swatchValue(colorArt(p, key as any), hex, key as any)
  if (skin) p.colors.skin = { h: 0, s: 0, b: 0, c: 0, palette: skin }
  return p
}

// One fixed look per role, in the order of ROLES in office.ts, then looks for everybody else.
const cast = [
  dress({ hair: 'side_swept', full: 'suit_and_tie' }, { hair: '#5a3a22', full: '#34486b' }),
  dress({ body: 'bust', hair: 'bob', top: 'turtleneck', shades: 'glasses', pants: 'skirt' }, { hair: '#c9c9d2', top: '#6d4c9f', pants: '#2f2f3a' }, 'Pale'),
  dress({ hair: 'mop', top: 'tshirt', jacket: 'open_shirt' }, { hair: '#2a2020', top: '#e8e8e8', jacket: '#2f7fe0', pants: '#33415c' }, 'Tan'),
  dress({ body: 'bust', hair: 'high_ponytail', top: 'tshirt', hairshades: 'hairshades', lanyard: 'lanyard' }, { hair: '#d2562a', top: '#f0a020' }),
  dress({ hair: 'slicked_back', beard: 'full_beard', shades: 'glasses', top: 'long_sleeved_shirt', jacket: 'vest' }, { hair: '#8a8a92', top: '#f0f0f0', jacket: '#7a2f3a' }),
  dress({ hair: 'short', hat: 'badge_cap', shades: 'shades', top: 'long_sleeved_shirt', shoes: 'boots' }, { hair: '#1c1c22', hat: '#22304a', top: '#22304a', pants: '#1c2230' }, 'Dark'),
  dress({ hair: 'spiky', top: 'tshirt', jacket: 'bomber', pants: 'shorts' }, { hair: '#e0b84c', top: '#ffffff', jacket: '#2f9e57', pants: '#2b2b33' }),
]
let seed = 11 // fixed, so a rebuild gives the same people
Math.random = () => (seed = (seed * 1103515245 + 12345) & 0x7fffffff) / 0x7fffffff
while (cast.length < 16) {
  const p = newProfile()
  randomize(renderer, p)
  cast.push(p)
}
const sheet = new PNG({ width: 128, height: 96 * cast.length })
cast.forEach((p, i) => Buffer.from(renderer.sheet(p)).copy(sheet.data, i * 128 * 96 * 4))
fs.writeFileSync(path.join(out, 'cast.png'), PNG.sync.write(sheet, { deflateLevel: 9 }))

const used = /^(DESK_FRONT|PC_FRONT|CUSHIONED_BENCH|DOUBLE_BOOKSHELF|CLOCK|WHITEBOARD|LARGE_PAINTING|SMALL_PAINTING|PLANT|PLANT_2)/
const catalog = buildFurnitureCatalog(assets).filter(entry => used.test(entry.id))
const pets = fs.readdirSync(path.join(assets, 'pets')).sort()
fs.writeFileSync(path.join(out, 'assets.json'), JSON.stringify({
  floors: decodeAllFloors(assets), walls: decodeAllWalls(assets).slice(0, 1), catalog, furniture: decodeAllFurniture(assets, catalog),
  pets: pets.map(name => decodePetPng(fs.readFileSync(path.join(assets, 'pets', name, 'pet.png')))), petNames: pets,
}))
