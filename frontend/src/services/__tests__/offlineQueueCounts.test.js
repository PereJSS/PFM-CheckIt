import { beforeEach, describe, expect, it, vi } from "vitest";

const stores = { evidences: [], marcas: [] };
vi.mock("idb", () => ({ openDB: async () => ({ getAll: async (name) => stores[name] }) }));
vi.mock("../authStorage", () => ({ getUsuarioIdGuardado: () => 5 }));

const { getQueueCounts } = await import("../offline");

beforeEach(() => {
  stores.evidences = [];
  stores.marcas = [];
});

describe("getQueueCounts: lo que falta por subir del usuario de la sesión", () => {
  it("sin nada guardado, todo a cero", async () => {
    expect(await getQueueCounts()).toEqual({ photos: 0, marks: 0, rejected: 0 });
  });

  it("separa pendientes, rechazadas y marcas; no cuenta las ya subidas", async () => {
    stores.evidences = [
      { id: 1, usuarioId: 5, synced: false },
      { id: 2, usuarioId: 5 },
      { id: 3, usuarioId: 5, synced: true },
      { id: 4, usuarioId: 5, rechazada: true },
    ];
    stores.marcas = [{ puntoId: 1, usuarioId: 5 }];
    expect(await getQueueCounts()).toEqual({ photos: 2, marks: 1, rejected: 1 });
  });

  it("no cuenta lo de otro operario del mismo móvil, y sí lo antiguo sin dueño", async () => {
    stores.evidences = [{ id: 1, usuarioId: 8 }, { id: 2, usuarioId: 8, rechazada: true }, { id: 3 }];
    stores.marcas = [{ puntoId: 1, usuarioId: 8 }];
    expect(await getQueueCounts()).toEqual({ photos: 1, marks: 0, rejected: 0 });
  });
});
