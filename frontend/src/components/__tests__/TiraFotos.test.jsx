// @vitest-environment jsdom
import { act, cleanup, render, renderHook, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// Tira de fotos (PWA, sesión 3): miniaturas de lo que el operario ha hecho, con el estado
// de cada foto en la cola (en el móvil, subiendo, subida, rechazada).

let oyente = null;
vi.mock("../../services/offline", () => ({
  getFotosLocales: vi.fn(),
  suscribirColaFotos: vi.fn((fn) => {
    oyente = fn;
    return () => {
      oyente = null;
    };
  }),
}));

const offline = await import("../../services/offline");
const { default: TiraFotos } = await import("../TiraFotos");
const { useFotosLocales } = await import("../../hooks/useFotosLocales");

const MINI = new Blob(["mini"], { type: "image/jpeg" });
let urls;

beforeEach(() => {
  vi.clearAllMocks();
  oyente = null;
  urls = 0;
  URL.createObjectURL = vi.fn(() => `blob:mini-${++urls}`);
  URL.revokeObjectURL = vi.fn();
  offline.getFotosLocales.mockResolvedValue([]);
});
afterEach(cleanup);

describe("TiraFotos", () => {
  it("enseña cada miniatura con su estado en texto, no solo en color", () => {
    render(
      <TiraFotos
        etiqueta="Fotos de Encimera"
        fotos={[
          { id: 1, url: "blob:a", estado: "subida" },
          { id: 2, url: "blob:b", estado: "subiendo" },
          { id: 3, url: null, estado: "pendiente" },
          { id: 4, url: "blob:d", estado: "rechazada", motivo: "No válida." },
        ]}
      />,
    );
    const lista = screen.getByRole("list", { name: "Fotos de Encimera" });
    // role=list explícito: con los estilos de Tailwind, VoiceOver deja de anunciarla
    expect(lista.getAttribute("role")).toBe("list");
    expect(screen.getByRole("img", { name: "Foto 1: subida" }).getAttribute("src")).toBe("blob:a");
    expect(screen.getByRole("img", { name: "Foto 2: subiendo" })).toBeTruthy();
    // Sin miniatura (navegador sin soporte): icono con el mismo nombre accesible
    expect(screen.getByRole("img", { name: "Foto 3: guardada en el móvil" })).toBeTruthy();
    expect(screen.getByRole("img", { name: "Foto 4: rechazada. No válida." })).toBeTruthy();
    expect(screen.getByText("Rechazada")).toBeTruthy();
  });

  it("sin fotos no pinta nada", () => {
    const { container } = render(<TiraFotos etiqueta="x" fotos={[]} />);
    expect(container.innerHTML).toBe("");
  });
});

describe("useFotosLocales", () => {
  it("al abrir lee las fotos de la inspección que siguen en el móvil", async () => {
    offline.getFotosLocales.mockResolvedValue([
      { id: 1, punto: 10, room: "Cocina", miniatura: MINI },
      { id: 2, punto: null, room: "Baño", rechazada: true, motivo: "x" },
    ]);
    const { result } = renderHook(() => useFotosLocales(5, 0));
    await waitFor(() => expect(result.current.fotos).toHaveLength(2));
    expect(offline.getFotosLocales).toHaveBeenCalledWith(5);
    expect(result.current.fotos[0]).toMatchObject({ id: 1, punto: 10, url: "blob:mini-1", estado: "pendiente" });
    expect(result.current.fotos[1]).toMatchObject({ id: 2, punto: null, url: null, estado: "rechazada", motivo: "x" });
  });

  it("añade la foto recién guardada y sigue su estado en la cola", async () => {
    const { result } = renderHook(() => useFotosLocales(5, 0));
    await waitFor(() => expect(oyente).toBeTruthy());
    act(() => result.current.anadir({ id: 7, punto: null, room: "Cocina", miniatura: MINI }));
    expect(result.current.fotos[0]).toMatchObject({ id: 7, estado: "pendiente" });
    act(() => oyente({ id: 7, estado: "subiendo" }));
    expect(result.current.fotos[0].estado).toBe("subiendo");
    act(() => oyente({ id: 7, estado: "subida" }));
    expect(result.current.fotos[0].estado).toBe("subida");
  });

  it("un aviso que llega antes de añadir la foto no se pierde", async () => {
    const { result } = renderHook(() => useFotosLocales(5, 0));
    await waitFor(() => expect(oyente).toBeTruthy());
    act(() => oyente({ id: 7, estado: "subiendo" }));
    act(() => result.current.anadir({ id: 7, punto: null, room: "Cocina" }));
    expect(result.current.fotos[0].estado).toBe("subiendo");
  });

  it("una descartada desaparece y suelta su miniatura", async () => {
    const { result } = renderHook(() => useFotosLocales(5, 0));
    await waitFor(() => expect(oyente).toBeTruthy());
    act(() => result.current.anadir({ id: 7, punto: null, room: "Cocina", miniatura: MINI }));
    act(() => oyente({ id: 7, estado: "descartada" }));
    expect(result.current.fotos).toEqual([]);
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:mini-1");
  });

  it("al releer conserva las ya subidas y quita las que ya no están", async () => {
    const { result, rerender } = renderHook(({ recarga }) => useFotosLocales(5, recarga), {
      initialProps: { recarga: 0 },
    });
    await waitFor(() => expect(oyente).toBeTruthy());
    act(() => {
      result.current.anadir({ id: 7, punto: null, room: "A", miniatura: MINI });
      result.current.anadir({ id: 8, punto: null, room: "B", miniatura: MINI });
    });
    act(() => oyente({ id: 7, estado: "subida" }));
    offline.getFotosLocales.mockResolvedValue([]);
    rerender({ recarga: 1 });
    await waitFor(() => expect(result.current.fotos.map((f) => f.id)).toEqual([7]));
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:mini-2");
  });

  it("al cerrar suelta todas las miniaturas y deja de escuchar la cola", async () => {
    const { result, unmount } = renderHook(() => useFotosLocales(5, 0));
    await waitFor(() => expect(oyente).toBeTruthy());
    act(() => result.current.anadir({ id: 7, punto: null, room: "A", miniatura: MINI }));
    unmount();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:mini-1");
    expect(oyente).toBeNull();
  });

  it("si no se puede leer el móvil, sigue con lo que tiene y lo dice", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    offline.getFotosLocales.mockRejectedValue(new Error("IndexedDB"));
    const { result } = renderHook(() => useFotosLocales(5, 0));
    await waitFor(() => expect(result.current.errorLectura).toBe(true));
    expect(result.current.fotos).toEqual([]);
  });

  it("guarda el id que le dio el servidor al subirla", async () => {
    const { result } = renderHook(() => useFotosLocales(5, 0));
    await waitFor(() => expect(oyente).toBeTruthy());
    act(() => result.current.anadir({ id: 7, punto: 10, room: "A" }));
    act(() => oyente({ id: 7, estado: "subida", respuesta: { id: 501 } }));
    expect(result.current.fotos[0]).toMatchObject({ estado: "subida", servidorId: 501 });
  });

  it("carrera: una foto añadida mientras se lee el móvil no desaparece", async () => {
    let soltarLectura;
    const { result, rerender } = renderHook(({ recarga }) => useFotosLocales(5, recarga), {
      initialProps: { recarga: 0 },
    });
    await waitFor(() => expect(oyente).toBeTruthy());
    offline.getFotosLocales.mockImplementation(() => new Promise((r) => (soltarLectura = r)));
    rerender({ recarga: 1 }); // empieza a leer
    act(() => result.current.anadir({ id: 9, punto: null, room: "A", miniatura: MINI }));
    await act(async () => soltarLectura([])); // la lectura no la tenía todavía
    expect(result.current.fotos.map((f) => f.id)).toEqual([9]);
    expect(URL.revokeObjectURL).not.toHaveBeenCalled();
  });

  it("carrera: una foto ya subida mientras se lee no vuelve a «en el móvil»", async () => {
    let soltarLectura;
    const { result, rerender } = renderHook(({ recarga }) => useFotosLocales(5, recarga), {
      initialProps: { recarga: 0 },
    });
    await waitFor(() => expect(oyente).toBeTruthy());
    act(() => result.current.anadir({ id: 9, punto: null, room: "A" }));
    offline.getFotosLocales.mockImplementation(() => new Promise((r) => (soltarLectura = r)));
    rerender({ recarga: 1 });
    act(() => oyente({ id: 9, estado: "subida" }));
    await act(async () => soltarLectura([{ id: 9, punto: null, room: "A" }])); // leída antes de subirse
    expect(result.current.fotos[0].estado).toBe("subida");
  });

  it("si la foto se guarda cuando el formulario ya se cerró, no crea la miniatura", async () => {
    const { result, unmount } = renderHook(() => useFotosLocales(5, 0));
    await waitFor(() => expect(oyente).toBeTruthy());
    const anadir = result.current.anadir;
    unmount();
    anadir({ id: 7, punto: null, room: "A", miniatura: MINI });
    expect(URL.createObjectURL).not.toHaveBeenCalled();
  });

  it("si no se puede crear la miniatura, la foto sale con icono", async () => {
    URL.createObjectURL = vi.fn(() => {
      throw new Error("sin memoria");
    });
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const { result } = renderHook(() => useFotosLocales(5, 0));
    await waitFor(() => expect(oyente).toBeTruthy());
    act(() => result.current.anadir({ id: 7, punto: null, room: "A", miniatura: MINI }));
    expect(result.current.fotos[0]).toMatchObject({ id: 7, url: null });
  });
});
