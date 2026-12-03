import { cpSync, existsSync, mkdirSync, rmSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = dirname(fileURLToPath(import.meta.url))
const root = resolve(__dirname, '..')
const srcBase = resolve(root, 'node_modules', 'pdfjs-dist')
const outBase = resolve(root, 'public', 'pdfjs')

if (!existsSync(srcBase)) {
  console.error('pdfjs-dist not found in node_modules')
  process.exit(1)
}

rmSync(outBase, { recursive: true, force: true })
mkdirSync(outBase, { recursive: true })

const workerSrc = resolve(srcBase, 'build', 'pdf.worker.min.mjs')
cpSync(workerSrc, resolve(outBase, 'pdf.worker.min.mjs'))

for (const dirName of ['cmaps', 'standard_fonts', 'wasm']) {
  const srcDir = resolve(srcBase, dirName)
  if (existsSync(srcDir)) {
    cpSync(srcDir, resolve(outBase, dirName), { recursive: true })
  }
}

console.log(`Bundled same-origin PDF.js assets into ${outBase}`)
