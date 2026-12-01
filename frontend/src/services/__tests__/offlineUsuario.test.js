import { beforeEach, describe, expect, it, vi } from "vitest";

// ADR-004, paso 3: cada elemento de la cola guarda el id de su usuario. Solo se sube con
// la sesión de ese usuario; los de otro se quedan en el móvil sin subirse ni borrarse.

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
  getAllPendingEvidences,
  getMarcasPendientes,
  getPendingEvidencesByInspection,
  getRejectedEvidences,
  guardarMarcaOffline,
  quitarMarcaOffline,
  saveEvidenceOffline,
  syncPendingEvidences,
  syncPendingMarcas,
} = await import("../offline");

const evidencias = () => [...deStore("evidences").values()];
const marcas = () => [...deStore("marcas").values()];

beforeEach(() => {
  stores.clear();
  siguienteId = 1;
  usuarioActual = 5;
});

describe("cada elemento de la cola guarda su usuario", () => {
  it("una foto guardada lleva el id del usuario de la sesión", async () => {
    await saveEvidenceOffline({ inspectionId: 1, room: "Cocina" });
    expect(evidencias()[0].usuarioId).toBe(5);
  });

  it("una marca guardada lleva el id del usuario de la sesión", async () => {
    await guardarMarcaOffline({ inspectionId: 1, puntoId: 2, resultado: "OK", marcadoEnDispositivo: "a" });
    expect(marcas()[0].usuarioId).toBe(5);
  });

  it("el id del usuario de la sesión manda sobre uno que venga en los datos", async () => {
    await saveEvidenceOffline({ inspectionId: 1, room: "Cocina", usuarioId: 99 });
    expect(evidencias()[0].usuarioId).toBe(5);
  });
});

describe("sincronizar solo lo del usuario de la sesión", () => {
  it("no sube ni borra las fotos de otro usuario", async () => {
    await saveEvidenceOffline({ inspectionId: 1, room: "De 5" });
    usuarioActual = 6;
    await saveEvidenceOffline({ inspectionId: 1, room: "De 6" });

    const subir = vi.fn().mockResolvedValue({});
    const r = await syncPendingEvidences(subir);

    expect(subir).toHaveBeenCalledTimes(1);
    expect(subir.mock.calls[0][0].room).toBe("De 6");
    expect(r).toMatchObject({ total: 1, syncedCount: 1 });
    expect(evidencias().map((e) => e.room)).toEqual(["De 5"]);
  });

  it("no sube ni borra las marcas de otro usuario", async () => {
    await guardarMarcaOffline({ inspectionId: 1, puntoId: 2, resultado: "OK", marcadoEnDispositivo: "a" });
    usuarioActual = 6;
    await guardarMarcaOffline({ inspectionId: 1, puntoId: 3, resultado: "DANO", marcadoEnDispositivo: "b" });

    const subir = vi.fn().mockResolvedValue({});
    const r = await syncPendingMarcas(subir);

    expect(subir).toHaveBeenCalledTimes(1);
    expect(subir.mock.calls[0][0].puntoId).toBe(3);
    expect(r).toMatchObject({ total: 1, syncedCount: 1 });
    expect(marcas().map((m) => m.puntoId)).toEqual([2]);
  });

  it("sin usuario en la sesión no sube nada", async () => {
    await saveEvidenceOffline({ inspectionId: 1, room: "De 5" });
    await guardarMarcaOffline({ inspectionId: 1, puntoId: 2, resultado: "OK", marcadoEnDispositivo: "a" });
    usuarioActual = null;
    const subir = vi.fn().mockResolvedValue({});

    expect(await syncPendingEvidences(subir)).toMatchObject({ total: 0 });
    expect(await syncPendingMarcas(subir)).toMatchObject({ total: 0 });
    expect(subir).not.toHaveBeenCalled();
    expect(evidencias()).toHaveLength(1);
    expect(marcas()).toHaveLength(1);
  });

  it("las de antes del cambio, sin usuario, las sube quien tenga la sesión", async () => {
    // Guardadas por una versión anterior de la app: no se sabe de quién son
    deStore("evidences").set(1, { id: 1, inspectionId: 1, room: "Antigua" });
    deStore("marcas").set("1:2", { inspectionId: 1, puntoId: 2, resultado: "OK", marcadoEnDispositivo: "a" });
    siguienteId = 2;
    const subir = vi.fn().mockResolvedValue({});

    expect(await syncPendingEvidences(subir)).toMatchObject({ syncedCount: 1 });
    expect(await syncPendingMarcas(subir)).toMatchObject({ syncedCount: 1 });
    expect(evidencias()).toHaveLength(0);
    expect(marcas()).toHaveLength(0);
  });
});

