// @vitest-environment node
// Construye la app y revisa el service worker generado: solo la aplicación precargada,
// ninguna ruta de la API y ninguna estrategia de caché en tiempo de ejecución.
import { createHash } from "node:crypto";
import { existsSync, mkdtempSync, readFileSync, readdirSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { build } from "vite";
import { afterAll, beforeAll, describe, expect, it } from "vitest";

const raiz = fileURLToPath(new URL("../..", import.meta.url));
let salida;
let sw;

beforeAll(async () => {
  salida = mkdtempSync(join(tmpdir(), "checkit-pwa-"));
  await build({ root: raiz, logLevel: "silent", build: { outDir: salida, emptyOutDir: true } });
  // Sin espacios: el sw.js sale minificado o no según el modo en que se construya
  sw = readFileSync(join(salida, "sw.js"), "utf8").replace(/\s+/g, "");
}, 120_000);

afterAll(() => {
  if (salida) rmSync(salida, { recursive: true, force: true });
});

describe("service worker construido", () => {
  it("precarga solo archivos de la aplicación que existen", () => {
    const urls = [...sw.matchAll(/"?url"?:"([^"]+)"/g)].map((m) => m[1]);
    expect(urls).toContain("index.html");
    expect(urls.length).toBeGreaterThan(3);
    expect(new Set(urls).size).toBe(urls.length);
    for (const url of urls) {
      expect(url).not.toMatch(/api/i);
      expect(existsSync(join(salida, url))).toBe(true);
    }
  });

  // Un import normal de más volvería a meterlos en el arranque sin que nada fallara
  it.each([
    ["el panel de administrador", /^admin-.*\.js$/, "+ Nueva propiedad"],
    ["las trazas de Sentry", /^trazas-.*\.js$/, "auto.pageload.browser"],
  ])("%s va en un archivo aparte, que también se precarga", (_nombre, patron, marca) => {
    const archivos = readdirSync(join(salida, "assets"));
    const leer = (nombre) => readFileSync(join(salida, "assets", nombre), "utf8");
    const aparte = archivos.find((nombre) => patron.test(nombre));
    expect(leer(aparte)).toContain(marca);
    // Precargado: sin red, o tras un despliegue que borre el archivo antiguo, sigue estando
    expect(sw).toContain(`assets/${aparte}`);
    const html = readFileSync(join(salida, "index.html"), "utf8");
    const iniciales = [...html.matchAll(/assets\/([^"]+\.js)/g)].map((m) => m[1]);
    expect(iniciales.length).toBeGreaterThan(0);
    for (const nombre of iniciales) expect(leer(nombre)).not.toContain(marca);
  });

  it("no registra rutas de caché aparte de la navegación", () => {
    expect(sw).not.toMatch(/NetworkFirst|CacheFirst|StaleWhileRevalidate|NetworkOnly/);
    // La única ruta registrada es la de navegación, con /api fuera
    expect(sw.match(/registerRoute\(/g)).toHaveLength(1);
    expect(sw).toMatch(/NavigationRoute/);
    expect(sw).toContain("denylist:[/^\\/api(\\/|$)/]");
  });

  it("el primer service worker controla la pestaña y la versión nueva espera al botón", () => {
    expect(sw).toMatch(/clientsClaim\(\)/);
    expect(sw).toMatch(/cleanupOutdatedCaches\(\)/);
    // skipWaiting solo dentro del manejador del mensaje SKIP_WAITING que manda «Actualizar»
    const llamadas = sw.match(/skipWaiting\(\)/g) ?? [];
    expect(llamadas).toHaveLength(1);
    expect(sw).toMatch(/SKIP_WAITING[^}]*skipWaiting\(\)/);
  });

  it("el index.html cambia con las cabeceras de vercel.json", () => {
    // El service worker guarda index.html con sus cabeceras y solo lo vuelve a pedir si cambia
    // su contenido: sin esta huella, una app ya instalada seguiría con la CSP antigua
    const { headers } = JSON.parse(readFileSync(join(raiz, "vercel.json"), "utf8"));
    const huella = createHash("sha256").update(JSON.stringify(headers)).digest("hex").slice(0, 16);
    const html = readFileSync(join(salida, "index.html"), "utf8");
    expect(html).toContain(`<meta name="checkit-cabeceras" content="${huella}">`);
  });

  it("genera 404.html y verificar.html con la aplicación, fuera de la precarga", () => {
    const leer = (nombre) => readFileSync(join(salida, nombre), "utf8");
    const script = leer("index.html").match(/<script type="module"[^>]*>/)[0];
    for (const nombre of ["404.html", "verificar.html"]) {
      expect(leer(nombre)).toContain(script);
      expect(sw).not.toContain(nombre);
    }
    expect(leer("404.html")).toContain("<title>Página no encontrada · CheckIt</title>");
    const verificar = leer("verificar.html");
    expect(verificar).toContain("<title>Verificar una foto · CheckIt</title>");
    expect(verificar).toContain('<link rel="canonical" href="https://pfm-check-it.vercel.app/verificar"');
    const descripcion = (html) => html.match(/<meta name="description" content="([^"]+)"/)[1];
    expect(descripcion(verificar)).not.toBe(descripcion(leer("index.html")));
    expect(verificar).toContain(`<meta property="og:description" content="${descripcion(verificar)}"`);
  });

  it("la imagen al compartir existe y no se precarga en el móvil", () => {
    const html = readFileSync(join(salida, "index.html"), "utf8");
    const url = html.match(/<meta property="og:image" content="([^"]+)"/)[1];
    expect(url).toMatch(/^https:\/\//);
    expect(existsSync(join(salida, new URL(url).pathname))).toBe(true);
    expect(sw).not.toContain("compartir.jpg");
  });

  it("publica un manifiesto con iconos que existen", () => {
    const manifiesto = JSON.parse(readFileSync(join(salida, "manifest.webmanifest"), "utf8"));
    expect(manifiesto.name).toBe("CheckIt");
    for (const icono of manifiesto.icons) {
      expect(existsSync(join(salida, icono.src))).toBe(true);
    }
  });
});
