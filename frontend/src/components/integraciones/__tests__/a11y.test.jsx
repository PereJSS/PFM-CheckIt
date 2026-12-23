// @vitest-environment jsdom
// Integraciones con teclado y lector de pantalla: zonas con desplazamiento, detalle de un evento
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../../services/api", () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn() },
  apiBaseUrl: "https://api.test/api/v1",
}));

const { default: api } = await import("../../../services/api");
const { default: EventosSection } = await import("../EventosSection");
const { default: GuiaIntegrador } = await import("../GuiaIntegrador");

const EVENTO = { id: 1, tipo: "reserva", proveedor: "guesty", event_id: "evt-1", estado: "PROCESADO", recibido: "2026-12-01T10:00:00Z", inspeccion: null, error: "" };
const DETALLE = "/integraciones/eventos/1/";
const responder = (detalle) =>
  api.get.mockImplementation((url) => (url === DETALLE ? detalle() : Promise.resolve({ data: [EVENTO] })));

beforeEach(() => vi.clearAllMocks());
afterEach(cleanup);

describe("Integraciones: accesibilidad", () => {
  it("la tabla y el JSON del detalle se alcanzan con el teclado para desplazarlos", async () => {
    responder(() => Promise.resolve({ data: { payload: { data: {} }, api_key: null } }));
    render(<EventosSection />);
    const tabla = await screen.findByRole("region", { name: "Tabla de eventos recibidos" });
    expect(tabla.tabIndex).toBe(0);
    await userEvent.click(screen.getByRole("button", { name: "Detalle del evento evt-1" }));
    const json = await screen.findByRole("region", { name: "Contenido del evento evt-1" });
    expect(json.tabIndex).toBe(0);
    expect(screen.getByRole("button", { name: "Ocultar el detalle del evento evt-1" })).toBeTruthy();
  });

  it("si el detalle no carga, lo anuncia y al abrirlo de nuevo lo reintenta", async () => {
    responder(() => Promise.reject(new Error("500")));
    render(<EventosSection />);
    await userEvent.click(await screen.findByRole("button", { name: "Detalle del evento evt-1" }));
    expect((await screen.findByRole("alert")).textContent).toMatch(/No se pudo cargar el detalle/);

    responder(() => Promise.resolve({ data: { payload: { data: {} }, api_key: null } }));
    await userEvent.click(screen.getByRole("button", { name: "Ocultar el detalle del evento evt-1" }));
    await userEvent.click(screen.getByRole("button", { name: "Detalle del evento evt-1" }));
    expect(await screen.findByRole("region", { name: "Contenido del evento evt-1" })).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("los ejemplos de la guía se alcanzan con el teclado", () => {
    render(<GuiaIntegrador />);
    for (const name of ["Ejemplo del cuerpo del evento", "Ejemplo con curl"]) {
      expect(screen.getByRole("region", { name }).tabIndex).toBe(0);
    }
  });
});