describe("lo que ve el usuario", () => {
  it("las pendientes de una inspección son solo las suyas", async () => {
    await saveEvidenceOffline({ inspectionId: 1, room: "De 5" });
    await guardarMarcaOffline({ inspectionId: 1, puntoId: 2, resultado: "OK", marcadoEnDispositivo: "a" });
    usuarioActual = 6;
    await saveEvidenceOffline({ inspectionId: 1, room: "De 6" });

    expect((await getPendingEvidencesByInspection(1)).map((e) => e.room)).toEqual(["De 6"]);
    expect(await getMarcasPendientes(1)).toEqual([]);
  });

  it("las rechazadas que ve son solo las suyas", async () => {
    await saveEvidenceOffline({ inspectionId: 1, room: "De 5" });
    usuarioActual = 6;
    await saveEvidenceOffline({ inspectionId: 1, room: "De 6" });
    for (const e of evidencias()) deStore("evidences").set(e.id, { ...e, rechazada: true, motivo: "x" });

    expect((await getRejectedEvidences()).map((e) => e.room)).toEqual(["De 6"]);
  });

  it("el aviso de actualización sigue contando la cola entera", async () => {
    // Protege lo que hay en el móvil, sea de quien sea
    await saveEvidenceOffline({ inspectionId: 1, room: "De 5" });
    await guardarMarcaOffline({ inspectionId: 1, puntoId: 2, resultado: "OK", marcadoEnDispositivo: "a" });
    usuarioActual = 6;

    expect(await getAllPendingEvidences()).toHaveLength(1);
    expect(await getMarcasPendientes()).toHaveLength(1);
  });
});

describe("una marca de otro usuario en el mismo punto", () => {
  it("no se pisa: guardar la nueva falla para que el operario lo sepa", async () => {
    await guardarMarcaOffline({ inspectionId: 1, puntoId: 2, resultado: "OK", marcadoEnDispositivo: "a" });
    usuarioActual = 6;
    await expect(
      guardarMarcaOffline({ inspectionId: 1, puntoId: 2, resultado: "DANO", marcadoEnDispositivo: "b" }),
    ).rejects.toThrow();
    expect(marcas()).toEqual([expect.objectContaining({ usuarioId: 5, resultado: "OK" })]);
  });

  it("una antigua sin dueño sí se puede pisar", async () => {
    deStore("marcas").set("1:2", { inspectionId: 1, puntoId: 2, resultado: "OK", marcadoEnDispositivo: "a" });
    await guardarMarcaOffline({ inspectionId: 1, puntoId: 2, resultado: "DANO", marcadoEnDispositivo: "b" });
    expect(marcas()).toEqual([expect.objectContaining({ usuarioId: 5, resultado: "DANO" })]);
  });

  it("subir en línea la del mismo punto no borra la pendiente de otro", async () => {
    await guardarMarcaOffline({ inspectionId: 1, puntoId: 2, resultado: "OK", marcadoEnDispositivo: "a" });
    usuarioActual = 6;
    await quitarMarcaOffline(1, 2, "z");
    expect(marcas()).toHaveLength(1);
  });
});

describe("cambio de sesión a mitad de la sincronización", () => {
  it("deja de subir en cuanto cambia el usuario de la sesión", async () => {
    await saveEvidenceOffline({ inspectionId: 1, room: "Una" });
    await saveEvidenceOffline({ inspectionId: 1, room: "Otra" });
    const subir = vi.fn().mockImplementation(async () => {
      usuarioActual = 6; // otro usuario entra mientras se sube la primera
    });
    const r = await syncPendingEvidences(subir);
    expect(subir).toHaveBeenCalledTimes(1);
    expect(r.syncedCount).toBe(1);
    expect(evidencias().map((e) => e.room)).toEqual(["Otra"]);
  });

  it("lo mismo con las marcas", async () => {
    await guardarMarcaOffline({ inspectionId: 1, puntoId: 2, resultado: "OK", marcadoEnDispositivo: "a" });
    await guardarMarcaOffline({ inspectionId: 1, puntoId: 3, resultado: "OK", marcadoEnDispositivo: "b" });
    const subir = vi.fn().mockImplementation(async () => {
      usuarioActual = 6;
    });
    await syncPendingMarcas(subir);
    expect(subir).toHaveBeenCalledTimes(1);
    expect(marcas()).toHaveLength(1);
  });
});
