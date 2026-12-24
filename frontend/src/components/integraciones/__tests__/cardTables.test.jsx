// @vitest-environment jsdom
// En el móvil las tablas pasan a tarjetas con `display: block`, que borra la semántica de tabla:
// los `role` la mantienen y `data-label` pone a la vista la columna de cada celda.
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

vi.mock("../../../services/api", () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn() },
}));

const { default: api } = await import("../../../services/api");
const { default: ApiKeysSection } = await import("../ApiKeysSection");
const { default: DestinosWebhook } = await import("../DestinosWebhook");
const { default: EntregasWebhook } = await import("../EntregasWebhook");
const { default: EventosSection } = await import("../EventosSection");

const FECHA = "2026-12-01T10:00:00Z";
const DESTINO = { id: 1, nombre: "ERP", url: "https://e.es/h", eventos: [], secreto_prefijo: "", creado: FECHA, activo: true };

afterEach(cleanup);

it.each([
  ["claves de API", <ApiKeysSection />, { id: 1, nombre: "Guesty", prefijo: "ab12", creada: FECHA, revocada: false }],
  ["destinos", <DestinosWebhook destinos={[DESTINO]} cargando={false} error={null} recargar={() => {}} />, null],
  ["entregas", <EntregasWebhook destinos={[]} />, { id: 1, entrega_id: "e1", evento: "ping", destino_url: "https://e.es/h", estado: "FALLIDA", intentos: 1, creada: FECHA }],
  ["eventos recibidos", <EventosSection />, { id: 1, tipo: "reserva", proveedor: "guesty", event_id: "evt-1", estado: "PROCESADO", recibido: FECHA }],
])("tabla de %s: cada celda dice su columna y conserva su papel", async (nombre, seccion, fila) => {
  api.get.mockResolvedValue({ data: fila ? [fila] : [] });
  render(seccion);
  const zona = await screen.findByRole("region", { name: `Tabla de ${nombre}` });
  const tabla = zona.querySelector("table[role=table].card-table");
  const columnas = [...tabla.querySelectorAll("thead[role=rowgroup] > tr[role=row] > th[role=columnheader]")];
  await waitFor(() => expect(tabla.querySelector("td")).toBeTruthy());
  const celdas = [...tabla.querySelectorAll("tbody[role=rowgroup] > tr[role=row] > td[role=cell]")];
  expect(columnas.length).toBeGreaterThan(1);
  expect(celdas).toHaveLength(columnas.length);
  // La primera es el título de la tarjeta y va sin etiqueta
  expect(celdas.map((td) => td.dataset.label)).toEqual([undefined, ...columnas.slice(1).map((th) => th.textContent)]);
});
