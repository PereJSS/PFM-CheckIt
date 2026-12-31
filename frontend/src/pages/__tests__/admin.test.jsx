// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../services/api", () => ({
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() },
  salir: vi.fn(),
}));
// El panel de integraciones hace sus propias llamadas: no interesa aquí
vi.mock("../../components/integraciones/IntegracionesPanel", () => ({ default: () => null }));

const { default: api, salir } = await import("../../services/api");
const { default: AdminPage } = await import("../admin");

const VIVIENDA = {
  id: 3, nombre: "Vivienda", version: 1, por_defecto: true, propiedades_count: 1, descripcion: "",
  estructura: { estancias: [{ nombre: "Cocina", puntos: [{ texto: "A", requiere_foto: false }] }] },
};
const COCHE = { ...VIVIENDA, id: 4, nombre: "Coche", por_defecto: false, propiedades_count: 0 };
const PISO = {
  id: 1, nombre: "Piso", direccion: "C1", descripcion: "", external_id: null,
  plantilla_checklist: null, plantilla_efectiva: { id: 3, nombre: "Vivienda", origen: "defecto" },
};
const CON = {
  id: 7, propiedad: 1, propiedad_nombre: "Piso", operario_nombre: "op", estado: "EN_PROGRESO",
  fecha_creacion: "2026-11-19T10:00:00Z", checklist_resumen: { puntos: 3, ok: 0, danos: 1, no_aplica: 0, sin_marcar: 2 },
};
const SIN = { ...CON, id: 8, checklist_resumen: null };

const RUTAS = {
  "/inspecciones/": [CON, SIN],
  "/propiedades/": [PISO],
  "/usuarios/operarios/": [],
  "/plantillas-checklist/": [VIVIENDA, COCHE],
};

beforeEach(() => {
  vi.clearAllMocks();
  api.get.mockImplementation((url) => Promise.resolve({ data: RUTAS[url] ?? [] }));
  api.post.mockResolvedValue({ data: {} });
});
afterEach(cleanup);

describe("AdminPage: checklists", () => {
  it("cada inspección muestra su checklist y se puede aplicar a las que no lo tienen", async () => {
    render(<AdminPage />);
    const fila = (await screen.findByText("#7")).closest("tr");
    expect(within(fila).getByText(/1 de 3 puntos · 1 daño/)).toBeTruthy();
    const otra = screen.getByText("#8").closest("tr");
    await userEvent.click(within(otra).getByRole("button", { name: /^Aplicar checklist/ }));
    expect(api.post).toHaveBeenCalledWith("/inspecciones/8/checklist/", {});
    await waitFor(() => expect(api.get.mock.calls.filter((c) => c[0] === "/inspecciones/").length).toBe(2));
  });

  it("si no se puede aplicar, dice por qué", async () => {
    api.post.mockRejectedValue({ response: { status: 400, data: { error: "La propiedad no tiene plantilla de checklist." } } });
    render(<AdminPage />);
    const otra = (await screen.findByText("#8")).closest("tr");
    await userEvent.click(within(otra).getByRole("button", { name: /^Aplicar checklist/ }));
    expect(await screen.findByText(/La propiedad no tiene plantilla/)).toBeTruthy();
  });

  it("la propiedad elige plantilla o usa la por defecto", async () => {
    render(<AdminPage />);
    await userEvent.click(screen.getByRole("tab", { name: "Propiedades" }));
    expect(await screen.findByText(/Vivienda \(por defecto\)/)).toBeTruthy();

    await userEvent.click(screen.getByRole("button", { name: "+ Nueva propiedad" }));
    fireEvent.change(screen.getByPlaceholderText("Piso Calle Mayor 3"), { target: { value: "Ático" } });
    fireEvent.change(screen.getByPlaceholderText("Calle Mayor 3, 2ºA, 28001 Madrid"), { target: { value: "C2" } });
    const select = screen.getByLabelText("Plantilla de checklist");
    expect(within(select).getByRole("option", { name: "Por defecto del cliente (Vivienda)" })).toBeTruthy();
    await userEvent.selectOptions(select, "4");
    await userEvent.click(screen.getByRole("button", { name: "Crear propiedad" }));
    expect(api.post).toHaveBeenCalledWith("/propiedades/", expect.objectContaining({ nombre: "Ático", plantilla_checklist: 4 }));
  });

  it("sin elegir, manda null para usar la por defecto", async () => {
    render(<AdminPage />);
    await userEvent.click(screen.getByRole("tab", { name: "Propiedades" }));
    await userEvent.click(await screen.findByRole("button", { name: "+ Nueva propiedad" }));
    fireEvent.change(screen.getByPlaceholderText("Piso Calle Mayor 3"), { target: { value: "Ático" } });
    fireEvent.change(screen.getByPlaceholderText("Calle Mayor 3, 2ºA, 28001 Madrid"), { target: { value: "C2" } });
    await userEvent.click(screen.getByRole("button", { name: "Crear propiedad" }));
    expect(api.post).toHaveBeenCalledWith("/propiedades/", expect.objectContaining({ plantilla_checklist: null }));
  });

  it("la pestaña Checklists muestra las plantillas", async () => {
    render(<AdminPage />);
    await userEvent.click(screen.getByRole("tab", { name: "Checklists" }));
    expect(await screen.findByText("Coche")).toBeTruthy();
    // Como los demás módulos, empieza con su h1 (navegación por encabezados)
    expect(screen.getByRole("heading", { level: 1, name: "Checklists" })).toBeTruthy();
  });
});

