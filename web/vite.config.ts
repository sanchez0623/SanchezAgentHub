import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    port: 5176,
    proxy: {
      '/api': 'http://127.0.0.1:8003',
      '/mcp': 'http://127.0.0.1:8003',
      '/health': 'http://127.0.0.1:8003',
    },
  },
})
