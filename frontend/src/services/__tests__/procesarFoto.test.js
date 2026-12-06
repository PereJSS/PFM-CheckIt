import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// Huella y miniatura de cada foto: en un Web Worker si el navegador puede (la interfaz
// no se congela en una ráfaga) y, si no, en el hilo principal. La huella es siempre la
// del archivo original, que es lo que se sube y se sella.

vi.mock("../../utils/hash", () => ({ calculateSHA256: vi.fn().mockResolvedValue("h".repeat(64)) }));
vi.mock("../../utils/miniatura", () => ({ crearMiniatura: vi.fn() }));
// El hilo principal sortea los fallos del worker: sin este aviso no se verían en Sentry
vi.mock("../../observabilidad", () => ({ avisarFallo: vi.fn() }));

const { calculateSHA256 } = await import("../../utils/hash");
const { crearMiniatura } = await import("../../utils/miniatura");
const { avisarFallo } = await import("../../observabilidad");
const { procesarFoto, _reiniciarParaTests, ESPERA_WORKER_MS } = await import("../procesarFoto");

const MINI = new Blob(["mini"], { type: "image/jpeg" });
const foto = () => new File(["original"], "f.jpg", { type: "image/jpeg" });

// Worker falso: contesta como el de verdad o falla según el modo
let modo = "ok";
const creados = [];
const pendientesManual = [];
class WorkerFalso {
  constructor(url, opciones) {
    this.url = String(url);
    this.opciones = opciones;
    this.mensajes = [];
    this.terminado = false;
    creados.push(this);
  }
  postMessage(datos) {
    this.mensajes.push(datos);
    queueMicrotask(() => {
      if (modo === "ok") this.onmessage?.({ data: { id: datos.id, hash: "w".repeat(64), miniatura: MINI } });
      else if (modo === "error-tarea") this.onmessage?.({ data: { id: datos.id, error: "sin memoria", tipo: "RangeError" } });
      else if (modo === "caido") this.onerror?.(new Event("error"));
      else if (modo === "ilegible") this.onmessageerror?.(new Event("messageerror"));
      else if (modo === "manual") pendientesManual.push(() => this.onmessage?.({ data: { id: datos.id, hash: "w".repeat(64), miniatura: MINI } }));
      // modo "mudo": no contesta nunca
    });
  }
  terminate() {
    this.terminado = true;
  }
}

