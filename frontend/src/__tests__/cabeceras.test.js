// @vitest-environment node
// Cabeceras de seguridad que Vercel pone a toda la aplicación (B5).
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { resolveConfig } from "vite";
import { afterEach, describe, expect, it, vi } from "vitest";

const vercel = JSON.parse(readFileSync(new URL("../../vercel.json", import.meta.url), "utf8"));
const globales = vercel.headers.find((h) => h.source === "/(.*)")?.headers ?? [];
const cabecera = (clave) => globales.find((h) => h.key === clave)?.value;

const csp = Object.fromEntries(
  (cabecera("Content-Security-Policy") ?? "")
    .split(";")
    .map((d) => d.trim().split(/\s+/))
    .filter(([nombre]) => nombre)
    .map(([nombre, ...fuentes]) => [nombre, fuentes]),
);

describe("Content-Security-Policy", () => {
  it("por defecto y para scripts, estilos y workers solo admite la propia aplicación", () => {
    for (const directiva of ["default-src", "script-src", "style-src", "worker-src"]) {
      expect(csp[directiva], directiva).toEqual(["'self'"]);
    }
  });

  it("solo conecta con la propia aplicación, la API de producción y Sentry (región UE)", () => {
    expect(csp["connect-src"]).toEqual([
      "'self'",
      "https://pfm-checkit.onrender.com",
      "https://o4512549422497792.ingest.de.sentry.io",
    ]);
  });

  it("admite las miniaturas locales, que son blob:, y ninguna imagen de terceros", () => {
    expect([...csp["img-src"]].sort()).toEqual(["'self'", "blob:", "data:"]);
  });

  it("impide incrustar la app, cambiar la base, cargar plugins y enviar formularios fuera", () => {
    expect(csp["frame-ancestors"]).toEqual(["'none'"]);
    expect(csp["base-uri"]).toEqual(["'none'"]);
    expect(csp["object-src"]).toEqual(["'none'"]);
    expect(csp["form-action"]).toEqual(["'self'"]);
  });

  it("no abre ninguna puerta genérica", () => {
    expect(cabecera("Content-Security-Policy")).not.toMatch(/unsafe-|\*|https?:(\s|;|$)/);
  });
});

describe("resto de cabeceras", () => {
  it("no da a terceros la ruta visitada, ni deja adivinar tipos ni incrustar la app", () => {
    expect(cabecera("Referrer-Policy")).toBe("strict-origin");
    expect(cabecera("X-Content-Type-Options")).toBe("nosniff");
    expect(cabecera("X-Frame-Options")).toBe("DENY");
  });

  it("reserva la cámara y el portapapeles a la app y apaga lo que no usa", () => {
    const permisos = cabecera("Permissions-Policy").split(/,\s*/);
    expect(permisos).toEqual(
      expect.arrayContaining([
        "camera=(self)",
        "clipboard-write=(self)",
        "microphone=()",
        "geolocation=()",
      ]),
    );
  });
});

describe("build con VITE_API_URL", () => {
  const raiz = fileURLToPath(new URL("../..", import.meta.url));
  const configurar = (url) => {
    vi.stubEnv("VITE_API_URL", url);
    return resolveConfig({ root: raiz, logLevel: "silent" }, "build");
  };
  afterEach(() => vi.unstubAllEnvs());

  it("falla si la CSP no deja conectar con esa API", async () => {
    await expect(configurar("https://api.otro-dominio.es/api/v1")).rejects.toThrow(/connect-src/);
  });

  it("admite la API de producción y una ruta relativa", async () => {
    await expect(configurar("https://pfm-checkit.onrender.com/api/v1")).resolves.toBeTruthy();
    await expect(configurar("/api/v1")).resolves.toBeTruthy();
  });
});

describe("build con VITE_SENTRY_DSN", () => {
  const raiz = fileURLToPath(new URL("../..", import.meta.url));
  const configurar = (dsn) => {
    vi.stubEnv("VITE_SENTRY_DSN", dsn);
    return resolveConfig({ root: raiz, logLevel: "silent" }, "build");
  };
  afterEach(() => vi.unstubAllEnvs());

  it("falla si la CSP no deja enviar los errores a ese Sentry", async () => {
    await expect(configurar("https://clave@o1.ingest.us.sentry.io/1")).rejects.toThrow(/VITE_SENTRY_DSN.*connect-src/);
  });

  it("admite el Sentry de la CSP y un build sin DSN", async () => {
    await expect(
      configurar("https://clave-publica@o4512549422497792.ingest.de.sentry.io/1"),
    ).resolves.toBeTruthy();
    await expect(configurar("")).resolves.toBeTruthy();
  });
});
