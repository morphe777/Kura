// Front d'administration de Kura (E77) : servi par le serveur Python sous /admin/, il n'appelle que
// l'API JSON /admin/api/v1. En dev, Vite relaie /admin/api vers le port admin (certificat auto-signé).
import { execFileSync } from 'node:child_process';
import react from '@vitejs/plugin-react';
import { defineConfig, type Plugin } from 'vite';

const adminUrl = process.env.KURA_ADMIN_URL ?? 'https://127.0.0.1:8444';

/** Commit court du build (E78) : KURA_COMMIT (image Docker, sans .git), sinon git local, sinon « dev ». */
function buildCommit(): string {
  const env = process.env.KURA_COMMIT?.trim();
  if (env) return env;
  try {
    return execFileSync('git', ['rev-parse', '--short', 'HEAD'], { encoding: 'utf8' }).trim() || 'dev';
  } catch {
    return 'dev';
  }
}

/** Écrit build.json à côté d'index.html : le serveur le lit pour le pied de page (version · commit). */
function buildInfo(): Plugin {
  return {
    name: 'kura-build-info',
    apply: 'build',
    generateBundle() {
      this.emitFile({
        type: 'asset',
        fileName: 'build.json',
        source: `${JSON.stringify({ commit: buildCommit() })}\n`,
      });
    },
  };
}

export default defineConfig({
  base: '/admin/',
  plugins: [react(), buildInfo()],
  server: {
    host: '127.0.0.1',
    port: 5174,
    strictPort: true,
    // Le CHANGELOG (fenêtre « Nouveautés », E78) est lu hors de web/.
    fs: { allow: ['.', '../CHANGELOG.md'] },
    proxy: { '/admin/api': { target: adminUrl, secure: false, changeOrigin: false } },
  },
  // assetsInlineLimit 0 : aucune ressource en data: (CSP img-src 'self').
  build: { outDir: '../src/kura/admin/web', sourcemap: false, emptyOutDir: true, assetsInlineLimit: 0 },
});
