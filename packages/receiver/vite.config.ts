import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { resolve } from 'node:path';

const serverPort = process.env.ORBIT_NO_TLS === '1' ? 8787 : Number(process.env.ORBIT_HTTP_PORT ?? 8788);

export default defineConfig({
  plugins: [react()],
  // Served by the ORBIT server under /r, so assets resolve from /assets.
  base: '/',
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    target: 'safari16',
    sourcemap: false,
  },
  resolve: {
    alias: {
      '@orbit/shared': resolve(__dirname, '../shared/src/index.ts'),
    },
  },
  server: {
    port: 5174,
    // The server's plain-HTTP port (8787 itself speaks TLS unless
    // ORBIT_NO_TLS=1). The server only accepts its own origins, so present one.
    proxy: {
      '/ws': { target: `ws://127.0.0.1:${serverPort}`, ws: true, headers: { origin: `http://localhost:${serverPort}` } },
      '/health': `http://127.0.0.1:${serverPort}`,
    },
  },
});
