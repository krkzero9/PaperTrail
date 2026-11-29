import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// Backend (FastAPI) runs on 127.0.0.1:8000; the dev server forwards API paths to it.
const backend = process.env.PT_BACKEND ?? 'http://127.0.0.1:8000'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    proxy: {
      '/admin': backend,
      '/screening': backend,
      '/suspects': backend,
      '/graph': backend,
      '/docs/': backend,
      '/tokens': backend,
      '/accuse': backend,
      '/llm': backend,
      '/ledger': backend,
      '/efficiency': backend,
      '/cases': backend,
      '/health': backend,
      '/runlog': backend, '/triage': backend, '/extract': backend, '/clickhouse': backend, '/metrics': backend,
      '/auth': backend, '/pipeline': backend,
    },
  },
})
