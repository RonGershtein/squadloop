// Rebuilds scripts/office.js. Only needed after a change in this folder:
//   git clone https://github.com/pixel-agents-hq/pixel-agents && git -C pixel-agents checkout 746663c
//   cd office && npm install && node build.mjs ../path/to/pixel-agents
import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import * as esbuild from 'esbuild'

const source = path.resolve(process.argv[2] ?? '')
if (!fs.existsSync(path.join(source, 'webview-ui/src/office'))) throw new Error('usage: node build.mjs <pixel-agents checkout>')
process.chdir(import.meta.dirname)
fs.mkdirSync('.build', { recursive: true })
const shared = { bundle: true, alias: { '@pa': source }, nodePaths: [path.resolve('node_modules')], logLevel: 'warning' }
await esbuild.build({ ...shared, entryPoints: ['assets.ts'], platform: 'node', format: 'cjs', outfile: '.build/assets.cjs' })
execFileSync('node', ['.build/assets.cjs', source, '.build'], { stdio: 'inherit' })
const license = fs.readFileSync(path.join(source, 'LICENSE'), 'utf-8')
await esbuild.build({
  ...shared, entryPoints: ['office.ts'], platform: 'browser', format: 'iife', globalName: 'SquadOffice', minify: true, target: 'es2022',
  loader: { '.png': 'dataurl' }, define: { 'process.env.NODE_ENV': '"production"' }, outfile: '../scripts/office.js',
  banner: { js: `/*! Contains the office engine and artwork of pixel-agents (https://github.com/pixel-agents-hq/pixel-agents).\nCharacters based on MetroCity by JIK-A-4 (https://jik-a-4.itch.io/metrocity-free-topdown-character-pack).\n\n${license}*/` },
})
console.log('scripts/office.js', Math.round(fs.statSync('../scripts/office.js').size / 1024), 'KB')
