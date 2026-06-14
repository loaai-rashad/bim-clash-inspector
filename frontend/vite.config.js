import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// Kiosk UI talks to the FastAPI backend on :8000. In dev we proxy /api -> backend
// so frontend and backend share one origin (matches the single-origin prod build).
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    host: '127.0.0.1',
    port: 5174,
    proxy: { '/api': 'http://127.0.0.1:8000' },
  },
})
