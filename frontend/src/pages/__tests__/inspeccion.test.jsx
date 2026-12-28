// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../services/api", () => ({
  default: { get: vi.fn().mockResolvedValue({ data: [] }), post: vi.fn() },
  salir: vi.fn(),
}));
vi.mock("../../services/offline", () => ({
  syncPendingEvidences: vi.fn(),
  getRejectedEvidences: vi.fn(),
  removeOfflineEvidence: vi.fn(),
  reintentarEvidencia: vi.fn(),
  syncPendingMarcas: vi.fn(),
  keepOnlyChecklists: vi.fn().mockResolvedValue(undefined),
  getQueueCounts: vi.fn().mockResolvedValue({ photos: 0, marks: 0, rejected: 0 }),
  suscribirColaFotos: vi.fn(() => () => {}),
  EVENTO_BD_BLOQUEADA: "checkit-bd-bloqueada",
}));

const offline = await import("../../services/offline");
const { default: api, salir } = await import("../../services/api");
const { default: InspectionPage } = await import("../inspeccion");

const rechazada = {
  id: 3,
  inspectionId: 5,
  room: "Cocina",
  motivo: "La inspección ya está completada; no admite más evidencias.",
  rechazada: true,
};
const sinNada = { total: 0, syncedCount: 0, failedCount: 0, rejected: [] };
// La app vuelve a primer plano (o se va): dispara la sincronización
const cambiarVisibilidad = (estado) => {
  vi.spyOn(document, "visibilityState", "get").mockReturnValue(estado);
  document.dispatchEvent(new Event("visibilitychange"));
};

