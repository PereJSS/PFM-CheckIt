import { beforeEach, describe, expect, it, vi } from "vitest";

// Cola de fotos (PWA, sesión 3): toda foto pasa por la cola local y la sube en segundo
// plano un subidor de una en una. La interfaz sigue el estado de cada foto.

// IndexedDB en memoria: evidencias con id autoincremental y marcas con clave compuesta
const stores = new Map();
let siguienteId = 1;
const deStore = (nombre) => {
  if (!stores.has(nombre)) stores.set(nombre, new Map());
  return stores.get(nombre);
};
const claveDe = (store, valor) =>
  store === "marcas" ? `${valor.inspectionId}:${valor.puntoId}` : valor.id;
const k = (clave) => (Array.isArray(clave) ? clave.join(":") : clave);
const operaciones = (store) => ({
  put: async (valor) => {
    deStore(store).set(claveDe(store, valor), { ...valor });
  },
  get: async (clave) => {
    const v = deStore(store).get(k(clave));
    return v ? { ...v } : undefined;
  },
  getAll: async () => [...deStore(store).values()].map((v) => ({ ...v })),
  delete: async (clave) => {
    deStore(store).delete(k(clave));
  },
});
vi.mock("idb", () => ({
  openDB: () =>
    Promise.resolve({
      add: async (store, valor) => {
        const id = siguienteId++;
        deStore(store).set(id, { ...valor, id });
        return id;
      },
      put: (store, v) => operaciones(store).put(v),
      get: (store, c) => operaciones(store).get(c),
      getAll: (store) => operaciones(store).getAll(),
      delete: (store, c) => operaciones(store).delete(c),
      transaction: (store) => ({ store: operaciones(store), done: Promise.resolve() }),
    }),
}));

// Usuario de la sesión de la pestaña
let usuarioActual = 5;
vi.mock("../authStorage", () => ({ getUsuarioIdGuardado: () => usuarioActual }));

const {
  getFotosLocales,
  reintentarEvidencia,
  removeOfflineEvidence,
  saveEvidenceOffline,
  suscribirColaFotos,
  syncPendingEvidences,
} = await import("../offline");

const MINI = new Blob(["mini"], { type: "image/jpeg" });
const rechazo = (status, error) => Object.assign(new Error(`HTTP ${status}`), { response: { status, data: { error } } });

let eventos;
let baja;
beforeEach(() => {
  stores.clear();
  siguienteId = 1;
  usuarioActual = 5;
  eventos = [];
  baja?.();
  baja = suscribirColaFotos((e) => eventos.push(e));
});

describe("guardar en la cola", () => {
  it("devuelve el id y guarda la miniatura con la foto", async () => {
    const id = await saveEvidenceOffline({ inspectionId: 1, room: "Cocina", miniatura: MINI });
    expect(id).toBe(1);
    expect(deStore("evidences").get(1).miniatura).toBe(MINI);
  });

  it("avisa de que hay una foto nueva en la cola", async () => {
    const id = await saveEvidenceOffline({ inspectionId: 1, room: "Cocina" });
    expect(eventos).toEqual([{ id, estado: "pendiente" }]);
  });
});