describe("AdminPage: plantillas que no cargan", () => {
  it("avisa y bloquea el selector en vez de decir «ninguna»", async () => {
    api.get.mockImplementation((url) =>
      url === "/plantillas-checklist/" ? Promise.reject(new Error("x")) : Promise.resolve({ data: RUTAS[url] ?? [] }),
    );
    render(<AdminPage />);
    await userEvent.click(screen.getByRole("tab", { name: "Propiedades" }));
    await userEvent.click(await screen.findByRole("button", { name: "+ Nueva propiedad" }));
    expect(await screen.findByText(/No se pudieron cargar las plantillas/)).toBeTruthy();
    expect(screen.getByLabelText("Plantilla de checklist").disabled).toBe(true);
  });
});

describe("AdminPage: listados que no cargan", () => {
  const LISTS = [
    ["Propiedades", "/propiedades/", /No se pudieron cargar las propiedades/, /Aún no tienes propiedades/],
    ["Operarios", "/usuarios/operarios/", /No se pudieron cargar los operarios/, /Aún no hay operarios/],
  ];

  it.each(LISTS)("%s: si falla la carga, no dice que no hay ninguno", async (tab, url, failed, empty) => {
    api.get.mockImplementation((u) => (u === url ? Promise.reject(new Error("x")) : Promise.resolve({ data: [] })));
    render(<AdminPage />);
    await userEvent.click(screen.getByRole("tab", { name: tab }));
    expect(await screen.findByText(failed)).toBeTruthy();
    expect(screen.queryByText(empty)).toBeNull();
    // Ni sigue diciendo que carga: ya ha fallado
    expect(screen.getByText("Cargando…").closest("[hidden]")).toBeTruthy();
  });

  it.each(LISTS)("%s: hasta tener respuesta dice que está cargando", async (tab, url, _failed, empty) => {
    let answer;
    api.get.mockImplementation((u) =>
      u === url ? new Promise((resolve) => (answer = resolve)) : Promise.resolve({ data: [] }),
    );
    render(<AdminPage />);
    await userEvent.click(screen.getByRole("tab", { name: tab }));
    expect(screen.getByText("Cargando…")).toBeTruthy();
    expect(screen.queryByText(empty)).toBeNull();
    answer({ data: [] });
    expect(await screen.findByText(empty)).toBeTruthy();
    expect(screen.queryByText("Cargando…")).toBeNull();
  });
});

describe("AdminPage: cerrar sesión", () => {
  it("el botón anula la sesión en el servidor (salir)", async () => {
    render(<AdminPage />);
    await userEvent.click(await screen.findByRole("button", { name: /Cerrar sesión/ }));
    expect(salir).toHaveBeenCalledTimes(1);
  });
});

describe("AdminPage: título de la pestaña", () => {
  it("nombra la pestaña abierta del panel y cambia con ella", async () => {
    render(<AdminPage />);
    await waitFor(() => expect(document.title).toBe("Inspecciones · CheckIt"));
    await userEvent.click(screen.getByRole("tab", { name: "Propiedades" }));
    expect(document.title).toBe("Propiedades · CheckIt");
    await userEvent.click(screen.getByRole("tab", { name: "Integraciones" }));
    expect(document.title).toBe("Integraciones · CheckIt");
  });
});

