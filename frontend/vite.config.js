import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import { readdirSync, readFileSync, writeFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { createHash } from 'node:crypto'

const backend = process.env.VITE_BACKEND || 'http://localhost:8000'

export default defineConfig({
  plugins: [react(), {
    name: 'versioned-offline-shell',
    apply: 'build',
    closeBundle() {
      const dir = resolve('dist')
      const assets = readdirSync(resolve(dir, 'assets')).filter(x => /\.(js|css)$/.test(x)).sort().map(x => '/assets/' + x)
      const files = ['/index.html', '/icon.svg', '/manifest.webmanifest', '/capture-worklet.js', '/playback-worklet.js', ...assets]
      const hash = createHash('sha256')
      for (const path of files) hash.update(readFileSync(dir + path))
      const template = readFileSync(resolve('src/sw-template.js'), 'utf8')
      writeFileSync(resolve(dir, 'sw.js'), template.replace('__CACHE_VERSION__', hash.digest('hex').slice(0, 16)).replace('__SHELL_FILES__', JSON.stringify(files)))
    },
  }],
  server: {
    port: 5173,
    proxy: {
      '/api': backend,
      '/ws': { target: backend.replace('http', 'ws'), ws: true },
    },
  },
})
