import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const sentry = vi.hoisted(() => ({
  init: vi.fn(),
  browserTracingIntegration: vi.fn(() => ({ name: "BrowserTracing" })),
  reactErrorHandler: vi.fn((alAtrapar) => (error, info) => alAtrapar?.(error, info)),
  captureMessage: vi.fn(),
  makeFetchTransport: vi.fn(),
  transporteSinRed: vi.fn(),
  makeBrowserOfflineTransport: vi.fn(),
  addIntegration: vi.fn(),
}));
sentry.makeBrowserOfflineTransport.mockImplementation(() => sentry.transporteSinRed);
vi.mock("@sentry/react", () => sentry);

import {
  avisarFallo,
  cargarTrazas,
  cargarTrazasTrasElArranque,
  ESPERA_TRAZAS_MS,
  guardarSinRed,
  iniciarSentry,
  manejadoresDeErrores,
  sinDatosPrivados,
  spanSinDatos,
} from "../observabilidad.js";

const DSN = "https://clave@o1.ingest.de.sentry.io/1";

describe("iniciarSentry", () => {
  beforeEach(() => sentry.init.mockClear());

  it("sin DSN no se activa", () => {
    expect(iniciarSentry({ dsn: "" })).toBe(false);
    expect(iniciarSentry({})).toBe(false);
    expect(sentry.init).not.toHaveBeenCalled();
  });

  it("con DSN: sin datos personales, sin grabar la pantalla y trazas al 10 %", () => {
    expect(iniciarSentry({ dsn: DSN, entorno: "production", version: "abc123" })).toBe(true);
    const opciones = sentry.init.mock.calls[0][0];
    expect(opciones).toMatchObject({
      dsn: DSN,
      environment: "production",
      release: "abc123",
      tracesSampleRate: 0.1,
      // Sin cabeceras de traza hacia la API: no cambia el CORS del backend
      tracePropagationTargets: [],
    });
    // En la v11 sendDefaultPii ya no cuenta: por defecto se enviaría la IP, las cabeceras…
    expect(opciones).not.toHaveProperty("sendDefaultPii");
    expect(opciones.dataCollection).toEqual({
      userInfo: false,
      cookies: false,
      httpHeaders: false,
      httpBodies: [],
      urlQueryParams: false,
      graphQL: { document: false, variables: false },
      genAI: { inputs: false, outputs: false },
      mcp: { inputs: false, outputs: false },
      databaseQueryData: false,
      queues: false,
      stackFrameVariables: false,
    });
    // Ninguna integración añadida al arrancar: las trazas llegan después (cargarTrazas) y
    // Session Replay, que grabaría las fotos de las inspecciones, nunca
    expect(opciones).not.toHaveProperty("integrations");
    expect(opciones.replaysSessionSampleRate ?? 0).toBe(0);
    expect(opciones.beforeSend).toBe(sinDatosPrivados);
    // En la v11 las trazas van como spans sueltos: beforeSendTransaction ya no se aplica
    expect(opciones.beforeSendSpan).toBe(spanSinDatos);
    expect(opciones).not.toHaveProperty("beforeSendTransaction");
    expect(opciones.beforeBreadcrumb).toBeTypeOf("function");
  });

  it("sin red guarda los errores en el móvil y los envía al volver o al abrir la app", () => {
    iniciarSentry({ dsn: DSN });
    const opciones = sentry.init.mock.calls[0][0];
    expect(sentry.makeBrowserOfflineTransport).toHaveBeenCalledWith(sentry.makeFetchTransport);
    expect(opciones.transport).toBe(sentry.transporteSinRed);
    expect(opciones.transportOptions).toEqual({ shouldStore: guardarSinRed, flushAtStartup: true, maxQueueSize: 30 });
  });

  it("si Sentry falla al iniciar, la app sigue", () => {
    sentry.init.mockImplementationOnce(() => {
      throw new TypeError("opción desconocida");
    });
    const consola = vi.spyOn(console, "error").mockImplementation(() => {});
    expect(iniciarSentry({ dsn: DSN })).toBe(false);
    expect(consola).toHaveBeenCalledOnce();
    consola.mockRestore();
  });
});

describe("spanSinDatos ante un fallo", () => {
  it("si no puede limpiar el span, lo vacía: el SDK lo enviaría tal cual", () => {
    const attributes = {
      get "url.full"() {
        throw new Error("ilegible");
      },
      "user.email": "a@b.c",
    };
    expect(spanSinDatos({ name: "/x?token=secreto", attributes })).toEqual({ name: "span sin limpiar", attributes: {} });
  });
});