describe("estado de cada foto al sincronizar", () => {
  it("subiendo y luego subida, con la respuesta del servidor", async () => {
    const id = await saveEvidenceOffline({ inspectionId: 1, room: "Cocina" });
    eventos.length = 0;
    await syncPendingEvidences(vi.fn().mockResolvedValue({ data: { id: 77 } }));
    expect(eventos).toEqual([
      { id, estado: "subiendo" },
      { id, estado: "subida", respuesta: { id: 77 } },
    ]);
  });

  it("sin red vuelve a pendiente", async () => {
    const id = await saveEvidenceOffline({ inspectionId: 1, room: "Cocina" });
    eventos.length = 0;
    await syncPendingEvidences(vi.fn().mockRejectedValue(new Error("Network Error")));
    expect(eventos.at(-1)).toEqual({ id, estado: "pendiente" });
  });

  it("un rechazo definitivo queda rechazada con el motivo", async () => {
    const id = await saveEvidenceOffline({ inspectionId: 1, room: "Cocina" });
    eventos.length = 0;
    await syncPendingEvidences(vi.fn().mockRejectedValue(rechazo(400, "Descripción no válida.")));
    expect(eventos.at(-1)).toEqual({ id, estado: "rechazada", motivo: expect.stringContaining("Descripción no válida") });
  });

  it("sube de una en una", async () => {
    await saveEvidenceOffline({ inspectionId: 1, room: "A" });
    await saveEvidenceOffline({ inspectionId: 1, room: "B" });
    let enVuelo = 0;
    let maximo = 0;
    const subir = vi.fn().mockImplementation(async () => {
      enVuelo += 1;
      maximo = Math.max(maximo, enVuelo);
      await new Promise((r) => setTimeout(r, 5));
      enVuelo -= 1;
      return { data: {} };
    });
    await syncPendingEvidences(subir);
    expect(subir).toHaveBeenCalledTimes(2);
    expect(maximo).toBe(1);
  });

  it("una foto guardada mientras sube otra se sube en la misma tanda", async () => {
    await saveEvidenceOffline({ inspectionId: 1, room: "A" });
    let soltar;
    const subir = vi
      .fn()
      .mockImplementationOnce(() => new Promise((r) => (soltar = () => r({ data: {} }))))
      .mockResolvedValue({ data: {} });
    const tanda = syncPendingEvidences(subir);
    await vi.waitFor(() => expect(subir).toHaveBeenCalledTimes(1));
    await saveEvidenceOffline({ inspectionId: 1, room: "B" });
    const otra = syncPendingEvidences(subir); // la pide quien la acaba de guardar
    soltar();
    await Promise.all([tanda, otra]);
    expect(subir).toHaveBeenCalledTimes(2);
    expect(subir.mock.calls[1][0].room).toBe("B");
    expect(deStore("evidences").size).toBe(0);
  });

  it("reintentar avisa de que vuelve a estar pendiente; descartar, de que se va", async () => {
    const id = await saveEvidenceOffline({ inspectionId: 1, room: "A" });
    deStore("evidences").set(id, { ...deStore("evidences").get(id), rechazada: true, motivo: "x" });
    eventos.length = 0;
    await reintentarEvidencia(id);
    await removeOfflineEvidence(id);
    expect(eventos).toEqual([
      { id, estado: "pendiente" },
      { id, estado: "descartada" },
    ]);
  });

  it("darse de baja deja de recibir avisos", async () => {
    baja();
    baja = null;
    await saveEvidenceOffline({ inspectionId: 1, room: "A" });
    expect(eventos).toEqual([]);
  });

  it("un oyente que falla no corta la cola", async () => {
    const baja2 = suscribirColaFotos(() => {
      throw new Error("oyente roto");
    });
    await saveEvidenceOffline({ inspectionId: 1, room: "A" });
    const r = await syncPendingEvidences(vi.fn().mockResolvedValue({ data: {} }));
    expect(r.syncedCount).toBe(1);
    baja2();
  });
});

describe("resumen de la tanda", () => {
  it("quien se suma a una tanda en curso recibe null cuando acaba", async () => {
    await saveEvidenceOffline({ inspectionId: 1, room: "A" });
    let soltar;
    const subir = vi.fn().mockImplementation(() => new Promise((r) => (soltar = () => r({ data: {} }))));
    const primera = syncPendingEvidences(subir);
    await vi.waitFor(() => expect(subir).toHaveBeenCalledTimes(1));
    const segunda = syncPendingEvidences(subir);
    soltar();
    expect((await primera).syncedCount).toBe(1);
    expect(await segunda).toBeNull();
  });

  it("recoge los avisos del servidor de cada foto subida", async () => {
    const id = await saveEvidenceOffline({ inspectionId: 1, room: "A" });
    const r = await syncPendingEvidences(vi.fn().mockResolvedValue({ data: { id: 9, aviso: "Sello pendiente." } }));
    expect(r.avisos).toEqual([{ id, room: "A", aviso: "Sello pendiente." }]);
  });

  it("si una vuelta falla, devuelve lo ya hecho y el error", async () => {
    await saveEvidenceOffline({ inspectionId: 1, room: "A" });
    let soltar;
    const subir = vi
      .fn()
      .mockImplementationOnce(() => new Promise((r) => (soltar = () => r({ data: {} }))))
      .mockResolvedValue({ data: {} });
    const tanda = syncPendingEvidences(subir);
    await vi.waitFor(() => expect(subir).toHaveBeenCalledTimes(1));
    syncPendingEvidences(subir); // pide otra vuelta
    // La segunda vuelta no puede leer el móvil
    const getAll = vi.spyOn(Map.prototype, "values").mockImplementationOnce(() => {
      throw new Error("IndexedDB");
    });
    vi.spyOn(console, "error").mockImplementation(() => {});
    soltar();
    const r = await tanda;
    getAll.mockRestore();
    expect(r.syncedCount).toBe(1);
    expect(r.error).toBeInstanceOf(Error);
  });

  it("subida pero sin poder borrarla del móvil: cuenta como subida y no se vuelve a subir", async () => {
    const id = await saveEvidenceOffline({ inspectionId: 1, room: "A" });
    vi.spyOn(console, "error").mockImplementation(() => {});
    const borrar = vi.spyOn(Map.prototype, "delete").mockImplementationOnce(() => {
      throw new Error("IndexedDB");
    });
    const subir = vi.fn().mockResolvedValue({ data: {} });
    const r = await syncPendingEvidences(subir);
    borrar.mockRestore();
    expect(r.syncedCount).toBe(1);
    expect(eventos.at(-1)).toMatchObject({ id, estado: "subida" });
    expect(deStore("evidences").get(id).synced).toBe(true);
    await syncPendingEvidences(subir);
    expect(subir).toHaveBeenCalledTimes(1);
  });
});

