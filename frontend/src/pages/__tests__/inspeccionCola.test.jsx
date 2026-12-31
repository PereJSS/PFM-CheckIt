// @vitest-environment jsdom
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// PWA, sesión 3: el formulario guarda cada foto en la cola y la página la sube en
// segundo plano con el subidor de siempre (de una en una).

vi.mock("../../services/api", () => ({
  default: {
    get: vi.fn().mockResolvedValue({
      data: [{ id: 5, estado: "EN_PROGRESO", propiedad_nombre: "Piso Centro" }],
    }),
    post: vi.fn(),
  },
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
// El formulario se sustituye por uno que solo «guarda una foto» o «termina»
let answerLate;
vi.mock("../../components/inspectionForm", () => ({
  default: ({ onFotoGuardada, onCompleted }) => (
    <>
      <button type="button" onClick={() => onFotoGuardada?.()}>
        Guardar una foto
      </button>
      <button type="button" onClick={() => onCompleted?.()}>
        Terminar
      </button>
      <button type="button" onClick={() => (answerLate = onCompleted)}>
        Terminar tarde
      </button>
    </>
  ),
}));

const offline = await import("../../services/offline");
const { default: api } = await import("../../services/api");
const { default: InspectionPage } = await import("../inspeccion");
const { plazoSubida } = await import("../../services/formularioEvidencia");
const sinNada = { total: 0, syncedCount: 0, failedCount: 0, rejected: [] };

beforeEach(() => {
  vi.clearAllMocks();
  api.get.mockReset().mockResolvedValue({ data: [{ id: 5, estado: "EN_PROGRESO", propiedad_nombre: "Piso Centro" }] });
  offline.getQueueCounts.mockResolvedValue({ photos: 0, marks: 0, rejected: 0 });
  offline.suscribirColaFotos.mockReturnValue(() => {});
  offline.syncPendingEvidences.mockResolvedValue(sinNada);
  offline.syncPendingMarcas.mockResolvedValue(sinNada);
  offline.getRejectedEvidences.mockResolvedValue([]);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const abrirInspeccion = async () => {
  render(<InspectionPage />);
  await userEvent.click(await screen.findByRole("button", { name: /Piso Centro/ }));
  await waitFor(() => expect(offline.syncPendingEvidences).toHaveBeenCalledTimes(1)); // al montar
};

describe("InspectionPage: subida en segundo plano de cada foto guardada", () => {
  it("al guardar una foto pide subirla", async () => {
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(true);
    await abrirInspeccion();
    await userEvent.click(screen.getByRole("button", { name: "Guardar una foto" }));
    await waitFor(() => expect(offline.syncPendingEvidences).toHaveBeenCalledTimes(2));
  });

  it("sin red no lo intenta: se sube al volver la conexión", async () => {
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(true);
    await abrirInspeccion();
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
    await userEvent.click(screen.getByRole("button", { name: "Guardar una foto" }));
    expect(offline.syncPendingEvidences).toHaveBeenCalledTimes(1);
  });
});

describe("InspectionPage: resultado de cada tanda de subida", () => {
  beforeEach(() => vi.spyOn(navigator, "onLine", "get").mockReturnValue(true));

  it("la subida tiene un tiempo límite según el tamaño: una petición colgada no bloquea la cola", async () => {
    api.post.mockResolvedValue({ data: {} });
    render(<InspectionPage />);
    await waitFor(() => expect(offline.syncPendingEvidences).toHaveBeenCalled());
    const subir = offline.syncPendingEvidences.mock.calls[0][0];
    const file = new File([new Uint8Array(2_000_000)], "f.jpg", { type: "image/jpeg" });
    await subir({ inspectionId: 5, file, room: "Cocina", hash: "a".repeat(64), capturedAt: null });
    expect(api.post).toHaveBeenCalledWith("/inspecciones/5/evidencias/", expect.any(FormData), {
      timeout: plazoSubida(2_000_000),
    });
    expect(plazoSubida(0)).toBeGreaterThanOrEqual(60000);
    expect(plazoSubida(8_000_000)).toBeGreaterThan(plazoSubida(1_000_000));
  });

  it("quien se sumó a una tanda (null) no hace nada", async () => {
    offline.syncPendingEvidences.mockResolvedValue(null);
    render(<InspectionPage />);
    await waitFor(() => expect(offline.syncPendingEvidences).toHaveBeenCalled());
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("anuncia las fotos subidas y los avisos del servidor", async () => {
    offline.syncPendingEvidences.mockResolvedValue({
      ...sinNada,
      total: 2,
      syncedCount: 2,
      avisos: [{ id: 1, room: "Cocina", aviso: "El sello de tiempo llegará más tarde." }],
    });
    render(<InspectionPage />);
    const estado = await screen.findByText(/2 fotos subidas/);
    expect(estado.closest('[role="status"]')).toBeTruthy();
    expect(screen.getByText(/Cocina: El sello de tiempo llegará más tarde/)).toBeTruthy();
  });

  it("si una vuelta falla a mitad, avisa y aun así refleja lo subido", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    offline.syncPendingEvidences.mockResolvedValue({ ...sinNada, total: 1, syncedCount: 1, error: new Error("IndexedDB") });
    render(<InspectionPage />);
    expect(await screen.findByText(/1 foto subida/)).toBeTruthy();
    expect(screen.getByText(/No se pudieron subir todas las fotos guardadas/)).toBeTruthy();
  });

  // 30 s con una variación al azar del 20 %, para que no reintenten todos los móviles a la vez
  it.each([
    [0, 24000],
    [0.999999, 36000],
  ])("si quedan fotos sin subir, lo vuelve a intentar al rato (azar %d)", async (chance, delay) => {
    vi.useFakeTimers();
    const random = vi.spyOn(Math, "random").mockReturnValue(chance);
    try {
      offline.syncPendingEvidences.mockResolvedValueOnce({ ...sinNada, total: 1, failedCount: 1 });
      render(<InspectionPage />);
      await act(() => vi.advanceTimersByTimeAsync(0));
      expect(screen.getByText(/1 foto pendiente de subir/)).toBeTruthy();
      await act(() => vi.advanceTimersByTimeAsync(delay - 1));
      expect(offline.syncPendingEvidences).toHaveBeenCalledTimes(1);
      await act(() => vi.advanceTimersByTimeAsync(1));
      expect(offline.syncPendingEvidences).toHaveBeenCalledTimes(2);
    } finally {
      random.mockRestore();
      vi.useRealTimers();
    }
  });
});


describe("InspectionPage: título de la pestaña", () => {
  it("en el listado dice «Mis inspecciones» y al abrir una, cuál es", async () => {
    render(<InspectionPage />);
    await waitFor(() => expect(document.title).toBe("Mis inspecciones · CheckIt"));
    await userEvent.click(await screen.findByRole("button", { name: /Piso Centro/ }));
    expect(document.title).toBe("Piso Centro · #5 · CheckIt");
    await userEvent.click(screen.getByRole("button", { name: /Volver/ }));
    expect(document.title).toBe("Mis inspecciones · CheckIt");
  });
});

describe("InspectionPage: encabezado mientras carga", () => {
  // Destino del foco al entrar tras «Reintentar»: tiene que estar desde el principio
  it("pinta «Mis inspecciones» y anuncia la carga antes de tener el listado", async () => {
    api.get.mockReturnValueOnce(new Promise(() => {}));
    render(<InspectionPage />);
    expect(screen.getByRole("heading", { level: 1, name: "Mis inspecciones" })).toBeTruthy();
    expect(screen.getByText(/Cargando inspecciones/).getAttribute("role")).toBe("status");
  });

  it("una inspección sin nombre de propiedad no pone «undefined» en el título", async () => {
    api.get.mockResolvedValueOnce({ data: [{ id: 9, estado: "EN_PROGRESO" }] });
    render(<InspectionPage />);
    await userEvent.click(await screen.findByRole("button", { name: /#9/ }));
    expect(document.title).toBe("Inspección · #9 · CheckIt");
  });
});

describe("InspectionPage: estado de la subida siempre visible", () => {
  it("está en el listado y dentro de una inspección", async () => {
    render(<InspectionPage />);
    expect(await screen.findByText("Todo subido")).toBeTruthy();
    await userEvent.click(await screen.findByRole("button", { name: /Piso Centro/ }));
    expect(screen.getByText("Todo subido")).toBeTruthy();
  });

  it("se vuelve a leer al terminar de sincronizar las marcas", async () => {
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(true);
    let finish;
    offline.syncPendingMarcas.mockReturnValue(new Promise((r) => (finish = r)));
    offline.getQueueCounts.mockResolvedValue({ photos: 0, marks: 1, rejected: 0 });
    render(<InspectionPage />);
    expect(await screen.findByText("1 marca por subir")).toBeTruthy();
    offline.getQueueCounts.mockResolvedValue({ photos: 0, marks: 0, rejected: 0 });
    finish({ ...sinNada, total: 1, syncedCount: 1 });
    expect(await screen.findByText("Todo subido")).toBeTruthy();
  });
});

describe("InspectionPage: foco al abrir una inspección y al volver", () => {
  it("al abrir va al título; al volver, a la tarjeta de esa inspección; al cargar no se mueve", async () => {
    render(<InspectionPage />);
    await userEvent.click(await screen.findByRole("button", { name: /Piso Centro/ }));
    expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1, name: /Piso Centro #5/ }));
    await userEvent.click(screen.getByRole("button", { name: /Volver/ }));
    expect(document.activeElement).toBe(screen.getByRole("button", { name: /Piso Centro/ }));
    cleanup();
    render(<InspectionPage />);
    await screen.findByRole("button", { name: /Piso Centro/ });
    expect(document.activeElement).toBe(document.body);
  });
});

describe("InspectionPage: al finalizar una inspección", () => {
  const TWO = [
    { id: 5, estado: "EN_PROGRESO", propiedad_nombre: "Piso Centro" },
    { id: 6, estado: "PENDIENTE", propiedad_nombre: "Ático Mar" },
  ];
  const finish = async () => {
    api.get.mockResolvedValueOnce({ data: TWO });
    render(<InspectionPage />);
    await userEvent.click(await screen.findByRole("button", { name: /Piso Centro/ }));
  };

  it("vuelve al listado sin ella, lo dice y lleva el foco al título", async () => {
    await finish();
    api.get.mockReturnValueOnce(new Promise(() => {})); // el listado nuevo aún no ha llegado
    await userEvent.click(screen.getByRole("button", { name: "Terminar" }));
    const notice = screen.getByText("Inspección finalizada: Piso Centro (#5).");
    expect(notice.closest('[role="status"]')).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Piso Centro/ })).toBeNull();
    expect(screen.getByRole("button", { name: /Ático Mar/ })).toBeTruthy();
    expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1, name: "Mis inspecciones" }));
  });

  it("una subida posterior no borra el aviso; abrir otra inspección sí", async () => {
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(true);
    await finish();
    api.get.mockResolvedValue({ data: [TWO[1]] });
    await userEvent.click(screen.getByRole("button", { name: "Terminar" }));
    offline.syncPendingEvidences.mockResolvedValue({ ...sinNada, total: 1, syncedCount: 1 });
    window.dispatchEvent(new Event("online"));
    await screen.findByText("1 foto subida.");
    expect(screen.getByText(/Inspección finalizada/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: /Ático Mar/ }));
    expect(screen.queryByText(/Inspección finalizada/)).toBeNull();
  });

  it("un listado pedido antes de finalizar no la devuelve a la lista", async () => {
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(true);
    await finish();
    let answerOld;
    api.get.mockReturnValueOnce(new Promise((resolve) => (answerOld = resolve)));
    offline.syncPendingEvidences.mockResolvedValueOnce({ ...sinNada, total: 1, syncedCount: 1 });
    await userEvent.click(screen.getByRole("button", { name: "Guardar una foto" }));
    await screen.findByText("1 foto subida.");
    api.get.mockResolvedValueOnce({ data: [TWO[1]] });
    await userEvent.click(screen.getByRole("button", { name: "Terminar" }));
    await act(async () => answerOld({ data: TWO }));
    expect(screen.queryByRole("button", { name: /Piso Centro/ })).toBeNull();
    expect(screen.getByRole("button", { name: /Ático Mar/ })).toBeTruthy();
  });

  it("si mientras se cerraba se abrió otra, no la cierra", async () => {
    await finish();
    api.get.mockResolvedValue({ data: TWO });
    await userEvent.click(screen.getByRole("button", { name: "Terminar tarde" }));
    await userEvent.click(screen.getByRole("button", { name: /Volver/ }));
    await userEvent.click(await screen.findByRole("button", { name: /Ático Mar/ }));
    await act(async () => answerLate());
    expect(screen.getByText("Inspección finalizada: Piso Centro (#5).")).toBeTruthy();
    expect(screen.getByRole("heading", { level: 1, name: /Ático Mar/ })).toBeTruthy();
  });

  it("si el listado nuevo falla, lo dice sin esconder las que quedan, y se recupera", async () => {
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(true);
    await finish();
    api.get.mockRejectedValueOnce(new Error("sin red"));
    await userEvent.click(screen.getByRole("button", { name: "Terminar" }));
    expect(await screen.findByText("No se pudieron cargar las inspecciones.")).toBeTruthy();
    expect(screen.getByRole("button", { name: /Ático Mar/ })).toBeTruthy();
    api.get.mockResolvedValue({ data: [TWO[1]] });
    offline.syncPendingEvidences.mockResolvedValueOnce({ ...sinNada, total: 1, syncedCount: 1 });
    window.dispatchEvent(new Event("online"));
    await waitFor(() => expect(screen.queryByText("No se pudieron cargar las inspecciones.")).toBeNull());
  });

  it("un listado anterior que falla tarde no da error", async () => {
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(true);
    await finish();
    let failOld;
    api.get.mockReturnValueOnce(new Promise((_, reject) => (failOld = reject)));
    offline.syncPendingEvidences.mockResolvedValueOnce({ ...sinNada, total: 1, syncedCount: 1 });
    await userEvent.click(screen.getByRole("button", { name: "Guardar una foto" }));
    await screen.findByText("1 foto subida.");
    api.get.mockResolvedValueOnce({ data: [TWO[1]] });
    await userEvent.click(screen.getByRole("button", { name: "Terminar" }));
    await act(async () => failOld(new Error("tiempo agotado")));
    expect(screen.queryByText("No se pudieron cargar las inspecciones.")).toBeNull();
  });

  it("si ya se había vuelto al listado, el foco pasa de su tarjeta al título", async () => {
    await finish();
    api.get.mockResolvedValue({ data: TWO });
    await userEvent.click(screen.getByRole("button", { name: "Terminar tarde" }));
    await userEvent.click(screen.getByRole("button", { name: /Volver/ }));
    expect(document.activeElement).toBe(screen.getByRole("button", { name: /Piso Centro/ }));
    api.get.mockResolvedValue({ data: [TWO[1]] });
    await act(async () => answerLate());
    expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1, name: "Mis inspecciones" }));
  });
});

