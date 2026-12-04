import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    proxy: {
      '/ima.analyst_db.v1.AnalystDbService': {
        target: 'http://127.0.0.1:8791',
        changeOrigin: true,
      },
      '/media': {
        target: 'http://127.0.0.1:8791',
        changeOrigin: true,
      },
      '/schema': {
        target: 'http://127.0.0.1:8791',
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    sourcemap: false,
    chunkSizeWarningLimit: 1200,
  },
});