beforeEach(() => {
  vi.clearAllMocks();
  offline.getQueueCounts.mockResolvedValue({ photos: 0, marks: 0, rejected: 0 });
  offline.suscribirColaFotos.mockReturnValue(() => {});
  vi.spyOn(console, "error").mockImplementation(() => {});
  vi.spyOn(window, "confirm").mockReturnValue(true);
  // jsdom dice que hay red; se fija para que no dependa del entorno
  vi.spyOn(navigator, "onLine", "get").mockReturnValue(true);
  offline.syncPendingEvidences.mockResolvedValue(sinNada);
  offline.removeOfflineEvidence.mockResolvedValue(undefined);
  offline.keepOnlyChecklists.mockResolvedValue(undefined);
  offline.reintentarEvidencia.mockResolvedValue(undefined);
  offline.syncPendingMarcas.mockResolvedValue({ total: 0, syncedCount: 0, failedCount: 0, rejected: [] });
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("InspectionPage: fotos rechazadas por el servidor", () => {
  it("las muestra con la estancia y el motivo en un aviso", async () => {
    offline.getRejectedEvidences.mockResolvedValue([rechazada]);
    render(<InspectionPage />);

    expect(await screen.findByText(/no admite más evidencias/)).toBeTruthy();
    expect(screen.getByText("Cocina")).toBeTruthy();
    expect(screen.getByRole("alert").textContent).toMatch(/no aceptó una foto/);
    expect(screen.getByRole("button", { name: /Descartar la foto 1 de 1 \(Cocina\)/ })).toBeTruthy();
  });

  it("descartar pide confirmación y la borra", async () => {
    offline.getRejectedEvidences.mockResolvedValue([rechazada]);
    render(<InspectionPage />);
    const boton = await screen.findByRole("button", { name: /Descartar/ });

    offline.getRejectedEvidences.mockResolvedValue([]);
    await userEvent.click(boton);

    expect(window.confirm).toHaveBeenCalledWith(expect.stringMatching(/no se podrá recuperar/));
    expect(offline.removeOfflineEvidence).toHaveBeenCalledWith(3);
    await waitFor(() =>
      expect(screen.queryByText(/no admite más evidencias/)).toBeNull(),
    );
    // El aviso desaparece con el botón: el foco va al encabezado y no se pierde en <body>
    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1, name: "Mis inspecciones" })),
    );
    expect(screen.getByText("No quedan fotos rechazadas en este móvil.").closest('[role="status"]')).toBeTruthy();
  });

  it("«No quedan fotos rechazadas» se va si vuelve a haber alguna", async () => {
    offline.getRejectedEvidences.mockResolvedValue([rechazada]);
    render(<InspectionPage />);
    const boton = await screen.findByRole("button", { name: /Descartar/ });
    offline.getRejectedEvidences.mockResolvedValue([]);
    await userEvent.click(boton);
    expect(await screen.findByText("No quedan fotos rechazadas en este móvil.")).toBeTruthy();

    offline.getRejectedEvidences.mockResolvedValue([{ ...rechazada, id: 9 }]);
    offline.syncPendingEvidences.mockResolvedValue({ ...sinNada, total: 1, rejected: [{ id: 9 }] });
    cambiarVisibilidad("visible");
    expect(await screen.findByText(/no admite más evidencias/)).toBeTruthy();
    expect(screen.queryByText("No quedan fotos rechazadas en este móvil.")).toBeNull();
  });

  it("si quedan más, el foco va al aviso de las rechazadas", async () => {
    offline.getRejectedEvidences.mockResolvedValue([rechazada, { ...rechazada, id: 4, room: "Baño" }]);
    render(<InspectionPage />);
    const boton = await screen.findByRole("button", { name: /Descartar la foto 1 de 2/ });
    offline.getRejectedEvidences.mockResolvedValue([{ ...rechazada, id: 4, room: "Baño" }]);
    await userEvent.click(boton);
    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole("heading", { name: /no aceptó una foto/ })),
    );
    expect(screen.queryByText("No quedan fotos rechazadas en este móvil.")).toBeNull();
  });

  it("si no se confirma, no la borra", async () => {
    window.confirm.mockReturnValue(false);
    offline.getRejectedEvidences.mockResolvedValue([rechazada]);
    render(<InspectionPage />);
    await userEvent.click(await screen.findByRole("button", { name: /Descartar/ }));
    expect(offline.removeOfflineEvidence).not.toHaveBeenCalled();
  });

  it("si no se puede descartar, lo dice y la deja", async () => {
    offline.removeOfflineEvidence.mockRejectedValue(new Error("IndexedDB cerrada"));
    offline.getRejectedEvidences.mockResolvedValue([rechazada]);
    render(<InspectionPage />);
    await userEvent.click(await screen.findByRole("button", { name: /Descartar/ }));

    expect(await screen.findByText(/No se pudo descartar la foto/)).toBeTruthy();
    expect(screen.getByText(/no admite más evidencias/)).toBeTruthy();
  });

  it("reintentar la devuelve a la cola y sincroniza", async () => {
    offline.getRejectedEvidences.mockResolvedValue([rechazada]);
    render(<InspectionPage />);
    const boton = await screen.findByRole("button", { name: /Reintentar la foto 1 de 1/ });
    await waitFor(() => expect(offline.syncPendingEvidences).toHaveBeenCalledTimes(1));

    offline.getRejectedEvidences.mockResolvedValue([]);
    await userEvent.click(boton);

    expect(offline.reintentarEvidencia).toHaveBeenCalledWith(3);
    await waitFor(() => expect(offline.syncPendingEvidences).toHaveBeenCalledTimes(2));
    await waitFor(() =>
      expect(screen.queryByText(/no admite más evidencias/)).toBeNull(),
    );
    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1, name: "Mis inspecciones" })),
    );
  });

  it("una sincronización con rechazos muestra el aviso", async () => {
    offline.getRejectedEvidences
      .mockResolvedValueOnce([])
      .mockResolvedValue([rechazada]);
    offline.syncPendingEvidences.mockResolvedValue({
      ...sinNada,
      total: 1,
      rejected: [{ id: 3, inspectionId: 5, room: "Cocina", motivo: rechazada.motivo }],
    });
    render(<InspectionPage />);
    expect(await screen.findByText(/no admite más evidencias/)).toBeTruthy();
  });

  it("si falla la lectura del móvil, avisa en vez de esconder las rechazadas", async () => {
    offline.getRejectedEvidences.mockRejectedValue(new Error("IndexedDB cerrada"));
    render(<InspectionPage />);
    expect(await screen.findByText(/No se pudieron comprobar las fotos guardadas/)).toBeTruthy();
  });

  it("si falla la sincronización, avisa", async () => {
    offline.getRejectedEvidences.mockResolvedValue([]);
    offline.syncPendingEvidences.mockRejectedValue(new Error("IndexedDB cerrada"));
    render(<InspectionPage />);
    expect(await screen.findByText(/No se pudieron sincronizar las fotos guardadas/)).toBeTruthy();
  });

  it("sin rechazadas no muestra el aviso", async () => {
    offline.getRejectedEvidences.mockResolvedValue([]);
    render(<InspectionPage />);
    await waitFor(() => expect(offline.syncPendingEvidences).toHaveBeenCalled());
    await waitFor(() => expect(offline.getRejectedEvidences).toHaveBeenCalled());
    expect(screen.queryByRole("button", { name: /Descartar/ })).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("InspectionPage: marcas del checklist guardadas en el móvil", () => {
  it("las sincroniza y avisa de las que el servidor rechazó", async () => {
    offline.getRejectedEvidences.mockResolvedValue([]);
    offline.syncPendingMarcas.mockResolvedValue({
      total: 1, syncedCount: 0, failedCount: 0,
      rejected: [{ inspectionId: 5, puntoId: 10, motivo: "La inspección ya está completada." }],
    });
    render(<InspectionPage />);
    expect(await screen.findByText(/1 marca del checklist no se aplicó: La inspección ya está completada/)).toBeTruthy();
  });
});

describe("InspectionPage: base del móvil bloqueada por otra pestaña", () => {
  it("avisa de que hay que cerrar la otra pestaña", async () => {
    offline.getRejectedEvidences.mockResolvedValue([]);
    render(<InspectionPage />);
    await waitFor(() => expect(offline.syncPendingEvidences).toHaveBeenCalled());
    window.dispatchEvent(new CustomEvent("checkit-bd-bloqueada"));
    expect(await screen.findByText(/abierto en otra pestaña/)).toBeTruthy();
  });

  it("varios rechazos de marcas se resumen con sus motivos", async () => {
    offline.getRejectedEvidences.mockResolvedValue([]);
    offline.syncPendingMarcas.mockResolvedValue({
      total: 3, syncedCount: 0, failedCount: 0,
      rejected: [
        { inspectionId: 5, puntoId: 1, motivo: "Completada." },
        { inspectionId: 5, puntoId: 2, motivo: "Completada." },
        { inspectionId: 6, puntoId: 3, motivo: "El punto no existe." },
      ],
    });
    render(<InspectionPage />);
    expect(await screen.findByText(/3 marcas del checklist no se aplicaron: Completada\. \/ El punto no existe\./)).toBeTruthy();
  });
});

describe("InspectionPage: cerrar sesión", () => {
  it("el botón anula la sesión en el servidor (salir)", async () => {
    render(<InspectionPage />);
    await userEvent.click(await screen.findByRole("button", { name: /Cerrar sesión/ }));
    await waitFor(() => expect(salir).toHaveBeenCalledTimes(1));
  });

  it("antes de salir borra los checklists guardados en el móvil", async () => {
    render(<InspectionPage />);
    let terminar;
    offline.keepOnlyChecklists.mockReturnValue(new Promise((r) => (terminar = r)));
    await userEvent.click(await screen.findByRole("button", { name: /Cerrar sesión/ }));
    expect(offline.keepOnlyChecklists).toHaveBeenLastCalledWith([]);
    expect(salir).not.toHaveBeenCalled();
    terminar();
    await waitFor(() => expect(salir).toHaveBeenCalledTimes(1));
  });

  it.each([
    ["falla", () => Promise.reject(new Error("IndexedDB"))],
    ["no responde", () => new Promise(() => {})],
  ])("si el borrado %s, sale igualmente", async (_, borrado) => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    render(<InspectionPage />);
    offline.keepOnlyChecklists.mockImplementation(borrado);
    await userEvent.click(await screen.findByRole("button", { name: /Cerrar sesión/ }));
    await waitFor(() => expect(salir).toHaveBeenCalledTimes(1), { timeout: 3000 });
  });
});

describe("InspectionPage: checklists guardados en el móvil", () => {
  it("con la lista del servidor, conserva solo los de las inspecciones activas", async () => {
    api.get.mockResolvedValueOnce({
      data: [
        { id: 5, estado: "EN_PROGRESO", propiedad_nombre: "Piso Centro" },
        { id: 6, estado: "COMPLETADA", propiedad_nombre: "Ático" },
        { id: 7, estado: "PENDIENTE", propiedad_nombre: "Casa" },
      ],
    });
    render(<InspectionPage />);
    await waitFor(() => expect(offline.keepOnlyChecklists).toHaveBeenCalledWith([5, 7]));
  });

  it("sin red no borra ninguno: hacen falta para seguir trabajando", async () => {
    api.get.mockRejectedValueOnce(new Error("Network Error"));
    render(<InspectionPage />);
    expect(await screen.findByText(/No se pudieron cargar las inspecciones/)).toBeTruthy();
    expect(offline.keepOnlyChecklists).not.toHaveBeenCalled();
  });

  it("si el borrado falla, la lista se ve igual", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    offline.keepOnlyChecklists.mockRejectedValue(new Error("IndexedDB"));
    api.get.mockResolvedValueOnce({ data: [{ id: 5, estado: "PENDIENTE", propiedad_nombre: "Piso Centro" }] });
    render(<InspectionPage />);
    expect(await screen.findByText("Piso Centro")).toBeTruthy();
    expect(screen.queryByText(/No se pudieron cargar/)).toBeNull();
  });
});

