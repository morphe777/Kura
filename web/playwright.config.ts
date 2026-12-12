// Parcours e2e du front (E77) contre un vrai `kura serve` sur un vault de fixture (tests/e2e_server.py).
import { defineConfig } from '@playwright/test';

const ADMIN_PORT = 18444;
const MCP_PORT = 18443;

export default defineConfig({
  testDir: './e2e',
  fullyParallel: false,
  workers: 1, // un seul serveur, un seul état : les parcours s'enchaînent
  timeout: 30_000,
  reporter: [['list']],
  use: {
    baseURL: `https://127.0.0.1:${ADMIN_PORT}`,
    ignoreHTTPSErrors: true, // certificat auto-signé de Kura
    locale: 'fr-FR',
    timezoneId: 'Europe/Paris',
    launchOptions: process.env.KURA_E2E_CHROMIUM ? { executablePath: process.env.KURA_E2E_CHROMIUM } : {},
  },
  webServer: {
    command: `cd .. && uv run python -m tests.e2e_server ${process.env.KURA_E2E_DIR ?? '/tmp/kura-e2e'} ${MCP_PORT} ${ADMIN_PORT}`,
    url: `https://127.0.0.1:${ADMIN_PORT}/healthz`,
    ignoreHTTPSErrors: true,
    reuseExistingServer: false,
    timeout: 60_000,
  },
});
