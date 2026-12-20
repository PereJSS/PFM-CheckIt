// @vitest-environment jsdom
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../../services/checklists", () => ({
  listarPlantillas: vi.fn(),
  crearPlantilla: vi.fn(),
  guardarPlantilla: vi.fn(),
  borrarPlantilla: vi.fn(),
  duplicarPlantilla: vi.fn(),
}));

const ck = await import("../../../services/checklists");
const { default: PlantillasPanel } = await import("../PlantillasPanel");

const VIVIENDA = {
  id: 3, nombre: "Vivienda", descripcion: "", version: 2, por_defecto: true, propiedades_count: 4,
  estructura: { estancias: [{ nombre: "Cocina", puntos: [{ texto: "A", requiere_foto: false }, { texto: "B", requiere_foto: false }] }] },
};
const COCHE = { ...VIVIENDA, id: 4, nombre: "Coche", por_defecto: false, propiedades_count: 0 };

beforeEach(() => {
  vi.clearAllMocks();
  ck.listarPlantillas.mockResolvedValue([VIVIENDA, COCHE]);
  vi.spyOn(window, "confirm").mockReturnValue(true);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const fila = async (nombre) => within((await screen.findByText(nombre)).closest("li"));

describe("PlantillasPanel", () => {
  it("lista las plantillas con sus puntos, uso y la por defecto", async () => {
    render(<PlantillasPanel />);
    const vivienda = await fila("Vivienda");
    expect(vivienda.getByText("Por defecto")).toBeTruthy();
    expect(vivienda.getByText(/2 puntos · 4 propiedades/)).toBeTruthy();
    expect((await fila("Coche")).queryByText("Por defecto")).toBeNull();
  });

  it("crea una desde un modelo", async () => {
    render(<PlantillasPanel />);
    await userEvent.click(await screen.findByRole("button", { name: "Nueva plantilla" }));
    await userEvent.click(screen.getByRole("button", { name: /Vehículo/ }));
    expect(screen.getByLabelText("Nombre de la plantilla").value).toBe("Vehículo");
    expect(screen.getByLabelText("Nombre de la estancia 1").value).toBe("Exterior");
  });

  it("duplicar y marcar por defecto recargan la lista", async () => {
    ck.duplicarPlantilla.mockResolvedValue({});
    ck.guardarPlantilla.mockResolvedValue({});
    render(<PlantillasPanel />);
    await userEvent.click((await fila("Coche")).getByRole("button", { name: /^Duplicar/ }));
    expect(ck.duplicarPlantilla).toHaveBeenCalledWith(4);
    await userEvent.click((await fila("Coche")).getByRole("button", { name: /^Marcar por defecto/ }));
    expect(ck.guardarPlantilla).toHaveBeenCalledWith(4, { por_defecto: true, version: 2 });
    await waitFor(() => expect(ck.listarPlantillas).toHaveBeenCalledTimes(3));
  });

  it("borrar avisa de las propiedades que la usan", async () => {
    ck.borrarPlantilla.mockResolvedValue({});
    render(<PlantillasPanel />);
    await userEvent.click((await fila("Vivienda")).getByRole("button", { name: /^Borrar/ }));
    expect(window.confirm).toHaveBeenCalledWith(expect.stringMatching(/4 propiedades/));
    expect(ck.borrarPlantilla).toHaveBeenCalledWith(3);
  });

  it("si no se confirma, no borra", async () => {
    window.confirm.mockReturnValue(false);
    render(<PlantillasPanel />);
    await userEvent.click((await fila("Coche")).getByRole("button", { name: /^Borrar/ }));
    expect(ck.borrarPlantilla).not.toHaveBeenCalled();
  });

  it("si falla la carga lo dice", async () => {
    ck.listarPlantillas.mockRejectedValue(new Error("x"));
    render(<PlantillasPanel />);
    expect(await screen.findByText(/No se pudieron cargar las plantillas/)).toBeTruthy();
  });
});

describe("PlantillasPanel: avisos", () => {
  it("confirma lo hecho", async () => {
    ck.duplicarPlantilla.mockResolvedValue({});
    render(<PlantillasPanel />);
    await userEvent.click((await fila("Coche")).getByRole("button", { name: /^Duplicar/ }));
    expect(await screen.findByText(/Plantilla «Coche» duplicada/)).toBeTruthy();
  });

  it("un 500 no dice «rechazó la foto»", async () => {
    ck.borrarPlantilla.mockRejectedValue({ response: { status: 500, data: "<html>" } });
    render(<PlantillasPanel />);
    await userEvent.click((await fila("Coche")).getByRole("button", { name: /^Borrar/ }));
    const aviso = await screen.findByText(/No se pudo completar la acción/);
    expect(aviso.textContent).not.toMatch(/foto/);
  });
});

// Al abrir o cerrar el editor desaparece el botón pulsado: sin esto el foco caería en <body>
describe("PlantillasPanel: foco al abrir y cerrar el editor", () => {
  const titulo = (nombre) => screen.getByRole("heading", { level: 1, name: nombre });

  it("al editar, el foco va al encabezado del editor; al cancelar, vuelve a «Editar»", async () => {
    render(<PlantillasPanel />);
    await userEvent.click((await fila("Vivienda")).getByRole("button", { name: "Editar Vivienda" }));
    expect(document.activeElement).toBe(titulo("Editar la plantilla «Vivienda»"));
    // El formulario lleva el nombre del encabezado
    expect(screen.getByRole("form", { name: "Editar la plantilla «Vivienda»" })).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Cancelar" }));
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Editar Vivienda" }));
  });

  it("una nueva: el foco va a «Nueva plantilla» del editor; al cancelar, al botón que la abrió", async () => {
    render(<PlantillasPanel />);
    await userEvent.click(await screen.findByRole("button", { name: "Nueva plantilla" }));
    await userEvent.click(screen.getByRole("button", { name: /Vehículo/ }));
    expect(document.activeElement).toBe(titulo("Nueva plantilla"));
    await userEvent.click(screen.getByRole("button", { name: "Cancelar" }));
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Nueva plantilla" }));
  });

  it("al guardar una existente, tras recargar se anuncia y el foco vuelve a su «Editar»", async () => {
    ck.guardarPlantilla.mockResolvedValue({ ...COCHE, version: 3 });
    render(<PlantillasPanel />);
    await userEvent.click((await fila("Coche")).getByRole("button", { name: "Editar Coche" }));
    let devolverLista;
    ck.listarPlantillas.mockReturnValue(new Promise((r) => (devolverLista = r)));
    await userEvent.click(screen.getByRole("button", { name: "Guardar plantilla" }));
    // La región de estado ya está montada y vacía: un texto que nace con ella no se anuncia
    const estado = await screen.findByRole("status");
    expect(estado.textContent).toBe("");
    await act(async () => devolverLista([VIVIENDA, { ...COCHE, version: 3 }]));
    expect(estado.textContent).toBe("Plantilla guardada.");
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Editar Coche" }));
  });

  it("si mientras recarga el usuario ya se movió, no le roba el foco", async () => {
    ck.guardarPlantilla.mockResolvedValue({ ...COCHE, version: 3 });
    render(<PlantillasPanel />);
    await userEvent.click((await fila("Coche")).getByRole("button", { name: "Editar Coche" }));
    let devolverLista;
    ck.listarPlantillas.mockReturnValue(new Promise((r) => (devolverLista = r)));
    await userEvent.click(screen.getByRole("button", { name: "Guardar plantilla" }));
    const nueva = await screen.findByRole("button", { name: "Nueva plantilla" });
    nueva.focus();
    await act(async () => devolverLista([VIVIENDA, COCHE]));
    expect(screen.getByText("Plantilla guardada.")).toBeTruthy();
    expect(document.activeElement).toBe(nueva);
  });

  it("al abrir otra y cancelar no reaparece el «Plantilla guardada.» de antes", async () => {
    ck.guardarPlantilla.mockResolvedValue({ ...COCHE, version: 3 });
    render(<PlantillasPanel />);
    await userEvent.click((await fila("Coche")).getByRole("button", { name: "Editar Coche" }));
    await userEvent.click(screen.getByRole("button", { name: "Guardar plantilla" }));
    expect(await screen.findByText("Plantilla guardada.")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Editar Vivienda" }));
    await userEvent.click(screen.getByRole("button", { name: "Cancelar" }));
    expect(screen.queryByText("Plantilla guardada.")).toBeNull();
  });

  it("si al recargar la plantilla ya no existe, lo dice y el foco va al encabezado", async () => {
    ck.guardarPlantilla.mockRejectedValue({ response: { status: 409, data: { error: "Ha cambiado.", version: 5 } } });
    render(<PlantillasPanel />);
    await userEvent.click((await fila("Coche")).getByRole("button", { name: "Editar Coche" }));
    await userEvent.click(screen.getByRole("button", { name: "Guardar plantilla" }));
    ck.listarPlantillas.mockResolvedValue([VIVIENDA]);
    await userEvent.click(await screen.findByRole("button", { name: "Recargar" }));
    const alerta = await screen.findByText(/ya no existe/);
    expect(alerta.closest('[role="alert"]')).toBeTruthy();
    await waitFor(() => expect(document.activeElement).toBe(titulo("Checklists")));
  });

  it("al guardar una nueva, el foco va al encabezado «Checklists»", async () => {
    ck.crearPlantilla.mockResolvedValue({ id: 9, nombre: "Vehículo", por_defecto: false });
    render(<PlantillasPanel />);
    await userEvent.click(await screen.findByRole("button", { name: "Nueva plantilla" }));
    await userEvent.click(screen.getByRole("button", { name: /Vehículo/ }));
    await userEvent.click(screen.getByRole("button", { name: "Guardar plantilla" }));
    expect(await screen.findByText("Plantilla guardada.")).toBeTruthy();
    await waitFor(() => expect(document.activeElement).toBe(titulo("Checklists")));
  });

  it("si la plantilla ya no está en la lista, el foco va al encabezado «Checklists»", async () => {
    render(<PlantillasPanel />);
    await userEvent.click((await fila("Coche")).getByRole("button", { name: "Editar Coche" }));
    // La recarga tarda (red real): el foco espera a la lista nueva, donde Coche ya no está
    let devolverLista;
    ck.listarPlantillas.mockReturnValue(new Promise((r) => (devolverLista = r)));
    ck.guardarPlantilla.mockResolvedValue({ ...COCHE, version: 3 });
    await userEvent.click(screen.getByRole("button", { name: "Guardar plantilla" }));
    await act(async () => devolverLista([VIVIENDA]));
    expect(screen.getByText("Plantilla guardada.")).toBeTruthy();
    expect(screen.queryByText("Coche")).toBeNull();
    await waitFor(() => expect(document.activeElement).toBe(titulo("Checklists")));
  });
});

describe("PlantillasPanel: la primera plantilla", () => {
  it("no se marca por defecto sin pedirlo", async () => {
    ck.listarPlantillas.mockResolvedValue([]);
    render(<PlantillasPanel />);
    await userEvent.click(await screen.findByRole("button", { name: "Nueva plantilla" }));
    await userEvent.click(screen.getByRole("button", { name: /^Vivienda/ }));
    expect(screen.getByLabelText("Plantilla por defecto del cliente").checked).toBe(false);
    ck.crearPlantilla.mockResolvedValue({ id: 9, nombre: "Pisos", por_defecto: false });
    await userEvent.type(screen.getByLabelText("Nombre de la plantilla"), "Pisos");
    await userEvent.click(screen.getByRole("button", { name: "Guardar plantilla" }));
    await waitFor(() => expect(ck.crearPlantilla).toHaveBeenCalledTimes(1));
    expect(ck.crearPlantilla).toHaveBeenCalledWith(expect.objectContaining({ por_defecto: false }));
  });

  it("se envía por defecto si el admin lo marca", async () => {
    ck.listarPlantillas.mockResolvedValue([]);
    ck.crearPlantilla.mockResolvedValue({ id: 9, nombre: "Pisos", por_defecto: true });
    render(<PlantillasPanel />);
    await userEvent.click(await screen.findByRole("button", { name: "Nueva plantilla" }));
    await userEvent.click(screen.getByRole("button", { name: /^Vivienda/ }));
    await userEvent.type(screen.getByLabelText("Nombre de la plantilla"), "Pisos");
    await userEvent.click(screen.getByLabelText("Plantilla por defecto del cliente"));
    await userEvent.click(screen.getByRole("button", { name: "Guardar plantilla" }));
    await waitFor(() => expect(ck.crearPlantilla).toHaveBeenCalledWith(expect.objectContaining({ por_defecto: true })));
  });
});

