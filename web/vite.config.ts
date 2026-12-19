import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  // Never load env files here: broker keys live in the repo root .env (CLAUDE.md §2.5, §11).
  envDir: false,
  server: {
    host: '127.0.0.1', // this computer only
    port: 5173,
    strictPort: true,
    proxy: { '/api/broker': 'http://127.0.0.1:8765' }, // the only process with the Alpaca keys
    fs: { strict: true, allow: ['.'] }, // nothing outside web/
  },
  preview: { host: '127.0.0.1', port: 4173, strictPort: true },
})
