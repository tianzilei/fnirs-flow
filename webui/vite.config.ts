import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  publicDir: 'src/brand',
  build: {
    outDir: '../fnirs_flow/resources/webui/dist',
    emptyOutDir: true,
  },
  server: {
    host: '127.0.0.1',
    port: 3000,
    proxy: {
      '/api': {
        target: process.env.FNIRS_WEBUI_API_TARGET ?? 'http://localhost:8000',
        changeOrigin: true,
      },
    },
  },
});
