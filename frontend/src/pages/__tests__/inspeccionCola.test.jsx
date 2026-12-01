// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from "@testing-library/react";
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
  EVENTO_BD_BLOQUEADA: "checkit-bd-bloqueada",
}));
// El formulario se sustituye por uno que solo «guarda una foto»
vi.mock("../../components/inspectionForm", () => ({
  default: ({ onFotoGuardada }) => (
    <button type="button" onClick={() => onFotoGuardada?.()}>
      Guardar una foto
    </button>
  ),
}));

const offline = await import("../../services/offline");
const { default: api } = await import("../../services/api");
const { default: InspectionPage } = await import("../inspeccion");
const { plazoSubida } = await import("../../services/formularioEvidencia");
const sinNada = { total: 0, syncedCount: 0, failedCount: 0, rejected: [] };

beforeEach(() => {
  vi.clearAllMocks();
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

  it("si quedan fotos sin subir, lo vuelve a intentar al rato", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      offline.syncPendingEvidences.mockResolvedValueOnce({ ...sinNada, total: 1, failedCount: 1 });
      render(<InspectionPage />);
      await vi.waitFor(() => expect(offline.syncPendingEvidences).toHaveBeenCalledTimes(1));
      expect(await screen.findByText(/1 foto pendiente de subir/)).toBeTruthy();
      await vi.advanceTimersByTimeAsync(31000);
      expect(offline.syncPendingEvidences).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });
});