describe("cargarTrazas", () => {
  beforeEach(() => sentry.addIntegration.mockReset());

  it("añade solo las trazas del navegador", async () => {
    await cargarTrazas();
    expect(sentry.addIntegration.mock.calls.map(([i]) => i.name)).toEqual(["BrowserTracing"]);
  });

  it("si fallan, la app y los avisos de error siguen", async () => {
    sentry.addIntegration.mockImplementationOnce(() => {
      throw new Error("sin red");
    });
    const consola = vi.spyOn(console, "warn").mockImplementation(() => {});
    sentry.captureMessage.mockClear();
    vi.stubGlobal("navigator", { onLine: true });
    await expect(cargarTrazas()).resolves.toBeUndefined();
    expect(consola).toHaveBeenCalledOnce();
    expect(sentry.captureMessage).toHaveBeenCalledOnce();
    // Sin red es lo normal: no avisa
    sentry.addIntegration.mockImplementationOnce(() => {
      throw new Error("sin red");
    });
    vi.stubGlobal("navigator", { onLine: false });
    await cargarTrazas();
    expect(sentry.captureMessage).toHaveBeenCalledOnce();
    vi.unstubAllGlobals();
    consola.mockRestore();
  });
});

describe("cargarTrazasTrasElArranque", () => {
  beforeEach(() => {
    sentry.addIntegration.mockReset();
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it.each(["loading", "complete"])("con la página en «%s», espera a la carga y al margen", async (readyState) => {
    const ventana = new EventTarget();
    vi.stubGlobal("window", ventana);
    vi.stubGlobal("document", { readyState });
    cargarTrazasTrasElArranque();
    if (readyState === "loading") {
      await vi.advanceTimersByTimeAsync(ESPERA_TRAZAS_MS * 2);
      expect(sentry.addIntegration).not.toHaveBeenCalled();
      ventana.dispatchEvent(new Event("load"));
    }
    await vi.advanceTimersByTimeAsync(ESPERA_TRAZAS_MS - 1);
    expect(sentry.addIntegration).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    vi.useRealTimers();
    await vi.waitFor(() => expect(sentry.addIntegration).toHaveBeenCalledOnce());
  });
});

describe("manejadoresDeErrores", () => {
  it("sin Sentry, React conserva los suyos (los errores salen en la consola)", () => {
    expect(manejadoresDeErrores(false)).toEqual({});
  });

  it("con Sentry, los tres van a Sentry y también a la consola", () => {
    const manejadores = manejadoresDeErrores(true);
    expect(Object.keys(manejadores).sort()).toEqual(["onCaughtError", "onRecoverableError", "onUncaughtError"]);
    const consola = vi.spyOn(console, "error").mockImplementation(() => {});
    const error = new Error("x");
    manejadores.onUncaughtError(error, { componentStack: "en <App>" });
    expect(consola).toHaveBeenCalledWith(error, "en <App>");
    consola.mockRestore();
  });
});

describe("sinDatosPrivados", () => {
  it("quita usuario, cookies, cabeceras y cuerpo, y los parámetros de las URL", () => {
    const evento = sinDatosPrivados({
      user: { email: "a@b.c", ip_address: "203.0.113.7" },
      request: {
        url: "https://app.example/operario?token=secreto#x",
        headers: { "User-Agent": "x", Authorization: "Bearer s" },
        cookies: { a: "b" },
        data: { descripcion: "privada" },
        query_string: "token=secreto",
      },
    });
    // ip_address null: el SDK no deduce la IP del navegador
    expect(evento.user).toEqual({ ip_address: null });
    expect(evento.request).toEqual({ url: "https://app.example/operario" });
  });

  it("deja pasar un evento sin petición", () => {
    expect(sinDatosPrivados({ message: "hola" })).toEqual({ message: "hola", user: { ip_address: null } });
  });
});

describe("migas", () => {
  beforeEach(() => sentry.init.mockClear());

  it("sin los textos de la consola y sin parámetros en las URL de las peticiones", () => {
    iniciarSentry({ dsn: DSN });
    const { beforeBreadcrumb } = sentry.init.mock.calls[0][0];
    expect(beforeBreadcrumb({ category: "console", message: "dato privado" })).toBeNull();
    expect(
      beforeBreadcrumb({ category: "fetch", data: { url: "https://api.example/x?clave=secreta", method: "GET" } }),
    ).toEqual({ category: "fetch", data: { url: "https://api.example/x", method: "GET" } });
    expect(beforeBreadcrumb({ category: "navigation", data: { from: "/a?x=1", to: "/b?y=2" } })).toEqual({
      category: "navigation",
      data: { from: "/a", to: "/b" },
    });
    expect(beforeBreadcrumb({ category: "ui.click", message: "button" })).toEqual({
      category: "ui.click",
      message: "button",
    });
  });
});

describe("spanSinDatos", () => {
  it("quita los parámetros de las URL, las consultas y los datos del usuario", () => {
    const span = spanSinDatos({
      name: "GET https://api.example/inspecciones/?estado=x&clave=secreta",
      attributes: {
        "url.full": "https://api.example/inspecciones/?clave=secreta",
        "http.url": "https://api.example/inspecciones/?clave=secreta",
        "url.query": "?clave=secreta",
        "http.query": "clave=secreta",
        "sentry.origin": "auto.http.browser",
        "user.email": "a@b.c",
        "client.address": "203.0.113.7",
        "http.response.status_code": 200,
      },
    });
    expect(span).toEqual({
      name: "GET https://api.example/inspecciones/",
      attributes: {
        "url.full": "https://api.example/inspecciones/",
        "http.url": "https://api.example/inspecciones/",
        "sentry.origin": "auto.http.browser",
        "http.response.status_code": 200,
      },
    });
  });

  it("también con los atributos en forma { value, unit }", () => {
    const span = spanSinDatos({
      name: "GET /inspecciones",
      attributes: { "url.full": { value: "https://api.example/x?clave=secreta" }, "url.query": { value: "?a" } },
    });
    expect(span.attributes).toEqual({ "url.full": { value: "https://api.example/x" } });
  });
});

describe("avisarFallo", () => {
  it("envía un aviso con el mensaje fijo y las etiquetas", () => {
    avisarFallo("Worker de fotos: falló", { tipo: "RangeError" });
    expect(sentry.captureMessage).toHaveBeenCalledWith("Worker de fotos: falló", {
      level: "warning",
      tags: { tipo: "RangeError" },
    });
  });

  it("si Sentry falla al avisar, quien llama sigue", () => {
    sentry.captureMessage.mockImplementationOnce(() => {
      throw new Error("sdk roto");
    });
    const aviso = vi.spyOn(console, "warn").mockImplementation(() => {});
    expect(() => avisarFallo("Worker de fotos: falló")).not.toThrow();
    aviso.mockRestore();
  });
});

describe("guardarSinRed", () => {
  // Como los arma el SDK, con el evento ya pasado por beforeSend
  const limpio = () => sinDatosPrivados({ message: "Fallo del worker de fotos", level: "warning" });
  const sobre = (...tipos) => [{ event_id: "x", sent_at: "2026-12-07T12:00:00Z" }, tipos.map((type) => [{ type }, limpio()])];

  it("guarda los errores y los avisos", () => {
    expect(guardarSinRed(sobre("event"))).toBe(true);
    expect(guardarSinRed(sobre("event", "attachment"))).toBe(true);
    expect(guardarSinRed(sobre("transaction", "event"))).toBe(true);
  });

  it("no guarda un evento que no pasó por beforeSend (errores internos del SDK)", () => {
    const sinLimpiar = [{ event_id: "x" }, [[{ type: "event" }, { message: "x", user: { ip_address: "203.0.113.7" } }]]];
    expect(guardarSinRed(sinLimpiar)).toBe(false);
    expect(guardarSinRed([{ event_id: "x" }, [[{ type: "event" }, { message: "x" }]]])).toBe(false);
  });

  it("no guarda las trazas ni las sesiones: llenarían las 30 plazas y echarían a los errores", () => {
    expect(guardarSinRed(sobre("transaction"))).toBe(false);
    expect(guardarSinRed(sobre("span"))).toBe(false);
    expect(guardarSinRed(sobre("session"))).toBe(false);
  });

  it("con un sobre raro no guarda ni lanza", () => {
    for (const raro of [undefined, null, [], [{}], [{}, "x"], [{}, []], [{}, [null]], [{}, [[null]]]]) {
      expect(guardarSinRed(raro)).toBe(false);
    }
  });
});
