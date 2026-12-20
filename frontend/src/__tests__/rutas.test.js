// @vitest-environment node
// Vercel solo responde con la aplicación en las rutas que existen: el resto recibe 404.html con
// un 404 de verdad. Una ruta nueva en App.jsx que falte en vercel.json daría 404 al recargarla.
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const leer = (ruta) => readFileSync(new URL(`../../${ruta}`, import.meta.url), "utf8");
const vercel = JSON.parse(leer("vercel.json"));
const rutas = [...leer("src/App.jsx").matchAll(/\bpath="([^"]+)"/g)].map((m) => m[1]);
const pantallas = rutas.filter((r) => r !== "/" && r !== "*");
const destino = (ruta) => vercel.rewrites.find((r) => r.source === ruta)?.destination;
const robots = (ruta) =>
  vercel.headers.find((h) => h.source === ruta)?.headers.find((h) => h.key === "X-Robots-Tag")?.value;

describe("rutas en Vercel", () => {
  it("cada pantalla de App.jsx tiene su regla, y no hay ninguna de más", () => {
    expect(pantallas.length).toBeGreaterThan(3);
    expect(vercel.rewrites.map((r) => r.source).sort()).toEqual(
      pantallas.flatMap((r) => [r, `${r}/`]).sort(),
    );
  });

  it("la verificación tiene su propio HTML y las demás usan el de la aplicación", () => {
    for (const ruta of pantallas) {
      const esperado = ruta === "/verificar" ? "/verificar.html" : "/index.html";
      expect(destino(ruta), ruta).toBe(esperado);
      expect(destino(`${ruta}/`), ruta).toBe(esperado);
    }
  });
});

describe("buscadores", () => {
  it("solo se indexa la página pública de verificación", () => {
    for (const ruta of ["/", ...pantallas.flatMap((r) => [r, `${r}/`])]) {
      expect(robots(ruta), ruta).toBe(ruta.startsWith("/verificar") ? undefined : "noindex");
    }
    expect(vercel.headers.find((h) => h.source === "/(.*)").headers.some((h) => h.key === "X-Robots-Tag")).toBe(false);
  });

  it("robots.txt no bloquea nada: un buscador bloqueado no llegaría a leer el noindex", () => {
    expect(leer("public/robots.txt")).not.toMatch(/^Disallow:\s*\S/m);
  });

  it("el sitemap solo lleva la verificación", () => {
    const urls = [...leer("public/sitemap.xml").matchAll(/<loc>([^<]+)<\/loc>/g)].map((m) => m[1]);
    expect(urls).toEqual(["https://pfm-check-it.vercel.app/verificar"]);
  });
});
