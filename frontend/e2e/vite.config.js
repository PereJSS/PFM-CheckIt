// La app compilada como en producción, con sus cabeceras y su CSP, contra el Django de prueba
import { fileURLToPath } from "node:url";
import { mergeConfig } from "vite";
import base from "../vite.config.js";

export default mergeConfig(base, {
  root: fileURLToPath(new URL("..", import.meta.url)),
  build: { outDir: "e2e/.dist", emptyOutDir: true },
  server: { proxy: { "/api": { target: `http://127.0.0.1:${process.env.E2E_API_PORT}` } } },
});