describe("AdminPage: pestañas del panel (patrón ARIA)", () => {
  const pestana = (nombre) => screen.getByRole("tab", { name: nombre });
  const nombres = ["Inspecciones", "Propiedades", "Operarios", "Checklists", "Marca", "Integraciones"];

  it("la barra es una lista de pestañas con nombre y solo la activa está seleccionada y en el orden del Tab", async () => {
    render(<AdminPage />);
    const lista = screen.getByRole("tablist", { name: "Módulos del panel" });
    expect(within(lista).getAllByRole("tab").map((t) => t.textContent)).toEqual(nombres);
    for (const n of nombres) {
      const activa = n === "Inspecciones";
      expect(pestana(n).getAttribute("aria-selected")).toBe(String(activa));
      expect(pestana(n).tabIndex).toBe(activa ? 0 : -1);
    }
    await waitFor(() => expect(api.get).toHaveBeenCalled());
  });

  it("el contenido es un panel nombrado por la pestaña activa, al que apuntan todas", async () => {
    render(<AdminPage />);
    const panel = screen.getByRole("tabpanel");
    expect(panel.getAttribute("aria-labelledby")).toBe(pestana("Inspecciones").id);
    for (const n of nombres) expect(pestana(n).getAttribute("aria-controls")).toBe(panel.id);

    await userEvent.click(pestana("Operarios"));
    expect(screen.getByRole("tabpanel", { name: "Operarios" })).toBe(panel);
    expect(pestana("Operarios").getAttribute("aria-selected")).toBe("true");
    expect(pestana("Operarios").tabIndex).toBe(0);
    expect(pestana("Inspecciones").tabIndex).toBe(-1);
  });

  it("las flechas mueven el foco a la pestaña vecina, con vuelta, sin abrirla", async () => {
    render(<AdminPage />);
    pestana("Inspecciones").focus();

    await userEvent.keyboard("{ArrowRight}");
    expect(document.activeElement).toBe(pestana("Propiedades"));
    expect(pestana("Propiedades").tabIndex).toBe(0);
    expect(pestana("Inspecciones").tabIndex).toBe(-1);
    // Activación manual: abrir un módulo desmonta el anterior (p. ej. un borrador de plantilla)
    expect(pestana("Inspecciones").getAttribute("aria-selected")).toBe("true");
    expect(document.title).toBe("Inspecciones · CheckIt");

    await userEvent.keyboard("{ArrowLeft}{ArrowLeft}");
    expect(document.activeElement).toBe(pestana("Integraciones"));

    await userEvent.keyboard("{ArrowRight}");
    expect(document.activeElement).toBe(pestana("Inspecciones"));
  });

  it("Intro o Espacio abren la pestaña enfocada", async () => {
    render(<AdminPage />);
    pestana("Inspecciones").focus();

    await userEvent.keyboard("{ArrowRight}{Enter}");
    expect(pestana("Propiedades").getAttribute("aria-selected")).toBe("true");
    expect(document.title).toBe("Propiedades · CheckIt");

    await userEvent.keyboard("{ArrowRight}[Space]");
    expect(pestana("Operarios").getAttribute("aria-selected")).toBe("true");
  });

  it("Inicio y Fin llevan el foco a la primera y a la última", async () => {
    render(<AdminPage />);
    pestana("Inspecciones").focus();

    await userEvent.keyboard("{End}");
    expect(document.activeElement).toBe(pestana("Integraciones"));

    await userEvent.keyboard("{Home}");
    expect(document.activeElement).toBe(pestana("Inspecciones"));
    expect(pestana("Inspecciones").getAttribute("aria-selected")).toBe("true");
  });

  it("tras mover el foco con las flechas, un clic en otra pestaña la deja como la del Tab", async () => {
    render(<AdminPage />);
    pestana("Inspecciones").focus();
    await userEvent.keyboard("{ArrowRight}{ArrowRight}");
    await userEvent.click(pestana("Propiedades"));

    expect(pestana("Propiedades").getAttribute("aria-selected")).toBe("true");
    expect(pestana("Propiedades").tabIndex).toBe(0);
    expect(pestana("Operarios").tabIndex).toBe(-1);
  });

  it("al salir de la barra sin abrir otra, Tab vuelve a entrar por la pestaña activa", async () => {
    render(<AdminPage />);
    pestana("Inspecciones").focus();
    await userEvent.keyboard("{ArrowRight}{ArrowRight}");
    await userEvent.tab();

    expect(pestana("Inspecciones").tabIndex).toBe(0);
    expect(pestana("Operarios").tabIndex).toBe(-1);
  });

  it("con Alt, Ctrl, Meta o Mayús no cambia de pestaña: son atajos del navegador (Alt+← = atrás)", async () => {
    render(<AdminPage />);
    pestana("Propiedades").focus();
    await userEvent.keyboard("{Alt>}{ArrowRight}{/Alt}{Control>}{End}{/Control}{Meta>}{ArrowLeft}{/Meta}{Shift>}{Home}{/Shift}");
    expect(document.activeElement).toBe(pestana("Propiedades"));
  });

  it("Tab desde la pestaña activa salta al contenido, no a la pestaña vecina", async () => {
    render(<AdminPage />);
    pestana("Inspecciones").focus();
    await userEvent.tab();
    // El panel se puede enfocar: un módulo cargando o sin nada enfocable sigue siendo alcanzable
    expect(document.activeElement).toBe(screen.getByRole("tabpanel"));
  });

  it("otras teclas no cambian de pestaña", async () => {
    render(<AdminPage />);
    pestana("Inspecciones").focus();
    await userEvent.keyboard("{ArrowDown}a");
    expect(pestana("Inspecciones").getAttribute("aria-selected")).toBe("true");
    expect(document.activeElement).toBe(pestana("Inspecciones"));
  });
});

