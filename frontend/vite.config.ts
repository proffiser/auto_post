import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import { fileURLToPath, URL } from 'node:url'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) },
  },
  build: {
    // es2022 ради top-level await: его использует noVNC, а он нужен экрану
    // ручного входа. Планка отсекает браузеры старше Chrome 89 / Safari 15 —
    // для служебной панели это не потеря.
    target: 'es2022',
  },
  optimizeDeps: {
    esbuildOptions: { target: 'es2022' },
  },
  server: {
    port: 5173,
    proxy: {
      // Реальный бэкенд подключается сюда; пока VITE_USE_MOCK=1 запросы не уходят.
      '/api': { target: 'http://localhost:8000', changeOrigin: true },
      // Труба к экрану ручного входа — websocket, ему нужен отдельный флаг.
      '/api/accounts': { target: 'http://localhost:8000', changeOrigin: true, ws: true },
    },
  },
})
