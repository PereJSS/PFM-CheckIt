// @vitest-environment jsdom
// Panel de admin: ninguna petición fallida queda como promesa sin capturar (Sentry
// CHECKIT-FRONTEND-2: sesión caducada → 401 en la carga inicial → unhandled rejection).
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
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

  // Lo que oye el lector: el texto sin lo que lleva aria-hidden
  const spoken = (el) => {
    const copy = el.cloneNode(true);
    copy.querySelectorAll('[aria-hidden="true"]').forEach((n) => n.remove());
    return copy.textContent.trim();
  };

  it("las celdas sin valor dicen «Sin dato», no un guion", async () => {
    responder({
      "/inspecciones/": [{ id: 12, estado: "PENDIENTE", propiedad_nombre: "Piso Centro", operario_nombre: null, fecha_creacion: "2026-12-01T10:00:00Z" }],
      "/propiedades/": [PROPIEDAD],
      "/usuarios/operarios/": [OPERARIO],
    });
    const user = userEvent.setup();
    render(<Admin />);
    const cellsOf = async (text) =>
      within((await screen.findByText(text)).closest("tr")).getAllByRole("cell").map(spoken);

    expect((await cellsOf("#12"))[2]).toBe("Sin dato");
    expect(screen.getByText("—").getAttribute("aria-hidden")).toBe("true"); // a la vista sigue el guion
    await user.click(screen.getByRole("tab", { name: "Propiedades" }));
    expect((await cellsOf("C/ Mayor 1")).filter((t) => t === "Sin dato")).toHaveLength(2);
    await user.click(screen.getByRole("tab", { name: "Operarios" }));
    expect((await cellsOf("operario1"))[2]).toBe("Sin dato");
  });

  it("explica a la vista qué es el paquete probatorio y lo une a su botón", async () => {
    responder({ "/inspecciones/": [{ id: 12, estado: "COMPLETADA", fecha_creacion: "2026-12-01T10:00:00Z" }] });
    render(<Admin />);
    const button = await screen.findByRole("button", { name: "Paquete probatorio de la inspección 12" });
    const help = document.getElementById(button.getAttribute("aria-describedby"));
    expect(help.textContent).toMatch(/ZIP con las fotos originales.*verificable sin CheckIt/);
    expect(help.closest('.sr-only, .hidden, [hidden], [aria-hidden="true"]')).toBeNull();
    expect(button.hasAttribute("title")).toBe(false);
  });

  it("sin inspecciones completadas no hay explicación del paquete", async () => {
    responder({ "/inspecciones/": [{ id: 12, estado: "PENDIENTE", fecha_creacion: "2026-12-01T10:00:00Z" }] });
    render(<Admin />);
    await screen.findByText("#12");
    expect(screen.queryByText(/ZIP con las fotos originales/)).toBeNull();
  });

  it("los selectores de una inspección nueva tienen su etiqueta", async () => {
    responder({ "/propiedades/": [PROPIEDAD], "/usuarios/operarios/": [OPERARIO] });
    const user = userEvent.setup();
    render(<Admin />);
    await user.click(await screen.findByRole("button", { name: "+ Nueva inspección" }));
    expect(screen.getByRole("combobox", { name: "Propiedad" })).toBeTruthy();
    expect(screen.getByRole("combobox", { name: "Operario" })).toBeTruthy();
  });
});

describe("Admin: tablas en pantallas estrechas y errores", () => {
  // En el móvil cada fila es una tarjeta con `display: block`, que borra la semántica de tabla:
  // los `role` la mantienen y `data-label` pone a la vista la columna de cada celda
  it.each(["Inspecciones", "Propiedades", "Operarios"])(
    "en %s, cada celda dice su columna y conserva su papel",
    async (pestana) => {
      responder({
        "/inspecciones/": [{ id: 12, estado: "PENDIENTE", fecha_creacion: "2026-12-01T10:00:00Z" }],
        "/propiedades/": [PROPIEDAD],
        "/usuarios/operarios/": [OPERARIO],
      });
      render(<Admin />);
      await userEvent.click(screen.getByRole("tab", { name: pestana }));
      const tabla = await screen.findByRole("table");
      expect(tabla.getAttribute("role")).toBe("table");
      const columnas = [...tabla.querySelectorAll("th[role=columnheader]")].map((th) => th.textContent);
      const celdas = await waitFor(() => {
        const encontradas = [...tabla.querySelectorAll("tbody[role=rowgroup] > tr[role=row] > td[role=cell]")];
        expect(encontradas.length).toBeGreaterThan(1);
        return encontradas;
      });
      expect(celdas).toHaveLength(columnas.length);
      const sinEtiqueta = celdas.filter((td) => !td.dataset.label);
      expect(sinEtiqueta).toHaveLength(1); // el título de la tarjeta
      celdas.forEach((td, i) => {
        if (td.dataset.label) expect(td.dataset.label).toBe(columnas[i]);
      });
    },
  );

  it.each([
    ["Inspecciones", "Tabla de inspecciones"],
    ["Propiedades", "Tabla de propiedades"],
    ["Operarios", "Tabla de operarios"],
  ])("la tabla de %s se puede desplazar, también con el teclado", async (pestana, name) => {
    responder({
      "/inspecciones/": [{ id: 12, estado: "PENDIENTE", fecha_creacion: "2026-12-01T10:00:00Z" }],
      "/propiedades/": [PROPIEDAD],
      "/usuarios/operarios/": [OPERARIO],
    });
    render(<Admin />);
    await userEvent.click(screen.getByRole("tab", { name: pestana }));
    const zona = await screen.findByRole("region", { name });
    expect(zona.tabIndex).toBe(0);
    expect(zona.className).toContain("overflow-x-auto");
    expect(within(zona).getByRole("table")).toBeTruthy();
  });

  it("al crear una inspección sin elegir, anuncia el error y lleva al primer campo que falta", async () => {
    responder({ "/propiedades/": [PROPIEDAD], "/usuarios/operarios/": [OPERARIO] });
    const user = userEvent.setup();
    render(<Admin />);
    await user.click(await screen.findByRole("button", { name: "+ Nueva inspección" }));
    await user.click(screen.getByRole("button", { name: "Crear inspección" }));

    const propiedad = screen.getByRole("combobox", { name: "Propiedad" });
    const operario = screen.getByRole("combobox", { name: "Operario" });
    expect(document.activeElement).toBe(propiedad);
    expect(propiedad.getAttribute("aria-invalid")).toBe("true");
    expect(document.getElementById(propiedad.getAttribute("aria-describedby")).textContent).toMatch(/Selecciona una propiedad/);

    await user.selectOptions(propiedad, String(PROPIEDAD.id));
    await user.click(screen.getByRole("button", { name: "Crear inspección" }));
    expect(document.activeElement).toBe(operario);
    expect(propiedad.hasAttribute("aria-invalid")).toBe(false);
  });

  it("si no se pueden cargar las inspecciones, lo anuncia", async () => {
    responder({ "/inspecciones/": conEstado(500) });
    render(<Admin />);
    expect((await screen.findByRole("alert")).textContent).toBe("No se pudieron cargar las inspecciones.");

    // El aviso se quita cuando una recarga va bien
    responder({});
    window.dispatchEvent(new Event("focus"));
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  });
});
