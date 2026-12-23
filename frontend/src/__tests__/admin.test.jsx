// @vitest-environment jsdom
// Panel de admin: ninguna petición fallida queda como promesa sin capturar (Sentry
// CHECKIT-FRONTEND-2: sesión caducada → 401 en la carga inicial → unhandled rejection).
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../services/api", () => ({
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() },
  salir: vi.fn(),
}));
vi.mock("../services/checklists", () => ({
  aplicarChecklist: vi.fn(),
  listarPlantillas: vi.fn(() => Promise.resolve([])),
}));
vi.mock("../components/integraciones/IntegracionesPanel", () => ({ default: () => null }));
vi.mock("../components/checklists/PlantillasPanel", () => ({ default: () => null }));

const { default: api } = await import("../services/api");
const { default: Admin } = await import("../pages/admin");

const conEstado = (status, data) =>
  Object.assign(new Error(`HTTP ${status}`), { response: { status, data } });

const PROPIEDAD = { id: 7, nombre: "Piso Centro", direccion: "C/ Mayor 1" };
const OPERARIO = { id: 3, username: "operario1", nombre: "Ana Ruiz", email: "" };

// Respuestas por ruta; lo que no esté, lista vacía
const responder = (rutas) =>
  api.get.mockImplementation((url) => {
    const r = rutas[url];
    if (r instanceof Error) return Promise.reject(r);
    return Promise.resolve({ data: r ?? [] });
  });

// Vitest ya falla ante un rechazo sin capturar, pero lo hacemos explícito en cada test
let sinCapturar;
const anotar = (event) => sinCapturar.push(event.reason);

beforeEach(() => {
  vi.clearAllMocks();
  sinCapturar = [];
  window.addEventListener("unhandledrejection", anotar);
  vi.spyOn(window, "confirm").mockReturnValue(true);
});
afterEach(async () => {
  // Deja que se asienten las promesas pendientes antes de mirar
  await new Promise((r) => setTimeout(r, 0));
  window.removeEventListener("unhandledrejection", anotar);
  vi.restoreAllMocks();
  cleanup();
  expect(sinCapturar).toEqual([]);
});

describe("Admin: peticiones fallidas", () => {
  it("la carga inicial con la sesión caducada (401) no deja rechazos sin capturar", async () => {
    const caducada = conEstado(401);
    responder({
      "/inspecciones/": caducada,
      "/propiedades/": caducada,
      "/usuarios/operarios/": caducada,
    });

    render(<Admin />);

    expect(await screen.findByText("No se pudieron cargar las inspecciones.")).toBeTruthy();
  });

  it("avisa en su pestaña si no cargan las propiedades o los operarios", async () => {
    responder({ "/propiedades/": conEstado(500), "/usuarios/operarios/": conEstado(500) });
    const user = userEvent.setup();

    render(<Admin />);
    await user.click(screen.getByRole("tab", { name: "Propiedades" }));
    expect(await screen.findByText("No se pudieron cargar las propiedades.")).toBeTruthy();
    await user.click(screen.getByRole("tab", { name: "Operarios" }));
    expect(await screen.findByText("No se pudieron cargar los operarios.")).toBeTruthy();
  });

  it("un fallo de propiedades no tapa el estado vacío de inspecciones", async () => {
    responder({ "/propiedades/": conEstado(500) });

    render(<Admin />);

    await waitFor(() => expect(api.get).toHaveBeenCalledWith("/propiedades/"));
    expect(screen.queryByText(/No se pudieron cargar/)).toBeNull();
  });

  it("un borrado de propiedad rechazado se muestra en su pestaña", async () => {
    responder({ "/propiedades/": [PROPIEDAD] });
    api.delete.mockRejectedValue(conEstado(409, { detail: "Tiene inspecciones" }));
    const user = userEvent.setup();

    render(<Admin />);
    await user.click(screen.getByRole("tab", { name: "Propiedades" }));
    await user.click(await screen.findByRole("button", { name: "Eliminar propiedad Piso Centro" }));

    expect(await screen.findByText(/No se pudo eliminar la propiedad/)).toBeTruthy();
  });

  it("una baja de operario rechazada se muestra en su pestaña", async () => {
    responder({ "/usuarios/operarios/": [OPERARIO] });
    api.delete.mockRejectedValue(conEstado(500));
    const user = userEvent.setup();

    render(<Admin />);
    await user.click(screen.getByRole("tab", { name: "Operarios" }));
    await user.click(await screen.findByRole("button", { name: "Dar de baja a Ana Ruiz" }));

    expect(await screen.findByText(/No se pudo dar de baja al operario/)).toBeTruthy();
  });

  it("si falla la recarga tras borrar, no queda un rechazo sin capturar", async () => {
    responder({ "/propiedades/": [PROPIEDAD] });
    api.delete.mockImplementation(() => {
      // La sesión caduca entre el borrado y la recarga
      responder({ "/propiedades/": conEstado(401) });
      return Promise.resolve({});
    });
    const user = userEvent.setup();

    render(<Admin />);
    await user.click(screen.getByRole("tab", { name: "Propiedades" }));
    await user.click(await screen.findByRole("button", { name: "Eliminar propiedad Piso Centro" }));

    expect(await screen.findByText("No se pudieron cargar las propiedades.")).toBeTruthy();
  });

  it("el aviso de propiedades se quita cuando la recarga va bien", async () => {
    responder({ "/propiedades/": [PROPIEDAD] });
    api.delete.mockRejectedValueOnce(conEstado(500)).mockResolvedValueOnce({});
    const user = userEvent.setup();

    render(<Admin />);
    await user.click(screen.getByRole("tab", { name: "Propiedades" }));
    await user.click(await screen.findByRole("button", { name: "Eliminar propiedad Piso Centro" }));
    expect(await screen.findByText("No se pudo eliminar la propiedad. Inténtalo de nuevo.")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "Eliminar propiedad Piso Centro" }));
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  });
});

// En la lista de botones de un lector de pantalla, «Eliminar, Eliminar…» no dice de qué fila es cada uno
describe("Admin: nombre accesible de los botones de cada fila", () => {
  it("los de propiedades dicen cuál y empiezan por el texto visible", async () => {
    responder({ "/propiedades/": [PROPIEDAD, { ...PROPIEDAD, id: 8, nombre: "Ático Sol" }] });
    const user = userEvent.setup();

    render(<Admin />);
    await user.click(screen.getByRole("tab", { name: "Propiedades" }));

    for (const nombre of ["Piso Centro", "Ático Sol"]) {
      for (const accion of ["Editar", "Eliminar"]) {
        const boton = await screen.findByRole("button", { name: `${accion} propiedad ${nombre}` });
        expect(boton.textContent).toBe(accion);
      }
    }
  });

  it("las descargas dicen la inspección, también mientras se generan", async () => {
    const inspeccion = { id: 12, estado: "COMPLETADA", fecha_creacion: "2026-12-01T10:00:00Z" };
    api.get.mockImplementation((url) => {
      if (url === "/inspecciones/") return Promise.resolve({ data: [inspeccion] });
      if (url.startsWith("/inspecciones/")) return new Promise(() => {}); // descarga sin acabar
      return Promise.resolve({ data: [] });
    });
    const user = userEvent.setup();

    render(<Admin />);
    expect(
      await screen.findByRole("button", { name: "Paquete probatorio de la inspección 12" }),
    ).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Descargar PDF de la inspección 12" }));

    expect(await screen.findByRole("button", { name: "Generando… PDF de la inspección 12" })).toBeTruthy();
  });
});
