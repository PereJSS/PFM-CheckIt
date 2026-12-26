// @vitest-environment jsdom
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../services/offline", () => ({ getQueueCounts: vi.fn(), suscribirColaFotos: vi.fn() }));

const offline = await import("../../services/offline");
const { trackWork } = await import("../../services/workInProgress");
const { default: SyncStatusBar } = await import("../SyncStatusBar");

const NONE = { photos: 0, marks: 0, rejected: 0 };
let notifyQueue;
let unsubscribe;
let online;

beforeEach(() => {
  vi.clearAllMocks();
  online = true;
  vi.spyOn(navigator, "onLine", "get").mockImplementation(() => online);
  offline.getQueueCounts.mockResolvedValue(NONE);
  unsubscribe = vi.fn();
  offline.suscribirColaFotos.mockImplementation((listener) => {
    notifyQueue = listener;
    return unsubscribe;
  });
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const setOnline = (value) =>
  act(async () => {
    online = value;
    window.dispatchEvent(new Event(value ? "online" : "offline"));
  });

describe("SyncStatusBar", () => {
  it("no dice «Todo subido» antes de saberlo", async () => {
    let resolve;
    offline.getQueueCounts.mockReturnValue(new Promise((r) => (resolve = r)));
    render(<SyncStatusBar />);
    expect(screen.queryByText("Todo subido")).toBeNull();
    await act(async () => resolve(NONE));
    expect(screen.getByText("Todo subido")).toBeTruthy();
  });

  it.each([
    [{ photos: 1 }, "1 foto por subir"],
    [{ photos: 2 }, "2 fotos por subir"],
    [{ marks: 1 }, "1 marca por subir"],
    [{ photos: 2, marks: 3 }, "2 fotos y 3 marcas por subir"],
    [{ rejected: 1 }, "1 foto rechazada: revísala"],
    [{ rejected: 2 }, "2 fotos rechazadas: revísalas"],
    [{ photos: 1, rejected: 2 }, "1 foto por subir · 2 rechazadas: revísalas"],
  ])("%o: «%s»", async (counts, text) => {
    offline.getQueueCounts.mockResolvedValue({ ...NONE, ...counts });
    render(<SyncStatusBar />);
    expect(await screen.findByText(text)).toBeTruthy();
    expect(screen.queryByText("Todo subido")).toBeNull();
  });

  it("sin red dice lo que queda en el móvil, lo anuncia y se recupera al volver", async () => {
    offline.getQueueCounts.mockResolvedValue({ ...NONE, photos: 3 });
    render(<SyncStatusBar />);
    await screen.findByText("3 fotos por subir");
    await setOnline(false);
    expect(screen.getByText("Sin conexión · 3 fotos en el móvil")).toBeTruthy();
    expect(screen.getByRole("status").textContent).toBe("Sin conexión.");
    await setOnline(true);
    expect(screen.getByText("3 fotos por subir")).toBeTruthy();
    expect(screen.getByRole("status").textContent).toBe("Conexión recuperada.");
  });

  it("sin red también avisa de las rechazadas", async () => {
    online = false;
    offline.getQueueCounts.mockResolvedValue({ ...NONE, rejected: 1 });
    render(<SyncStatusBar />);
    expect(await screen.findByText("Sin conexión · 1 rechazada: revísala")).toBeTruthy();
  });

  it("sin red y sin nada pendiente lo dice", async () => {
    online = false;
    render(<SyncStatusBar />);
    expect(await screen.findByText("Sin conexión · nada pendiente de subir")).toBeTruthy();
  });

  it("si no puede leer lo guardado, no dice «Todo subido»", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    offline.getQueueCounts.mockRejectedValue(new Error("IndexedDB"));
    render(<SyncStatusBar />);
    // A la vista y en la región que se anuncia
    expect(await screen.findAllByText("No se pudo comprobar lo guardado en el móvil")).toHaveLength(2);
    expect(screen.queryByText("Todo subido")).toBeNull();
  });

  it("se actualiza con cada foto de la cola y al cambiar refreshKey", async () => {
    const { rerender, unmount } = render(<SyncStatusBar refreshKey={0} />);
    await screen.findByText("Todo subido");
    offline.getQueueCounts.mockResolvedValue({ ...NONE, photos: 1 });
    act(() => notifyQueue({ id: 1, estado: "pendiente" }));
    expect(await screen.findByText("1 foto por subir")).toBeTruthy();
    offline.getQueueCounts.mockResolvedValue({ ...NONE, photos: 1, marks: 1 });
    rerender(<SyncStatusBar refreshKey={1} />);
    expect(await screen.findByText("1 foto y 1 marca por subir")).toBeTruthy();
    unmount();
    expect(unsubscribe).toHaveBeenCalled();
  });

  it("una lectura antigua que llega tarde no pisa a la nueva", async () => {
    let resolveOld;
    offline.getQueueCounts.mockReturnValueOnce(new Promise((r) => (resolveOld = r)));
    render(<SyncStatusBar />);
    offline.getQueueCounts.mockResolvedValue({ ...NONE, photos: 2 });
    act(() => notifyQueue({ id: 1, estado: "pendiente" }));
    await screen.findByText("2 fotos por subir");
    await act(async () => resolveOld(NONE));
    await waitFor(() => expect(screen.getByText("2 fotos por subir")).toBeTruthy());
  });

  it("con una marca o una foto en camino no dice «Todo subido» hasta volver a leer", async () => {
    render(<SyncStatusBar />);
    await screen.findByText("Todo subido");
    let finish;
    let work;
    act(() => {
      work = trackWork(new Promise((_, reject) => (finish = reject)));
    });
    work.catch(() => {});
    expect(screen.getByText("Guardando…")).toBeTruthy();
    let resolveRead;
    offline.getQueueCounts.mockReturnValue(new Promise((r) => (resolveRead = r)));
    await act(async () => finish(new Error("sin red")));
    expect(screen.queryByText("Todo subido")).toBeNull();
    await act(async () => resolveRead({ ...NONE, marks: 1 }));
    expect(screen.getByText("1 marca por subir")).toBeTruthy();
  });

  it("al volver a la app lo lee otra vez: otra pestaña ha podido guardar algo", async () => {
    render(<SyncStatusBar />);
    await screen.findByText("Todo subido");
    offline.getQueueCounts.mockResolvedValue({ ...NONE, photos: 1 });
    act(() => void document.dispatchEvent(new Event("visibilitychange")));
    expect(await screen.findByText("1 foto por subir")).toBeTruthy();
  });

  it("anuncia que no se pudo comprobar lo guardado", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    render(<SyncStatusBar />);
    await screen.findByText("Todo subido");
    offline.getQueueCounts.mockRejectedValue(new Error("IndexedDB"));
    await act(async () => notifyQueue({ id: 1, estado: "pendiente" }));
    expect(screen.getByRole("status").textContent).toMatch(/No se pudo comprobar/);
  });
});