describe("límite de subidas del servidor (429)", () => {
  it("para la tanda: las que quedan cuentan como pendientes y no se envían", async () => {
    for (const room of ["A", "B", "C", "D"]) await saveEvidenceOffline({ inspectionId: 1, room });
    const subir = vi.fn().mockResolvedValueOnce({ data: {} }).mockRejectedValue(rechazo(429, "Espera"));
    const r = await syncPendingEvidences(subir);
    expect(subir).toHaveBeenCalledTimes(2);
    expect(r).toMatchObject({ syncedCount: 1, failedCount: 3, rejected: [] });
    expect(await getFotosLocales(1)).toHaveLength(3);
    // Al siguiente intento entran todas
    const despues = await syncPendingEvidences(vi.fn().mockResolvedValue({ data: {} }));
    expect(despues.syncedCount).toBe(3);
  });

  it("tampoco da otra vuelta aunque se guarde una foto entretanto", async () => {
    await saveEvidenceOffline({ inspectionId: 1, room: "A" });
    let fallar;
    const subir = vi.fn(() => new Promise((_, rej) => (fallar = () => rej(rechazo(429, "Espera")))));
    const tanda = syncPendingEvidences(subir);
    await vi.waitFor(() => expect(subir).toHaveBeenCalledTimes(1));
    await saveEvidenceOffline({ inspectionId: 1, room: "B" });
    syncPendingEvidences(subir);
    fallar();
    expect((await tanda).failedCount).toBe(1);
    expect(subir).toHaveBeenCalledTimes(1);
  });

  it("otro fallo pasajero no para la tanda", async () => {
    for (const room of ["A", "B"]) await saveEvidenceOffline({ inspectionId: 1, room });
    const subir = vi.fn().mockRejectedValueOnce(rechazo(503, "")).mockResolvedValue({ data: {} });
    expect(await syncPendingEvidences(subir)).toMatchObject({ syncedCount: 1, failedCount: 1 });
  });
});

describe("fotos locales de una inspección (para la tira de fotos)", () => {
  it("pendientes y rechazadas del usuario, con su miniatura", async () => {
    await saveEvidenceOffline({ inspectionId: 1, room: "A", miniatura: MINI, punto: 10 });
    await saveEvidenceOffline({ inspectionId: 2, room: "B" });
    const id3 = await saveEvidenceOffline({ inspectionId: 1, room: "C" });
    deStore("evidences").set(id3, { ...deStore("evidences").get(id3), rechazada: true, motivo: "x" });
    usuarioActual = 6;
    await saveEvidenceOffline({ inspectionId: 1, room: "De otro" });
    usuarioActual = 5;

    const fotos = await getFotosLocales(1);
    expect(fotos.map((f) => f.room)).toEqual(["A", "C"]);
    expect(fotos[0]).toMatchObject({ miniatura: MINI, punto: 10 });
    expect(fotos[1]).toMatchObject({ rechazada: true, motivo: "x" });
  });

  it("no devuelve el archivo original: la tira solo necesita la miniatura", async () => {
    await saveEvidenceOffline({ inspectionId: 1, room: "A", file: new Blob(["8 MB"]), miniatura: MINI });
    const [foto] = await getFotosLocales(1);
    expect(foto.file).toBeUndefined();
    expect(foto.miniatura).toBe(MINI);
  });
});