describe("InspectionPage: sincronizar al volver a la app (#15)", () => {
  it("al volver a primer plano sube lo pendiente; al irse no", async () => {
    offline.getRejectedEvidences.mockResolvedValue([]);
    const { unmount } = render(<InspectionPage />);
    await waitFor(() => expect(offline.syncPendingEvidences).toHaveBeenCalledTimes(1));
    expect(offline.syncPendingMarcas).toHaveBeenCalledTimes(1);

    cambiarVisibilidad("hidden");
    expect(offline.syncPendingEvidences).toHaveBeenCalledTimes(1);

    cambiarVisibilidad("visible");
    await waitFor(() => expect(offline.syncPendingEvidences).toHaveBeenCalledTimes(2));
    expect(offline.syncPendingMarcas).toHaveBeenCalledTimes(2);

    unmount();
    cambiarVisibilidad("visible");
    expect(offline.syncPendingEvidences).toHaveBeenCalledTimes(2);
  });
});

describe("InspectionPage: corregir la descripción de una foto rechazada", () => {
  const porDescripcion = {
    ...rechazada,
    description: "Grieta\u200b en la pared",
    motivo: "descripcion no puede contener caracteres de control, invisibles ni de dirección del texto.",
  };
  const otra = { ...porDescripcion, id: 4, room: "Baño", description: "Otra" };
  const pendiente = () => {
    let resolver;
    const promesa = new Promise((r) => {
      resolver = r;
    });
    return [promesa, resolver];
  };
  const abrir = async (fotos = [porDescripcion], cual = /Corregir descripción de la foto 1 de \d \(Cocina\)/) => {
    offline.getRejectedEvidences.mockResolvedValue(fotos);
    render(<InspectionPage />);
    await userEvent.click(await screen.findByRole("button", { name: cual }));
    return screen.getByRole("textbox", { name: /Descripción de la foto 1 de \d \(Cocina\)/ });
  };
  const guardar = () => userEvent.click(screen.getByRole("button", { name: /^Guardar y reenviar la foto 1/ }));

  it("abre el campo con la descripción sin caracteres invisibles, con el foco y avisando", async () => {
    const campo = await abrir();
    expect(campo.value).toBe("Grieta en la pared");
    expect(document.activeElement).toBe(campo);
    expect(screen.getByText(/Se han quitado caracteres invisibles/)).toBeTruthy();
    expect(screen.getByText("18 de 1000 caracteres")).toBeTruthy();
  });

  it("el contador cuenta como el servidor: un emoji es un carácter", async () => {
    await abrir([{ ...porDescripcion, description: "👍" }]);
    expect(screen.getByText("1 de 1000 caracteres")).toBeTruthy();
  });

  it("sin nada que limpiar no avisa", async () => {
    await abrir([{ ...porDescripcion, description: "Limpia" }]);
    expect(screen.queryByText(/Se han quitado caracteres invisibles/)).toBeNull();
  });

  it("guardar y reenviar la devuelve a la cola con la descripción nueva y sincroniza", async () => {
    const campo = await abrir();
    await waitFor(() => expect(offline.syncPendingEvidences).toHaveBeenCalledTimes(1));
    await userEvent.clear(campo);
    await userEvent.type(campo, "Grieta corregida");

    offline.getRejectedEvidences.mockResolvedValue([]);
    await guardar();

    expect(offline.reintentarEvidencia).toHaveBeenCalledWith(3, { description: "Grieta corregida" });
    await waitFor(() => expect(offline.syncPendingEvidences).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.queryByRole("textbox")).toBeNull());
    // Era la última: el foco va al encabezado de la pantalla
    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1, name: "Mis inspecciones" })),
    );
  });

  it("lo invisible pegado al editar también se quita antes de guardar", async () => {
    const campo = await abrir();
    fireEvent.change(campo, { target: { value: "Pegado\u202e raro\u0000" } });
    await guardar();
    expect(offline.reintentarEvidencia).toHaveBeenCalledWith(3, { description: "Pegado raro" });
  });

  it("si es demasiado larga, lo dice antes que el contador y no la reenvía", async () => {
    const campo = await abrir([{ ...porDescripcion, description: "x".repeat(1001) }]);
    await guardar();

    expect(offline.reintentarEvidencia).not.toHaveBeenCalled();
    expect(campo.getAttribute("aria-invalid")).toBe("true");
    const error = screen.getByText(/no puede tener más de 1000 caracteres/);
    expect(campo.getAttribute("aria-describedby").split(" ")[0]).toBe(error.id);
    expect(document.activeElement).toBe(campo);
  });

  it("no se envía dos veces con un doble toque", async () => {
    const [promesa, resolver] = pendiente();
    offline.reintentarEvidencia.mockReturnValue(promesa);
    await abrir();
    await guardar();
    expect(screen.getByRole("button", { name: /^Guardar y reenviar/ }).disabled).toBe(true);
    await userEvent.click(screen.getByRole("button", { name: /^Guardar y reenviar/ }));
    // Un envío que no pasa por el botón (p. ej. el teclado) tampoco repite
    fireEvent.submit(screen.getByRole("textbox").closest("form"));
    resolver();

    await waitFor(() => expect(screen.queryByRole("textbox")).toBeNull());
    expect(offline.reintentarEvidencia).toHaveBeenCalledTimes(1);
  });

  it("al terminar de guardar una no cierra la de otra foto que se abrió mientras", async () => {
    const [promesa, resolver] = pendiente();
    offline.reintentarEvidencia.mockReturnValue(promesa);
    await abrir([porDescripcion, otra]);
    await guardar();
    await userEvent.click(screen.getByRole("button", { name: /Corregir descripción de la foto 2 de 2 \(Baño\)/ }));

    offline.getRejectedEvidences.mockResolvedValue([otra]);
    resolver();

    await waitFor(() => expect(offline.syncPendingEvidences).toHaveBeenCalledTimes(2));
    expect(screen.getByRole("textbox", { name: /Descripción de la foto 1 de 1 \(Baño\)/ }).value).toBe("Otra");
  });

  it("si la foto sale de la lista, la corrección se olvida y no reaparece al volver", async () => {
    await abrir();
    await waitFor(() => expect(offline.syncPendingEvidences).toHaveBeenCalledTimes(1));
    offline.getRejectedEvidences.mockResolvedValueOnce([]).mockResolvedValue([porDescripcion]);
    offline.syncPendingEvidences.mockResolvedValue({
      ...sinNada,
      total: 1,
      rejected: [{ id: 3, inspectionId: 5, room: "Cocina", motivo: porDescripcion.motivo }],
    });
    await userEvent.click(screen.getByRole("button", { name: /Reintentar la foto 1 de 1/ }));

    await waitFor(() => expect(offline.getRejectedEvidences).toHaveBeenCalledTimes(3));
    expect(await screen.findByRole("button", { name: /Corregir descripción de la foto 1 de 1/ })).toBeTruthy();
    expect(screen.queryByRole("textbox")).toBeNull();
  });

  it("cancelar la cierra sin tocar nada y devuelve el foco al botón", async () => {
    await abrir();
    await userEvent.click(screen.getByRole("button", { name: /^Cancelar la corrección de la foto 1 de 1 \(Cocina\)/ }));

    expect(screen.queryByRole("textbox")).toBeNull();
    expect(offline.reintentarEvidencia).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: /Corregir descripción de la foto 1 de 1/ }),
    );
  });

  it("si no se puede guardar en el móvil, lo dice dentro del formulario y lo vuelve a decir al repetir", async () => {
    offline.reintentarEvidencia.mockRejectedValueOnce(new Error("IndexedDB cerrada"));
    await abrir();
    await guardar();

    const formulario = screen.getByRole("textbox").closest("form");
    const aviso = within(formulario).getByRole("alert");
    await waitFor(() => expect(aviso.textContent).toMatch(/No se pudo reenviar la foto/));

    // El segundo intento vacía el aviso: si vuelve a fallar, cambia y se anuncia otra vez
    const [promesa] = pendiente();
    offline.reintentarEvidencia.mockReturnValue(promesa);
    await guardar();
    expect(aviso.textContent).toBe("");
    expect(screen.getByRole("textbox")).toBeTruthy();
  });

  it("una foto de un punto del checklist no tiene descripción que corregir", async () => {
    offline.getRejectedEvidences.mockResolvedValue([{ ...porDescripcion, punto: 7 }]);
    render(<InspectionPage />);
    await screen.findByRole("button", { name: /Reintentar la foto 1 de 1/ });
    expect(screen.queryByRole("button", { name: /Corregir descripción/ })).toBeNull();
  });
});

describe("InspectionPage: entrada y salida", () => {
  it("la tarjeta dice si es de entrada o de salida; sin tipo, nada", async () => {
    offline.getRejectedEvidences.mockResolvedValue([]);
    api.get.mockResolvedValueOnce({
      data: [
        { id: 5, estado: "PENDIENTE", propiedad_nombre: "Piso Centro", kind: "CHECK_OUT" },
        { id: 6, estado: "PENDIENTE", propiedad_nombre: "Casa" },
      ],
    });
    render(<InspectionPage />);
    expect(within(await screen.findByRole("button", { name: /Piso Centro/ })).getByText("Salida")).toBeTruthy();
    expect(within(screen.getByRole("button", { name: /Casa/ })).queryByText(/Entrada|Salida/)).toBeNull();
  });
});
