import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { VitePWA } from "vite-plugin-pwa";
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

// La URL de la API está en VITE_API_URL y su origen, en la CSP: si no coinciden, el navegador
// bloquearía todas las peticiones. Mejor que falle el build que desplegar una app sin API
const apiEnLaCsp = {
  name: "checkit-api-en-la-csp",
  apply: "build",
  configResolved({ env }) {
    if (!/^https?:/.test(env.VITE_API_URL ?? "")) return;
    const { origin } = new URL(env.VITE_API_URL);
    const csp = globales.find((h) => h.key === "Content-Security-Policy").value;
    const conexiones = csp.split(";").find((d) => d.trim().startsWith("connect-src "));
    if (!conexiones?.trim().split(/\s+/).includes(origin)) {
      throw new Error(`VITE_API_URL apunta a ${origin}, que no está en connect-src (vercel.json)`);
    }
  },
};

export default defineConfig({
  plugins: [react(), tailwindcss(), huellaCabeceras, apiEnLaCsp, VitePWA(opcionesPWA)],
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
