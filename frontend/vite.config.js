import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { VitePWA } from "vite-plugin-pwa";
import { paginasEstaticas } from "./paginas.config.js";
import { opcionesPWA } from "./pwa.config.js";

const { headers } = JSON.parse(readFileSync(new URL("./vercel.json", import.meta.url), "utf8"));
const globales = headers.find((h) => h.source === "/(.*)").headers;

// El service worker guarda index.html con sus cabeceras y solo lo vuelve a pedir si cambia su
// contenido. Con esta huella, cambiar vercel.json llega también a las apps ya instaladas
const huellaCabeceras = {
  name: "checkit-huella-cabeceras",
  transformIndexHtml: () => [
    {
      tag: "meta",
      attrs: {
        name: "checkit-cabeceras",
        content: createHash("sha256").update(JSON.stringify(headers)).digest("hex").slice(0, 16),
      },
      injectTo: "head",
    },
  ],
};

// La URL de la API (VITE_API_URL) y la de Sentry (VITE_SENTRY_DSN) tienen que estar en el
// connect-src de la CSP: si no, el navegador bloquearía todas las peticiones a la API o todos
// los avisos de error. Mejor que falle el build que desplegar una app sin API o sin avisos
const conexionesEnLaCsp = {
  name: "checkit-conexiones-en-la-csp",
  apply: "build",
  configResolved({ env }) {
    const csp = globales.find((h) => h.key === "Content-Security-Policy").value;
    const permitidos = csp.split(";").find((d) => d.trim().startsWith("connect-src "))?.trim().split(/\s+/) ?? [];
    for (const variable of ["VITE_API_URL", "VITE_SENTRY_DSN"]) {
      if (!/^https?:/.test(env[variable] ?? "")) continue;
      const { origin } = new URL(env[variable]);
      if (!permitidos.includes(origin)) {
        throw new Error(`${variable} apunta a ${origin}, que no está en connect-src (vercel.json)`);
      }
    }
  },
};

export default defineConfig({
  plugins: [react(), tailwindcss(), huellaCabeceras, conexionesEnLaCsp, paginasEstaticas, VitePWA(opcionesPWA)],
  // Quita del código los mensajes de depuración de Sentry (opción oficial del SDK)
  define: { __SENTRY_DEBUG__: "false" },
  // Las pruebas de e2e/ son de Playwright (npm run test:e2e)
  test: { exclude: ["**/node_modules/**", "e2e/**"] },
  // `vite preview` responde con las cabeceras de producción: así la CSP se prueba en local
  preview: { headers: Object.fromEntries(globales.map((h) => [h.key, h.value])) },
  server: {
    proxy: {
      "/api": {
        target: "http://localhost:8000",
        changeOrigin: true,
      },
    },
  },
});