describe("InspectionPage: primera carga del listado", () => {
  it("si la adelanta otra, sigue cargando: no dice que no hay inspecciones", async () => {
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(true);
    let answerFirst;
    api.get
      .mockReturnValueOnce(new Promise((resolve) => (answerFirst = resolve)))
      .mockReturnValueOnce(new Promise(() => {}));
    offline.syncPendingEvidences.mockResolvedValueOnce({ ...sinNada, total: 1, syncedCount: 1 });
    render(<InspectionPage />);
    await screen.findByText("1 foto subida.");
    await act(async () => answerFirst({ data: [] }));
    expect(screen.getByText("Cargando inspecciones…")).toBeTruthy();
    expect(screen.queryByText(/No tienes inspecciones/)).toBeNull();
  });
});

describe("InspectionPage: de la franja a las fotos rechazadas", () => {
  const REJECTED = { id: 3, inspectionId: 5, room: "Cocina", motivo: "La imagen está dañada.", rechazada: true };
  beforeEach(() => {
    offline.getQueueCounts.mockResolvedValue({ photos: 0, marks: 0, rejected: 1 });
  });

  it("al tocarla el foco va al aviso, también dentro de una inspección", async () => {
    offline.getRejectedEvidences.mockResolvedValue([REJECTED]);
    await abrirInspeccion();
    await userEvent.click(await screen.findByRole("button", { name: "1 foto rechazada: revísala" }));
    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole("heading", { name: /no aceptó una foto guardada/ })),
    );
  });

  it("si la lista no se había podido leer, la vuelve a leer", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    offline.getRejectedEvidences.mockRejectedValueOnce(new Error("IndexedDB")).mockResolvedValue([REJECTED]);
    render(<InspectionPage />);
    await screen.findByText(/No se pudieron comprobar las fotos/);
    await userEvent.click(await screen.findByRole("button", { name: "1 foto rechazada: revísala" }));
    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole("heading", { name: /no aceptó una foto guardada/ })),
    );
  });

  it("si tampoco se pueden leer, lo repite y no mueve el foco más tarde", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(true);
    offline.getRejectedEvidences.mockRejectedValue(new Error("IndexedDB"));
    render(<InspectionPage />);
    const first = await screen.findByText(/No se pudieron comprobar las fotos/);
    const bar = await screen.findByRole("button", { name: "1 foto rechazada: revísala" });
    await userEvent.click(bar);
    await waitFor(() => expect(first.isConnected).toBe(false));
    await screen.findByText(/No se pudieron comprobar las fotos/);

    offline.getRejectedEvidences.mockResolvedValue([REJECTED]);
    offline.syncPendingEvidences.mockResolvedValueOnce({ ...sinNada, total: 1, rejected: [{ id: 3 }] });
    window.dispatchEvent(new Event("online"));
    await screen.findByRole("heading", { name: /no aceptó una foto guardada/ });
    expect(document.activeElement).toBe(bar);
  });
});

describe("InspectionPage: cabecera de la inspección abierta", () => {
  it("dice si es de entrada o de salida", async () => {
    api.get.mockResolvedValue({
      data: [{ id: 5, estado: "EN_PROGRESO", propiedad_nombre: "Piso Centro", kind: "CHECK_OUT" }],
    });
    await abrirInspeccion();
    expect(screen.getByRole("heading", { level: 1, name: /^Piso Centro #5 Tipo: ?Salida$/ })).toBeTruthy();
  });
});
