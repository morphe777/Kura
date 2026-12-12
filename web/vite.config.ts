// Front d'administration de Kura (E77) : servi par le serveur Python sous /admin/, il n'appelle que
// l'API JSON /admin/api/v1. En dev, Vite relaie /admin/api vers le port admin (certificat auto-signé).
import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

const adminUrl = process.env.KURA_ADMIN_URL ?? 'https://127.0.0.1:8444';

export default defineConfig({
  base: '/admin/',
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    port: 5174,
    strictPort: true,
    proxy: { '/admin/api': { target: adminUrl, secure: false, changeOrigin: false } },
  },
  // assetsInlineLimit 0 : aucune ressource en data: (CSP img-src 'self').
  build: { outDir: '../src/kura/admin/web', sourcemap: false, emptyOutDir: true, assetsInlineLimit: 0 },
});