describe("Admin: formularios de propiedades y operarios", () => {
  const abrir = async (pestana, boton) => {
    render(<AdminPage />);
    await userEvent.click(screen.getByRole("tab", { name: pestana }));
    await userEvent.click(screen.getByRole("button", { name: boton }));
  };
  const nuevaPropiedad = () => abrir("Propiedades", "+ Nueva propiedad");
  const nuevoOperario = () => abrir("Operarios", "+ Nuevo operario");
  const avisoDe = (campo) =>
    campo.getAttribute("aria-describedby").split(" ").map((id) => document.getElementById(id).textContent).join(" ");

  it("propiedad vacía: avisa en cada campo, enfoca el primero y no la envía", async () => {
    await nuevaPropiedad();
    await userEvent.click(screen.getByRole("button", { name: "Crear propiedad" }));
    const nombre = screen.getByLabelText(/^Nombre/);
    expect(avisoDe(nombre)).toMatch(/nombre/);
    expect(avisoDe(screen.getByLabelText(/^Dirección/))).toMatch(/dirección/);
    expect(document.activeElement).toBe(nombre);
    expect(api.post).not.toHaveBeenCalled();
  });

  it("un rechazo del servidor se enseña en su campo, también en la plantilla", async () => {
    api.post.mockRejectedValue({
      response: { status: 400, data: { external_id: ["Ya existe."], plantilla_checklist: ["No existe."] } },
    });
    await nuevaPropiedad();
    await userEvent.type(screen.getByLabelText(/^Nombre/), "Piso");
    await userEvent.type(screen.getByLabelText(/^Dirección/), "Calle 1");
    await userEvent.click(screen.getByRole("button", { name: "Crear propiedad" }));
    const externo = screen.getByLabelText(/^ID externo/);
    await waitFor(() => expect(document.activeElement).toBe(externo));
    expect(avisoDe(externo)).toMatch(/PMS.*Ya existe\./);
    expect(avisoDe(screen.getByLabelText("Plantilla de checklist"))).toMatch(/No existe\./);
  });

  it("operario: valida usuario, correo y contraseña antes de enviar", async () => {
    await nuevoOperario();
    await userEvent.type(screen.getByLabelText(/^Usuario/), "juan pérez");
    await userEvent.type(screen.getByLabelText(/^Correo/), "juan");
    await userEvent.type(screen.getByLabelText(/^Contraseña/), "123");
    await userEvent.click(screen.getByRole("button", { name: "Crear operario" }));
    expect(avisoDe(screen.getByLabelText(/^Usuario/))).toMatch(/letras, números/);
    expect(screen.getByLabelText(/^Correo/).getAttribute("aria-invalid")).toBe("true");
    expect(screen.getByLabelText(/^Contraseña/).getAttribute("aria-invalid")).toBe("true");
    expect(document.activeElement).toBe(screen.getByLabelText(/^Usuario/));
    expect(api.post).not.toHaveBeenCalled();
  });

  it("operario: un 500 avisa en el formulario y conserva lo escrito", async () => {
    api.post.mockRejectedValue({ response: { status: 500, data: "<h1>Error</h1>" } });
    await nuevoOperario();
    await userEvent.type(screen.getByLabelText(/^Usuario/), "juan");
    await userEvent.type(screen.getByLabelText(/^Contraseña/), "clave-larga-9");
    await userEvent.click(screen.getByRole("button", { name: "Crear operario" }));
    expect((await screen.findByRole("alert")).textContent).toMatch(/servidor/);
    expect(screen.getByLabelText(/^Usuario/).value).toBe("juan");
  });
});

