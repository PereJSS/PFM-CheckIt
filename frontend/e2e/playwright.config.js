import { defineConfig, devices } from "@playwright/test";
import { fileURLToPath } from "node:url";
import { PYTHON } from "./python.js";

const FRONTEND = fileURLToPath(new URL("..", import.meta.url));

// Puertos propios: no chocan con el Django (8000) ni el Vite (5173, 4173) de desarrollo
const WEB_PORT = 4191;
const API_PORT = 8191;

export default defineConfig({
  testDir: ".",
  outputDir: "./.results",
  // Un solo Django con SQLite: los recorridos van de uno en uno
  workers: 1,
  forbidOnly: Boolean(process.env.CI),
  // Sin reintentos: un recorrido que falla a veces es un fallo que hay que entender
  retries: 0,
  timeout: 60_000,
  expect: { timeout: 15_000 },
  reporter: "list",
  use: {
    baseURL: `http://localhost:${WEB_PORT}`,
    locale: "es-ES",
    actionTimeout: 15_000,
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: [
    {
      command: `"${PYTHON}" -W ignore e2e/backend/server.py ${API_PORT}`,
      cwd: FRONTEND,
      url: `http://127.0.0.1:${API_PORT}/healthz`,
      reuseExistingServer: false,
      // El servidor borra su carpeta temporal al recibirla
      gracefulShutdown: { signal: "SIGTERM", timeout: 5_000 },
      timeout: 60_000,
    },
    {
      command: `npx vite build --config e2e/vite.config.js && npx vite preview --config e2e/vite.config.js --port ${WEB_PORT} --strictPort`,
      cwd: FRONTEND,
      env: { E2E_API_PORT: String(API_PORT), VITE_API_URL: "", VITE_SENTRY_DSN: "" },
      url: `http://localhost:${WEB_PORT}/login`,
      reuseExistingServer: false,
      timeout: 60_000,
    },
  ],
});