beforeEach(() => {
  modo = "ok";
  creados.length = 0;
  pendientesManual.length = 0;
  vi.spyOn(console, "warn").mockImplementation(() => {});
  vi.clearAllMocks();
  crearMiniatura.mockResolvedValue(MINI);
  _reiniciarParaTests();
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("con Web Worker y OffscreenCanvas", () => {
  beforeEach(() => {
    vi.stubGlobal("Worker", WorkerFalso);
    vi.stubGlobal("OffscreenCanvas", class {});
  });

  it("lo hace en el worker, como módulo, y no en el hilo principal", async () => {
    const r = await procesarFoto(foto());
    expect(r).toEqual({ hash: "w".repeat(64), miniatura: MINI });
    expect(creados).toHaveLength(1);
    expect(creados[0].opciones).toEqual({ type: "module" });
    expect(calculateSHA256).not.toHaveBeenCalled();
    expect(avisarFallo).not.toHaveBeenCalled();
  });

  it("reutiliza un solo worker para todas las fotos", async () => {
    await Promise.all([procesarFoto(foto()), procesarFoto(foto()), procesarFoto(foto())]);
    expect(creados).toHaveLength(1);
    const ids = creados[0].mensajes.map((m) => m.id);
    expect(new Set(ids).size).toBe(3);
  });

  it("si el worker no puede con una foto, la hace en el hilo principal", async () => {
    modo = "error-tarea";
    const r = await procesarFoto(foto());
    expect(r).toEqual({ hash: "h".repeat(64), miniatura: MINI });
    // Solo el tipo del error: su texto puede llevar cualquier cosa
    expect(avisarFallo).toHaveBeenCalledExactlyOnceWith("Worker de fotos: no pudo con una foto", { tipo: "RangeError" });
    expect(JSON.stringify(avisarFallo.mock.calls)).not.toContain("sin memoria");
  });

  it("si el worker se cae, lo descarta y sigue en el hilo principal", async () => {
    modo = "caido";
    const r = await procesarFoto(foto());
    expect(r.hash).toBe("h".repeat(64));
    expect(creados[0].terminado).toBe(true);
    modo = "ok";
    await procesarFoto(foto());
    expect(creados).toHaveLength(1); // no se vuelve a crear
    expect(avisarFallo).toHaveBeenCalledExactlyOnceWith("Worker de fotos: falló", {});
  });
});

describe("ráfagas y workers que fallan", () => {
  beforeEach(() => {
    vi.stubGlobal("Worker", WorkerFalso);
    vi.stubGlobal("OffscreenCanvas", class {});
  });

  it("procesa las fotos de una en una: con 8 MB por foto, la memoria del móvil importa", async () => {
    modo = "manual";
    const a = procesarFoto(foto());
    const b = procesarFoto(foto());
    const c = procesarFoto(foto());
    await vi.waitFor(() => expect(creados[0]?.mensajes).toHaveLength(1));
    await new Promise((r) => setTimeout(r, 10));
    expect(creados[0].mensajes).toHaveLength(1); // la segunda espera a la primera
    pendientesManual.shift()();
    await a;
    await vi.waitFor(() => expect(creados[0].mensajes).toHaveLength(2));
    pendientesManual.shift()();
    await b;
    await vi.waitFor(() => expect(pendientesManual).toHaveLength(1));
    pendientesManual.shift()();
    expect((await c).hash).toBe("w".repeat(64));
  });

  it("un fallo no para las siguientes", async () => {
    calculateSHA256.mockRejectedValueOnce(new Error("sin crypto"));
    vi.stubGlobal("Worker", undefined);
    await expect(procesarFoto(foto())).rejects.toThrow();
    expect((await procesarFoto(foto())).hash).toBe("h".repeat(64));
  });

  it("si el worker no contesta a tiempo, lo descarta y lo hace en el hilo principal", async () => {
    vi.useFakeTimers();
    modo = "mudo";
    const r = procesarFoto(foto());
    await vi.advanceTimersByTimeAsync(ESPERA_WORKER_MS + 1);
    expect((await r).hash).toBe("h".repeat(64));
    expect(creados[0].terminado).toBe(true);
    expect(avisarFallo).toHaveBeenCalledExactlyOnceWith("Worker de fotos: no contestó a tiempo", {});
  });

  it("en una ráfaga con el mismo fallo, avisa a Sentry una sola vez", async () => {
    modo = "error-tarea";
    await Promise.all([procesarFoto(foto()), procesarFoto(foto()), procesarFoto(foto())]);
    expect(avisarFallo).toHaveBeenCalledOnce();
  });

  it("si el worker se cae con varias fotos esperando, avisa una sola vez", async () => {
    modo = "caido";
    const hashes = await Promise.all([procesarFoto(foto()), procesarFoto(foto()), procesarFoto(foto())]);
    expect(hashes.map((r) => r.hash)).toEqual(["h".repeat(64), "h".repeat(64), "h".repeat(64)]);
    expect(avisarFallo).toHaveBeenCalledExactlyOnceWith("Worker de fotos: falló", {});
  });

  it("si no se puede crear el worker, avisa y lo hace en el hilo principal", async () => {
    vi.stubGlobal(
      "Worker",
      class {
        constructor() {
          throw new DOMException("bloqueado por la CSP", "SecurityError");
        }
      },
    );
    expect((await procesarFoto(foto())).hash).toBe("h".repeat(64));
    expect(avisarFallo).toHaveBeenCalledExactlyOnceWith("Worker de fotos: no se pudo crear", { tipo: "SecurityError" });
  });

  it("una etiqueta tipo rara no llega a Sentry", async () => {
    modo = "error-tarea";
    WorkerFalso.prototype._post = WorkerFalso.prototype.postMessage;
    WorkerFalso.prototype.postMessage = function (datos) {
      queueMicrotask(() => this.onmessage?.({ data: { id: datos.id, error: "x", tipo: "foto de la calle Mayor 3" } }));
    };
    try {
      await procesarFoto(foto());
      expect(avisarFallo).toHaveBeenCalledExactlyOnceWith("Worker de fotos: no pudo con una foto", {});
    } finally {
      WorkerFalso.prototype.postMessage = WorkerFalso.prototype._post;
    }
  });

  it("un mensaje ilegible del worker cae al hilo principal", async () => {
    modo = "ilegible";
    expect((await procesarFoto(foto())).hash).toBe("h".repeat(64));
    expect(avisarFallo).toHaveBeenCalledExactlyOnceWith("Worker de fotos: envió un mensaje ilegible", {});
  });

  it("si no se puede enviar la foto al worker, la hace en el hilo principal", async () => {
    WorkerFalso.prototype._post = WorkerFalso.prototype.postMessage;
    WorkerFalso.prototype.postMessage = () => {
      throw new DOMException("no se pudo clonar f.jpg", "DataCloneError");
    };
    try {
      expect((await procesarFoto(foto())).hash).toBe("h".repeat(64));
      expect(avisarFallo).toHaveBeenCalledExactlyOnceWith("Worker de fotos: no se pudo enviar la foto", {
        tipo: "DataCloneError",
      });
      expect(JSON.stringify(avisarFallo.mock.calls)).not.toContain("f.jpg");
    } finally {
      WorkerFalso.prototype.postMessage = WorkerFalso.prototype._post;
    }
  });
});

describe("sin Web Worker utilizable", () => {
  it("sin OffscreenCanvas lo hace en el hilo principal", async () => {
    vi.stubGlobal("Worker", WorkerFalso);
    vi.stubGlobal("OffscreenCanvas", undefined);
    const r = await procesarFoto(foto());
    expect(creados).toHaveLength(0);
    expect(r).toEqual({ hash: "h".repeat(64), miniatura: MINI });
  });

  it("si no se puede hacer la miniatura, la foto sigue adelante sin ella", async () => {
    vi.stubGlobal("Worker", undefined);
    crearMiniatura.mockRejectedValue(new Error("formato no soportado"));
    const r = await procesarFoto(foto());
    expect(r).toEqual({ hash: "h".repeat(64), miniatura: null });
  });

  it("si falla la huella, falla: sin huella no se puede guardar", async () => {
    vi.stubGlobal("Worker", undefined);
    calculateSHA256.mockRejectedValueOnce(new Error("sin crypto"));
    await expect(procesarFoto(foto())).rejects.toThrow("sin crypto");
  });
});