describe("AdminPage: entrada y salida", () => {
  const OUT = { ...CON, id: 12, kind: "CHECK_OUT", baseline: 9, operario: null, operario_nombre: null };
  const DONE = { ...CON, id: 9, kind: "CHECK_IN", baseline: null, estado: "COMPLETADA" };
  beforeEach(() => {
    const rutas = { ...RUTAS, "/inspecciones/": [OUT, DONE, SIN], "/usuarios/operarios/": [{ id: 5, nombre: "Ana" }] };
    api.get.mockImplementation((url) => Promise.resolve({ data: rutas[url] ?? [] }));
    api.patch.mockResolvedValue({ data: {} });
  });
  const fila = async (id) => within((await screen.findByText(`#${id}`)).closest("tr"));

  it("cada fila dice si es entrada o salida y con cuál se compara", async () => {
    render(<AdminPage />);
    expect((await fila(12)).getByText("Salida")).toBeTruthy();
    expect((await fila(12)).getByText("Se compara con #9")).toBeTruthy();
    expect((await fila(9)).getByText("Entrada")).toBeTruthy();
    const antigua = await fila(8); // servidor anterior: sin los campos nuevos
    expect(antigua.queryByText(/Entrada|Salida|Se compara/)).toBeNull();
  });

  it("solo las abiertas se pueden editar", async () => {
    render(<AdminPage />);
    expect((await fila(12)).getByRole("button", { name: "Editar la inspección 12" })).toBeTruthy();
    expect((await fila(9)).queryByRole("button", { name: /^Editar/ })).toBeNull();
  });

  it("al guardar la edición, recarga y devuelve el foco al botón de su fila", async () => {
    render(<AdminPage />);
    await userEvent.click((await fila(12)).getByRole("button", { name: "Editar la inspección 12" }));
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Operario" }), "5");
    const cargas = () => api.get.mock.calls.filter((c) => c[0] === "/inspecciones/").length;
    const antes = cargas();
    await userEvent.click(screen.getByRole("button", { name: "Guardar cambios" }));
    expect(api.patch).toHaveBeenCalledWith("/inspecciones/12/", { operario: 5 });
    await waitFor(() => expect(screen.queryByRole("button", { name: "Guardar cambios" })).toBeNull());
    expect(cargas()).toBe(antes + 1);
    expect(document.activeElement).toBe((await fila(12)).getByRole("button", { name: "Editar la inspección 12" }));
  });

  // Un guardado que no responde hasta que se le diga
  const lento = () => {
    let fin;
    api.patch.mockReturnValue(new Promise((ok, mal) => (fin = { ok, mal })));
    return () => fin;
  };
  const editar = async (id) => userEvent.click((await fila(id)).getByRole("button", { name: `Editar la inspección ${id}` }));
  const operario = () => screen.getByRole("combobox", { name: "Operario" });

  it("confirma el guardado, y cancelar no dice nada", async () => {
    render(<AdminPage />);
    await editar(12);
    await userEvent.click(screen.getByRole("button", { name: "Cancelar" }));
    expect(screen.queryByText(/guardada/)).toBeNull();
    expect(document.activeElement).toBe((await fila(12)).getByRole("button", { name: "Editar la inspección 12" }));
    await editar(12);
    await userEvent.selectOptions(operario(), "5");
    await userEvent.click(screen.getByRole("button", { name: "Guardar cambios" }));
    expect((await screen.findByText("Inspección #12 guardada.")).getAttribute("role")).toBe("status");
  });

  it("un guardado lento no cierra el formulario de otra inspección", async () => {
    const fin = lento();
    render(<AdminPage />);
    await editar(12);
    await userEvent.selectOptions(operario(), "5");
    await userEvent.click(screen.getByRole("button", { name: "Guardar cambios" }));
    await editar(8);
    await userEvent.selectOptions(operario(), "5");
    fin().ok({ data: {} });
    expect(await screen.findByText("Inspección #12 guardada.")).toBeTruthy();
    expect(screen.getByRole("heading", { name: /^Editar la inspección #8/ })).toBeTruthy();
    expect(operario().value).toBe("5");
  });

  it("un rechazo que llega con el formulario ya cerrado se enseña en la página", async () => {
    const fin = lento();
    render(<AdminPage />);
    await editar(12);
    await userEvent.selectOptions(operario(), "5");
    await userEvent.click(screen.getByRole("button", { name: "Guardar cambios" }));
    await userEvent.click(screen.getByRole("button", { name: "Cancelar" }));
    fin().mal({ response: { status: 400, data: { error: "Ese operario está dado de baja." } } });
    expect((await screen.findByRole("alert")).textContent).toBe(
      "No se guardaron los cambios de la inspección #12: Ese operario está dado de baja.",
    );
  });

  it("volver a pulsar Editar tras una recarga lleva el foco y no deshace lo que cambió otro", async () => {
    render(<AdminPage />);
    await editar(8); // sin tipo
    const nueva = { ...SIN, kind: "CHECK_IN", baseline: null };
    api.get.mockImplementation((url) =>
      Promise.resolve({ data: { ...RUTAS, "/inspecciones/": [nueva], "/usuarios/operarios/": [{ id: 5, nombre: "Ana" }] }[url] ?? [] }),
    );
    window.dispatchEvent(new Event("focus")); // recarga
    expect(await (await fila(8)).findByText("Entrada")).toBeTruthy();
    await editar(8);
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: /^Editar la inspección #8/ }));
    await userEvent.selectOptions(operario(), "5");
    await userEvent.click(screen.getByRole("button", { name: "Guardar cambios" }));
    expect(api.patch).toHaveBeenCalledWith("/inspecciones/8/", { operario: 5 });
  });

  it("al reabrir la fila recién guardada parte de lo guardado, aunque la recarga tarde", async () => {
    api.patch.mockResolvedValue({ data: { ...OUT, operario: 5, operario_nombre: "Ana" } });
    render(<AdminPage />);
    await editar(12);
    await userEvent.selectOptions(operario(), "5");
    api.get.mockReturnValue(new Promise(() => {}));
    await userEvent.click(screen.getByRole("button", { name: "Guardar cambios" }));
    await screen.findByText("Inspección #12 guardada.");
    await editar(12);
    expect(operario().value).toBe("5");
  });

  it("lo elegido se conserva al mirar otra pestaña", async () => {
    render(<AdminPage />);
    await fila(9);
    await userEvent.click(screen.getByRole("button", { name: "+ Nueva inspección" }));
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Propiedad" }), "1");
    await userEvent.click(screen.getByRole("tab", { name: "Operarios" }));
    expect(screen.queryByRole("combobox", { name: "Propiedad" })).toBeNull();
    await userEvent.click(screen.getByRole("tab", { name: "Inspecciones" }));
    expect(screen.getByRole("combobox", { name: "Propiedad" }).value).toBe("1");
  });

  it("una salida nueva propone la última completada del piso", async () => {
    render(<AdminPage />);
    await fila(9);
    await userEvent.click(screen.getByRole("button", { name: "+ Nueva inspección" }));
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Propiedad" }), "1");
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Tipo" }), "CHECK_OUT");
    expect(screen.getByRole("combobox", { name: "Comparar con" }).value).toBe("9");
  });

  it("editar otra fila con el formulario abierto cambia de inspección", async () => {
    render(<AdminPage />);
    await userEvent.click((await fila(12)).getByRole("button", { name: "Editar la inspección 12" }));
    await userEvent.click((await fila(8)).getByRole("button", { name: "Editar la inspección 8" }));
    expect(screen.getByRole("heading", { name: /^Editar la inspección #8/ })).toBeTruthy();
    expect(screen.getByRole("combobox", { name: "Tipo" }).value).toBe("");
  });
});

describe("AdminPage: respuestas del listado fuera de orden", () => {
  // Cada petición del listado queda en espera hasta que el test la contesta
  const holdListings = () => {
    const pending = [];
    api.get.mockImplementation((url) =>
      url === "/inspecciones/"
        ? new Promise((resolve, reject) => pending.push({ answer: (data) => resolve({ data }), fail: reject }))
        : Promise.resolve({ data: { ...RUTAS, "/usuarios/operarios/": [{ id: 5, nombre: "Ana" }] }[url] ?? [] }),
    );
    return pending;
  };
  const settle = () => act(async () => {});
  const focusWindow = () => window.dispatchEvent(new Event("focus"));

  it("una respuesta antigua no pisa a otra más nueva", async () => {
    const pending = holdListings();
    render(<AdminPage />);
    focusWindow();
    expect(pending).toHaveLength(2);
    pending[1].answer([{ ...CON, estado: "COMPLETADA" }]);
    expect(await screen.findByText("Completada")).toBeTruthy();
    pending[0].answer([CON]);
    await settle();
    expect(screen.queryByText("Completada")).toBeTruthy();
  });

  it("el fallo de una petición antigua no avisa si ya llegó otra más nueva", async () => {
    const pending = holdListings();
    render(<AdminPage />);
    focusWindow();
    pending[1].answer([CON]);
    expect(await screen.findByText("#7")).toBeTruthy();
    pending[0].fail(new Error("x"));
    await settle();
    expect(screen.queryByText("No se pudieron cargar las inspecciones.")).toBeNull();
  });

  it("si la más nueva falla, vale la anterior", async () => {
    const pending = holdListings();
    render(<AdminPage />);
    focusWindow();
    pending[1].fail(new Error("x"));
    await settle();
    pending[0].answer([CON]);
    expect(await screen.findByText("#7")).toBeTruthy();
  });

  it("lo pedido antes de guardar no deshace lo guardado", async () => {
    const pending = holdListings();
    api.patch.mockResolvedValue({ data: { ...CON, operario: 5, operario_nombre: "Ana" } });
    render(<AdminPage />);
    pending[0].answer([CON]);
    await userEvent.click(await screen.findByRole("button", { name: /^Editar la inspección 7/ }));
    await userEvent.selectOptions(await screen.findByLabelText("Operario"), "5");
    focusWindow(); // sale antes de guardar y contesta después
    await userEvent.click(screen.getByRole("button", { name: "Guardar cambios" }));
    const row = (await screen.findByText("#7")).closest("tr");
    expect(await within(row).findByText("Ana")).toBeTruthy();
    pending[1].answer([CON]);
    await settle();
    expect(within(screen.getByText("#7").closest("tr")).queryByText("Ana")).toBeTruthy();
  });

  it("lo pedido antes de aplicar el checklist no lo quita de la fila", async () => {
    const pending = holdListings();
    render(<AdminPage />);
    pending[0].answer([SIN]);
    const button = await screen.findByRole("button", { name: /^Aplicar checklist/ });
    focusWindow(); // sale antes de aplicar y contesta después
    await userEvent.click(button);
    await waitFor(() => expect(pending).toHaveLength(3));
    pending[2].fail(new Error("x"));
    expect(await screen.findByText("No se pudieron cargar las inspecciones.")).toBeTruthy();
    pending[1].answer([SIN]);
    await settle();
    // Sigue el aviso: lo que se ve no está al día
    expect(screen.queryByText("No se pudieron cargar las inspecciones.")).toBeTruthy();
  });

  it("si falla el refresco automático, no avisa", async () => {
    const pending = holdListings();
    render(<AdminPage />);
    pending[0].answer([CON]);
    await screen.findByText("#7");
    focusWindow();
    expect(pending).toHaveLength(2);
    pending[1].fail(new Error("x"));
    await settle();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByText("#7")).toBeTruthy();
  });

  it("el refresco automático tiene plazo: una petición colgada no lo detiene", async () => {
    render(<AdminPage />);
    await screen.findByText("#7");
    api.get.mockClear();
    focusWindow();
    expect(api.get).toHaveBeenCalledWith("/inspecciones/", { timeout: 30000 });
  });
});
