import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// Locally the backend runs on :9000 (see the Backend README); the proxy keeps it same-origin, so no CORS.
export default defineConfig({
  plugins: [react()],
  server: { proxy: { '/api': process.env.API_PROXY ?? 'http://localhost:9000' } },
})
