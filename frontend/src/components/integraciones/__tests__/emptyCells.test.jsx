// @vitest-environment jsdom
// Celdas sin valor: a la vista un guion; el lector de pantalla oye qué falta.
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../../services/api", () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn() },
}));

const { default: api } = await import("../../../services/api");
const { default: DestinosWebhook } = await import("../DestinosWebhook");
const { default: EntregasWebhook } = await import("../EntregasWebhook");
const { default: EventosSection } = await import("../EventosSection");

const FECHA = "2026-12-01T10:00:00Z";

// Lo que oye el lector: el texto sin lo que lleva aria-hidden
const spoken = (el) => {
  const copy = el.cloneNode(true);
  copy.querySelectorAll('[aria-hidden="true"]').forEach((n) => n.remove());
  return copy.textContent.trim();
};
const cellsOf = async (text) => within((await screen.findByText(text)).closest("tr")).getAllByRole("cell");

beforeEach(() => {
  vi.clearAllMocks();
  api.get.mockResolvedValue({ data: [] });
});
afterEach(cleanup);

describe("Integraciones: celdas sin valor", () => {
  it("una entrega sin inspección, código ni error lo dice con palabras", async () => {
    api.get.mockResolvedValue({
      data: [{ id: 1, entrega_id: "e1", evento: "ping", inspeccion: null, destino_url: "https://e.es/h", estado: "PENDIENTE", intentos: 0, ultimo_codigo: null, creada: FECHA, error: "" }],
    });
    render(<EntregasWebhook destinos={[]} />);
    const cells = await cellsOf("https://e.es/h");
    expect(spoken(cells[0])).toBe("pingSin inspección");
    expect(spoken(cells[4])).toBe("Sin dato");
    expect(spoken(cells[6])).toBe("Sin error");
    expect(cells[4].textContent).toContain("—");
  });

  it("una entrega con valores no añade nada", async () => {
    api.get.mockResolvedValue({
      data: [{ id: 1, entrega_id: "e1", evento: "ping", inspeccion: 12, destino_url: "https://e.es/h", estado: "FALLIDA", intentos: 1, ultimo_codigo: 500, creada: FECHA, error: "HTTP 500" }],
    });
    render(<EntregasWebhook destinos={[]} />);
    const cells = await cellsOf("https://e.es/h");
    expect(cells[0].textContent).toBe("pingInspección #12");
    expect(cells[4].textContent).toBe("500");
    expect(cells[6].textContent).toBe("HTTP 500");
  });

  it("un evento sin inspección ni error lo dice con palabras", async () => {
    api.get.mockResolvedValue({
      data: [{ id: 1, tipo: "reserva", proveedor: "guesty", event_id: "evt-1", estado: "PROCESADO", recibido: FECHA, inspeccion: null, error: "" }],
    });
    render(<EventosSection />);
    const cells = (await cellsOf(/evt-1/)).map(spoken);
    expect(cells).toContain("Sin inspección");
    expect(cells).toContain("Sin error");
    expect(cells).not.toContain("—");
  });

  it("un destino sin prefijo del secreto lo dice con palabras", async () => {
    render(
      <DestinosWebhook
        destinos={[{ id: 1, nombre: "ERP", url: "https://e.es/h", eventos: [], secreto_prefijo: "", creado: FECHA, activo: true }]}
        cargando={false}
        error={null}
        recargar={() => {}}
      />,
    );
    expect((await cellsOf("ERP")).map(spoken)).toContain("Sin dato");
  });
});