describe("SyncStatusBar: ir a las fotos rechazadas", () => {
  it.each([
    [{ rejected: 1 }, "1 foto rechazada: revísala"],
    [{ photos: 1, rejected: 2 }, "1 foto por subir · 2 rechazadas: revísalas"],
    [{ marks: 1, rejected: 1 }, "1 marca por subir · 1 rechazada: revísala"],
  ])("%o: al tocar la franja avisa a la pantalla", async (counts, name) => {
    const onReviewRejected = vi.fn();
    offline.getQueueCounts.mockResolvedValue({ ...NONE, ...counts });
    render(<SyncStatusBar onReviewRejected={onReviewRejected} />);
    await userEvent.click(await screen.findByRole("button", { name }));
    expect(onReviewRejected).toHaveBeenCalledTimes(1);
  });

  it("también sin red, y el botón es el mismo: no se pierde el foco", async () => {
    offline.getQueueCounts.mockResolvedValue({ ...NONE, rejected: 1 });
    render(<SyncStatusBar onReviewRejected={vi.fn()} />);
    const button = await screen.findByRole("button");
    button.focus();
    await setOnline(false);
    expect(document.activeElement).toBe(button);
    expect(button.textContent).toBe("Sin conexión · 1 rechazada: revísala");
  });

  it("sin rechazadas no hay nada que tocar", async () => {
    offline.getQueueCounts.mockResolvedValue({ ...NONE, photos: 1 });
    render(<SyncStatusBar onReviewRejected={vi.fn()} />);
    await screen.findByText("1 foto por subir");
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("si no se puede leer el móvil, no ofrece revisarlas", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    offline.getQueueCounts.mockResolvedValueOnce({ ...NONE, rejected: 1 }).mockRejectedValue(new Error("IndexedDB"));
    render(<SyncStatusBar onReviewRejected={vi.fn()} />);
    await screen.findByRole("button");
    await act(async () => notifyQueue({ estado: "subida" }));
    expect(screen.queryByRole("button")).toBeNull();
  });
});
