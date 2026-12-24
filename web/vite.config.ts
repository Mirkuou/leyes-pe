import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  build: {
    outDir: 'dist',
    minify: 'esbuild',
  },
  server: {
    port: 5173,
    proxy: {
      '/conversations': 'http://127.0.0.1:8000',
      '/query': 'http://127.0.0.1:8000',
    },
  },
})
