// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../services/api", () => ({ default: { get: vi.fn(), post: vi.fn(), patch: vi.fn() } }));
vi.mock("../../services/offline", () => ({
  MarcaDeOtroUsuarioError: class MarcaDeOtroUsuarioError extends Error {},
  getPendingEvidencesByInspection: vi.fn(),
  saveEvidenceOffline: vi.fn(),
  guardarMarcaOffline: vi.fn(),
  getMarcasPendientes: vi.fn(),
  guardarChecklistCache: vi.fn(),
  leerChecklistCache: vi.fn(),
  quitarMarcaOffline: vi.fn(),
  getFotosLocales: vi.fn(),
  suscribirColaFotos: vi.fn(() => () => {}),
}));
// Huella y miniatura (en un Web Worker en el navegador)
vi.mock("../../services/procesarFoto", () => ({ procesarFoto: vi.fn() }));
const MINI = new Blob(["mini"], { type: "image/jpeg" });

const { default: api } = await import("../../services/api");
const offline = await import("../../services/offline");
const { saveEvidenceOffline } = offline;
const { procesarFoto } = await import("../../services/procesarFoto");
const { getWorkInProgress } = await import("../../services/workInProgress");
const { default: InspectionForm } = await import("../inspectionForm");

const irAlPaso2 = (props = {}) => {
  render(<InspectionForm inspectionId={5} {...props} />);
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "Cocina" } });
  fireEvent.click(screen.getByRole("button", { name: /Registrar daño en Cocina/ }));
};

const subirFoto = () => {
  const foto = new File(["x"], "foto.jpg", { type: "image/jpeg" });
  fireEvent.change(document.body.querySelector('input[type="file"]'), {
    target: { files: [foto] },
  });
};

const SIN_CHECKLIST = { data: { tiene_checklist: false } };

beforeEach(() => {
  vi.clearAllMocks();
  window.confirm = vi.fn(() => true);
  api.patch.mockReset();
  api.get.mockResolvedValue(SIN_CHECKLIST);
  offline.getPendingEvidencesByInspection.mockResolvedValue([]);
  offline.saveEvidenceOffline.mockResolvedValue(undefined);
  offline.guardarMarcaOffline.mockResolvedValue(undefined);
  offline.getMarcasPendientes.mockResolvedValue([]);
  offline.guardarChecklistCache.mockResolvedValue(undefined);
  offline.leerChecklistCache.mockResolvedValue(null);
  offline.quitarMarcaOffline.mockResolvedValue(undefined);
  offline.getFotosLocales.mockResolvedValue([]);
  offline.saveEvidenceOffline.mockResolvedValue(1);
  procesarFoto.mockResolvedValue({ hash: "a".repeat(64), miniatura: MINI });
  URL.createObjectURL = vi.fn(() => "blob:mini");
  URL.revokeObjectURL = vi.fn();
});
afterEach(cleanup);

describe("InspectionForm: descripción y errores de subida", () => {
  it("la descripción cuenta como el servidor: sin maxLength y un emoji es un carácter", () => {
    irAlPaso2();
    const campo = screen.getByLabelText(/Descripción del daño en Cocina/);
    expect(campo.hasAttribute("maxlength")).toBe(false);
    fireEvent.change(campo, { target: { value: "Grieta 👍" } });
    expect(screen.getByText("8 de 1000 caracteres")).toBeTruthy();
  });

  it("con más de 1000 caracteres no abre la cámara ni guarda la foto, y lo dice junto al campo", async () => {
    irAlPaso2();
    const campo = screen.getByRole("textbox");
    fireEvent.change(campo, { target: { value: "a".repeat(1001) } });
    // El contador lo marca con texto, no solo con color
    expect(screen.getByText(/1001 de 1000 caracteres: sobra 1/)).toBeTruthy();
    expect(campo.getAttribute("aria-invalid")).toBe("true");
    await userEvent.click(screen.getByRole("button", { name: /Abrir cámara/ }));
    const error = document.getElementById("descripcion-error");
    expect(error.getAttribute("role")).toBe("alert");
    expect(error.textContent).toMatch(/más de 1000 caracteres/);
    expect(campo.getAttribute("aria-describedby")).toContain("descripcion-error");
    expect(document.activeElement).toBe(campo);
    expect(screen.queryByLabelText("Seleccionar archivo")).toBeNull();
    // La cámara nativa del móvil tampoco la guarda
    subirFoto();
    await waitFor(() => expect(error.textContent).toMatch(/más de 1000 caracteres/));
    expect(procesarFoto).not.toHaveBeenCalled();
    expect(saveEvidenceOffline).not.toHaveBeenCalled();
    // Corregida, el error y la marca de inválido se van
    fireEvent.change(campo, { target: { value: "a".repeat(1000) } });
    expect(error.textContent).toBe("");
    expect(campo.getAttribute("aria-invalid")).toBeNull();
    expect(campo.getAttribute("aria-describedby")).not.toContain("descripcion-error");
  });

  it("quita los caracteres invisibles al escribir, lo avisa y guarda la descripción limpia", async () => {
    irAlPaso2();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Grie\u200bta\u202e" } });
    expect(screen.getByRole("textbox").value).toBe("Grieta");
    // Se anuncia: está en una región de estado
    expect(screen.getByText(/Se han quitado caracteres invisibles/).closest('[role="status"]')).toBeTruthy();
    subirFoto();
    await waitFor(() =>
      expect(saveEvidenceOffline).toHaveBeenCalledWith(expect.objectContaining({ description: "Grieta" })),
    );
  });

  it("toda foto se guarda en la cola con su huella y miniatura y se pide subirla; aquí no se sube", async () => {
    const onFotoGuardada = vi.fn();
    irAlPaso2({ onFotoGuardada });
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Grieta" } });
    subirFoto();

    await waitFor(() => expect(saveEvidenceOffline).toHaveBeenCalledTimes(1));
    expect(saveEvidenceOffline).toHaveBeenCalledWith(
      expect.objectContaining({
        inspectionId: 5,
        room: "Cocina",
        description: "Grieta",
        punto: null,
        hash: "a".repeat(64),
        miniatura: MINI,
        file: expect.any(File),
      }),
    );
    expect(api.post).not.toHaveBeenCalled();
    expect(onFotoGuardada).toHaveBeenCalledTimes(1);
    expect(await screen.findByText(/se sube en segundo plano/)).toBeTruthy();
    // La miniatura sale al momento en la tira de «Otras fotos»
    expect(screen.getByRole("img", { name: "Foto 1: guardada en el móvil" })).toBeTruthy();
  });

  it("ráfaga: tras una foto sigue en el paso 2 con la descripción; «Hecho» vuelve al principio", async () => {
    irAlPaso2();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Grieta" } });
    subirFoto();
    await waitFor(() => expect(saveEvidenceOffline).toHaveBeenCalledTimes(1));
    expect(screen.getByRole("textbox").value).toBe("Grieta");
    offline.saveEvidenceOffline.mockResolvedValue(2);
    subirFoto();
    await waitFor(() => expect(saveEvidenceOffline).toHaveBeenCalledTimes(2));
    expect(saveEvidenceOffline.mock.calls[1][0]).toMatchObject({ room: "Cocina", description: "Grieta" });

    await userEvent.click(screen.getByRole("button", { name: /Hecho/ }));
    expect(screen.getByRole("combobox").value).toBe("");
  });

  it("si no se puede preparar la foto, lo dice y no guarda nada", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    procesarFoto.mockRejectedValue(new Error("sin crypto"));
    irAlPaso2();
    subirFoto();
    expect(await screen.findByText(/No se ha podido guardar la foto/)).toBeTruthy();
    expect(saveEvidenceOffline).not.toHaveBeenCalled();
  });

  it("si no se puede guardar en el móvil, lo dice", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    offline.saveEvidenceOffline.mockRejectedValue(new Error("QuotaExceededError"));
    const onFotoGuardada = vi.fn();
    irAlPaso2({ onFotoGuardada });
    subirFoto();
    expect(await screen.findByText(/No se ha podido guardar la foto/)).toBeTruthy();
    expect(onFotoGuardada).not.toHaveBeenCalled();
  });

  it("en el ordenador la cámara se queda abierta para hacer varias fotos", async () => {
    irAlPaso2();
    await userEvent.click(screen.getByRole("button", { name: /Abrir cámara/ }));
    // jsdom no tiene cámara: queda la opción de elegir archivo, que también encadena
    const elegir = () =>
      fireEvent.change(screen.getByLabelText("Seleccionar archivo"), {
        target: { files: [new File(["x"], "f.jpg", { type: "image/jpeg" })] },
      });
    elegir();
    await waitFor(() => expect(saveEvidenceOffline).toHaveBeenCalledTimes(1));
    offline.saveEvidenceOffline.mockResolvedValue(2);
    elegir();
    await waitFor(() => expect(saveEvidenceOffline).toHaveBeenCalledTimes(2));
    expect(screen.getByText("2 fotos hechas")).toBeTruthy();
    // Un archivo elegido no tiene hora de cámara fiable
    expect(saveEvidenceOffline.mock.calls[0][0].capturedAt).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Hecho, cerrar la cámara" }));
    expect(screen.queryByLabelText("Seleccionar archivo")).toBeNull();
  });
});

describe("InspectionForm: correcciones de la revisión (PWA, sesión 3)", () => {
  it("tras «Hecho» el foco vuelve a la estancia y se anuncia el daño terminado", async () => {
    irAlPaso2();
    subirFoto();
    await waitFor(() => expect(saveEvidenceOffline).toHaveBeenCalledTimes(1));
    await userEvent.click(screen.getByRole("button", { name: /Hecho: terminar/ }));
    expect(document.activeElement).toBe(screen.getByRole("combobox"));
    expect(await screen.findByText(/Daño en Cocina terminado: 1 foto/)).toBeTruthy();
  });

  it("sin red dice que se subirá cuando vuelva la conexión", async () => {
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
    irAlPaso2();
    subirFoto();
    expect(await screen.findByText(/Sin conexión: la foto queda en el móvil/)).toBeTruthy();
    vi.restoreAllMocks();
  });

  it("si falla lo de después de guardar, no dice que no se guardó (evita repetir la foto)", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const onFotoGuardada = vi.fn(() => {
      throw new Error("fallo de la página");
    });
    irAlPaso2({ onFotoGuardada });
    subirFoto();
    expect(await screen.findByText(/Foto guardada/)).toBeTruthy();
    expect(screen.queryByText(/No se ha podido guardar/)).toBeNull();
  });

  it("si no puede leer las fotos del móvil, lo dice", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    offline.getFotosLocales.mockRejectedValue(new Error("IndexedDB"));
    render(<InspectionForm inspectionId={5} />);
    expect(await screen.findByText(/No se pudieron leer las fotos guardadas en este móvil/)).toBeTruthy();
  });

  describe("cámara del ordenador", () => {
    const abrir = async () => {
      irAlPaso2();
      await userEvent.click(screen.getByRole("button", { name: /Abrir cámara/ }));
      return screen.getByRole("dialog", { name: "Cámara" });
    };
    const elegir = () =>
      fireEvent.change(screen.getByLabelText("Seleccionar archivo"), {
        target: { files: [new File(["x"], "f.jpg", { type: "image/jpeg" })] },
      });

    it("es un diálogo modal con nombre y el foco dentro", async () => {
      const dialogo = await abrir();
      expect(dialogo.getAttribute("aria-modal")).toBe("true");
      expect(dialogo.contains(document.activeElement)).toBe(true);
    });

    it("Escape la cierra y el foco vuelve al botón que la abrió", async () => {
      await abrir();
      await userEvent.keyboard("{Escape}");
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(document.activeElement).toBe(screen.getByRole("button", { name: /Abrir cámara/ }));
    });

    it("el foco no sale del diálogo con Tab", async () => {
      const dialogo = await abrir();
      for (let i = 0; i < 6; i++) {
        await userEvent.tab();
        expect(dialogo.contains(document.activeElement)).toBe(true);
      }
    });

    it("si una foto no se guarda, lo dice dentro del diálogo", async () => {
      vi.spyOn(console, "error").mockImplementation(() => {});
      offline.saveEvidenceOffline.mockRejectedValue(new Error("QuotaExceededError"));
      const dialogo = await abrir();
      elegir();
      // La región de aviso ya está, vacía, al abrir: hay que esperar al texto, no a la región
      const aviso = await within(dialogo).findByText(/La última foto no se ha guardado/);
      expect(aviso.closest('[role="alert"]')).toBeTruthy();
    });
  });
});

const CHECKLIST = {
  tiene_checklist: true,
  plantilla_nombre: "Vivienda",
  plantilla_version: 1,
  estancias: [
    {
      id: 1,
      nombre: "Cocina",
      puntos: [
        { id: 10, texto: "Encimera", requiere_foto: false, resultado: null, nota: "", evidencias: [] },
        { id: 11, texto: "Vista general", requiere_foto: true, resultado: null, nota: "", evidencias: [] },
      ],
    },
  ],
};
const conChecklist = (cambios = {}) => ({
  data: {
    ...CHECKLIST,
    estancias: [{ ...CHECKLIST.estancias[0], puntos: CHECKLIST.estancias[0].puntos.map((p) => ({ ...p, ...(cambios[p.id] || {}) })) }],
  },
});

const abrirCocina = async () => {
  render(<InspectionForm inspectionId={5} />);
  await userEvent.click(await screen.findByRole("button", { name: /Cocina, 0 de 2/ }));
};

describe("InspectionForm con checklist", () => {
  it("muestra el checklist y deja «Otras fotos» para lo imprevisto", async () => {
    api.get.mockResolvedValue(conChecklist());
    render(<InspectionForm inspectionId={5} />);
    expect(await screen.findByText(/Checklist · Vivienda/)).toBeTruthy();
    expect(screen.getByRole("heading", { level: 2, name: "Otras fotos" })).toBeTruthy();
    expect(api.get).toHaveBeenCalledWith("/inspecciones/5/checklist/");
    await waitFor(() => expect(offline.guardarChecklistCache).toHaveBeenCalledWith(5, CHECKLIST));
  });

  it("sin red usa el último checklist guardado en el móvil", async () => {
    api.get.mockRejectedValue(new Error("Network Error"));
    offline.leerChecklistCache.mockResolvedValue(CHECKLIST);
    render(<InspectionForm inspectionId={5} />);
    expect(await screen.findByText(/Checklist · Vivienda/)).toBeTruthy();
  });

  it("marcar un punto lo guarda con la hora del móvil", async () => {
    api.get.mockResolvedValue(conChecklist());
    api.patch.mockResolvedValue({ data: { aplicado: true, punto: { ...CHECKLIST.estancias[0].puntos[0], resultado: "OK" } } });
    await abrirCocina();
    await userEvent.click(within(screen.getByRole("group", { name: "Encimera" })).getByRole("button", { name: /^OK —/ }));
    expect(api.patch).toHaveBeenCalledWith(
      "/inspecciones/5/checklist/puntos/10/",
      expect.objectContaining({ resultado: "OK", marcado_en_dispositivo: expect.any(String) }),
    );
    expect(within(screen.getByRole("group", { name: "Encimera" })).getByRole("button", { name: /^OK —/ }).getAttribute("aria-pressed")).toBe("true");
  });

  it("sin red la marca se guarda en el móvil y se ve marcada", async () => {
    api.get.mockResolvedValue(conChecklist());
    api.patch.mockRejectedValue(new Error("Network Error"));
    await abrirCocina();
    await userEvent.click(within(screen.getByRole("group", { name: "Encimera" })).getByRole("button", { name: /^Daño —/ }));
    await waitFor(() =>
      expect(offline.guardarMarcaOffline).toHaveBeenCalledWith(
        expect.objectContaining({ inspectionId: 5, puntoId: 10, resultado: "DANO", nota: "", marcadoEnDispositivo: expect.any(String) }),
      ),
    );
    expect(within(screen.getByRole("group", { name: "Encimera" })).getByRole("button", { name: /^Daño —/ }).getAttribute("aria-pressed")).toBe("true");
  });

  it("sin red, si otro usuario tiene una marca pendiente en el punto, lo dice y la deshace", async () => {
    api.get.mockResolvedValue(conChecklist());
    api.patch.mockRejectedValue(new Error("Network Error"));
    offline.guardarMarcaOffline.mockRejectedValue(
      new offline.MarcaDeOtroUsuarioError("Hay una marca pendiente de otro usuario en este punto."),
    );
    await abrirCocina();
    await userEvent.click(within(screen.getByRole("group", { name: "Encimera" })).getByRole("button", { name: /^OK —/ }));
    expect(await screen.findByText(/marca pendiente de otro usuario/)).toBeTruthy();
    expect(screen.queryByText(/Inténtalo de nuevo/)).toBeNull();
    expect(within(screen.getByRole("group", { name: "Encimera" })).getByRole("button", { name: /^OK —/ }).getAttribute("aria-pressed")).toBe("false");
  });

  it("si el servidor rechaza la marca, la deshace y dice por qué", async () => {
    api.get.mockResolvedValue(conChecklist());
    api.patch.mockRejectedValue({ response: { status: 409, data: { error: "La inspección ya está completada." } } });
    await abrirCocina();
    await userEvent.click(within(screen.getByRole("group", { name: "Encimera" })).getByRole("button", { name: /^OK —/ }));
    expect(await screen.findByText(/La inspección ya está completada/)).toBeTruthy();
    expect(within(screen.getByRole("group", { name: "Encimera" })).getByRole("button", { name: /^OK —/ }).getAttribute("aria-pressed")).toBe("false");
    expect(offline.guardarMarcaOffline).not.toHaveBeenCalled();
  });

  it("la foto de un punto va enlazada a él y sale en su tira", async () => {
    vi.spyOn(navigator, "userAgent", "get").mockReturnValue("iPhone");
    api.get.mockResolvedValue(conChecklist({ 10: { resultado: "DANO" } }));
    render(<InspectionForm inspectionId={5} />);
    await userEvent.click(await screen.findByRole("button", { name: /Cocina, 1 de 2/ }));
    await userEvent.click(within(screen.getByRole("group", { name: "Encimera" })).getByRole("button", { name: /Añadir foto/ }));
    subirFoto();
    await waitFor(() => expect(saveEvidenceOffline).toHaveBeenCalled());
    expect(saveEvidenceOffline.mock.calls[0][0]).toMatchObject({ punto: 10, room: "Cocina", description: "" });
    const grupo = screen.getByRole("group", { name: "Encimera" });
    expect(await within(grupo).findByText("1 foto")).toBeTruthy();
    expect(within(grupo).getByRole("img", { name: "Foto 1: guardada en el móvil" })).toBeTruthy();
    vi.restoreAllMocks();
  });

  it("cuenta las fotos del punto que siguen en el móvil, no las rechazadas", async () => {
    api.get.mockResolvedValue(conChecklist());
    offline.getFotosLocales.mockResolvedValue([
      { id: 1, punto: 10, room: "Cocina" },
      { id: 2, punto: 10, room: "Cocina", rechazada: true, motivo: "x" },
    ]);
    render(<InspectionForm inspectionId={5} />);
    await userEvent.click(await screen.findByRole("button", { name: /Cocina, 0 de 2/ }));
    expect(await within(screen.getByRole("group", { name: "Encimera" })).findByText("1 foto")).toBeTruthy();
  });

  it("finalizar con puntos pendientes avisa sin llamar al servidor", async () => {
    api.get.mockResolvedValue(conChecklist({ 10: { resultado: "OK" } }));
    render(<InspectionForm inspectionId={5} />);
    await screen.findByText(/Checklist · Vivienda/);
    await userEvent.click(screen.getByRole("button", { name: "Finalizar inspección" }));
    expect(await screen.findByText(/Cocina · Vista general \(sin marcar\)/)).toBeTruthy();
    expect(api.patch).not.toHaveBeenCalled();
  });

  it("muestra las faltas que devuelve el servidor", async () => {
    api.get.mockResolvedValue(conChecklist({ 10: { resultado: "OK" }, 11: { resultado: "NO_APLICA" } }));
    api.patch.mockRejectedValue({
      response: { status: 409, data: { error: "Faltan puntos.", faltas: [{ punto: 10, estancia: "Cocina", texto: "Encimera", motivo: "falta_foto" }] } },
    });
    render(<InspectionForm inspectionId={5} />);
    await screen.findByText(/Checklist · Vivienda/);
    await userEvent.click(screen.getByRole("button", { name: "Finalizar inspección" }));
    expect(await screen.findByText(/Cocina · Encimera \(falta foto\)/)).toBeTruthy();
  });

  it("las marcas guardadas en el móvil también impiden finalizar", async () => {
    offline.getMarcasPendientes.mockResolvedValue([{ inspectionId: 5, puntoId: 10 }]);
    render(<InspectionForm inspectionId={5} />);
    await waitFor(() => expect(screen.getByRole("button", { name: "Finalizar inspección" }).disabled).toBe(false));
    await userEvent.click(screen.getByRole("button", { name: "Finalizar inspección" }));
    expect(await screen.findByText(/pendientes de sincronizar/)).toBeTruthy();
    expect(api.patch).not.toHaveBeenCalled();
  });
});

describe("InspectionForm: carga y orden de las marcas", () => {
  it("si no se puede leer el checklist, lo dice y bloquea finalizar hasta reintentar", async () => {
    api.get.mockRejectedValueOnce({ response: { status: 403, data: { detail: "No." } } });
    render(<InspectionForm inspectionId={5} />);
    expect(await screen.findByText(/No se ha podido cargar el checklist/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Finalizar inspección" }));
    expect(api.patch).not.toHaveBeenCalled();
    api.get.mockResolvedValue(conChecklist());
    await userEvent.click(screen.getByRole("button", { name: "Reintentar" }));
    expect(await screen.findByText(/Checklist · Vivienda/)).toBeTruthy();
  });

  it("al abrir pinta encima las marcas pendientes del móvil", async () => {
    api.get.mockResolvedValue(conChecklist());
    offline.getMarcasPendientes.mockResolvedValue([{ inspectionId: 5, puntoId: 10, resultado: "DANO", nota: "x" }]);
    render(<InspectionForm inspectionId={5} />);
    expect(await screen.findByRole("button", { name: /Cocina, 1 de 2/ })).toBeTruthy();
  });

  it("un rechazo tardío de la primera marca no deshace la segunda", async () => {
    api.get.mockResolvedValue(conChecklist());
    let rechazarPrimera;
    api.patch
      .mockImplementationOnce(() => new Promise((_, reject) => {
        rechazarPrimera = () => reject({ response: { status: 400, data: { error: "No válida." } } });
      }))
      .mockResolvedValueOnce({ data: { aplicado: true, punto: { ...CHECKLIST.estancias[0].puntos[0], resultado: "DANO" } } });
    await abrirCocina();
    const grupo = () => within(screen.getByRole("group", { name: "Encimera" }));
    await userEvent.click(grupo().getByRole("button", { name: /^OK —/ }));
    await userEvent.click(grupo().getByRole("button", { name: /^Daño —/ }));
    rechazarPrimera();
    expect(await screen.findByText(/No válida/)).toBeTruthy();
    expect(grupo().getByRole("button", { name: /^Daño —/ }).getAttribute("aria-pressed")).toBe("true");
  });

  it("una marca subida quita la pendiente anterior del móvil", async () => {
    api.get.mockResolvedValue(conChecklist());
    api.patch.mockResolvedValue({ data: { aplicado: true, punto: { ...CHECKLIST.estancias[0].puntos[0], resultado: "OK" } } });
    await abrirCocina();
    await userEvent.click(within(screen.getByRole("group", { name: "Encimera" })).getByRole("button", { name: /^OK —/ }));
    await waitFor(() => expect(offline.quitarMarcaOffline).toHaveBeenCalledWith(5, 10, expect.any(String)));
  });
});


describe("InspectionForm: una sola tarea en pantalla y la acción en la barra", () => {
  it("dentro de una estancia solo está la estancia; al volver, el foco va a su botón", async () => {
    api.get.mockResolvedValue(conChecklist());
    await abrirCocina();
    expect(screen.queryByRole("heading", { name: "Otras fotos" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Finalizar inspección" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Volver a estancias" }));
    expect(document.activeElement).toBe(screen.getByRole("button", { name: /Cocina, 0 de 2/ }));
    expect(screen.getByRole("button", { name: "Finalizar inspección" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Otras fotos" })).toBeTruthy();
  });

  it("al registrar un daño el foco va a su título y el checklist se aparta hasta terminar", async () => {
    api.get.mockResolvedValue(conChecklist());
    render(<InspectionForm inspectionId={5} />);
    await screen.findByText(/Checklist · Vivienda/);
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "Salón" } });
    await userEvent.click(screen.getByRole("button", { name: /Registrar daño en Salón/ }));
    expect(document.activeElement).toBe(screen.getByRole("heading", { level: 2, name: "Daño en Salón" }));
    expect(screen.queryByRole("button", { name: /Cocina, 0 de 2/ })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Elegir otra estancia" }));
    expect(screen.getByRole("button", { name: /Cocina, 0 de 2/ })).toBeTruthy();
    expect(document.activeElement).toBe(screen.getByRole("combobox"));
  });

  it("tras la primera foto, el botón ofrece hacer otra", async () => {
    irAlPaso2();
    expect(screen.getByRole("button", { name: "Abrir cámara" })).toBeTruthy();
    subirFoto();
    expect(await screen.findByRole("button", { name: "Hacer otra foto" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Elegir otra estancia" })).toBeNull();
  });

  it("cuenta como trabajo en curso la marca que aún no ha contestado el servidor y la foto que se prepara", async () => {
    api.get.mockResolvedValue(conChecklist());
    let answer;
    api.patch.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
    await abrirCocina();
    expect(getWorkInProgress()).toBe(0);
    await userEvent.click(mark(/^OK —/));
    expect(getWorkInProgress()).toBe(1);
    answer({ data: { aplicado: true, punto: { ...CHECKLIST.estancias[0].puntos[0], resultado: "OK" } } });
    await waitFor(() => expect(getWorkInProgress()).toBe(0));

    let prepared;
    procesarFoto.mockReturnValueOnce(new Promise((resolve) => (prepared = resolve)));
    await userEvent.click(within(screen.getByRole("group", { name: "Encimera" })).getByRole("button", { name: /Añadir foto/ }));
    fireEvent.change(await screen.findByLabelText("Seleccionar archivo"), {
      target: { files: [new File(["x"], "f.jpg", { type: "image/jpeg" })] },
    });
    await waitFor(() => expect(getWorkInProgress()).toBe(1));
    prepared({ hash: "a".repeat(64), miniatura: MINI });
    await waitFor(() => expect(getWorkInProgress()).toBe(0));
  });
});

const mark = (name) => within(screen.getByRole("group", { name: "Encimera" })).getByRole("button", { name });

describe("InspectionForm: finalizar no se puede hacer sin querer", () => {
  it("pide confirmación y, si se cancela, no toca el servidor", async () => {
    window.confirm.mockReturnValue(false);
    render(<InspectionForm inspectionId={5} />);
    await waitFor(() => expect(screen.getByRole("button", { name: "Finalizar inspección" }).disabled).toBe(false));
    await userEvent.click(screen.getByRole("button", { name: "Finalizar inspección" }));
    await waitFor(() => expect(window.confirm).toHaveBeenCalledWith(expect.stringMatching(/no podrás añadir más fotos/)));
    expect(api.patch).not.toHaveBeenCalled();

    window.confirm.mockReturnValue(true);
    api.patch.mockRejectedValue(new Error("sin red"));
    await userEvent.click(screen.getByRole("button", { name: "Finalizar inspección" }));
    await waitFor(() => expect(api.patch).toHaveBeenCalledWith("/inspecciones/5/", { estado: "COMPLETADA" }));
  });

  it("el botón que se acaba de pulsar no se convierte en «Finalizar»", async () => {
    irAlPaso2();
    const pressed = screen.getByRole("button", { name: "Elegir otra estancia" });
    await userEvent.click(pressed);
    expect(screen.getByRole("button", { name: "Finalizar inspección" })).not.toBe(pressed);
  });

  it("mientras carga el checklist no deja finalizar", async () => {
    let load;
    api.get.mockReturnValue(new Promise((resolve) => (load = resolve)));
    render(<InspectionForm inspectionId={5} />);
    expect(screen.getByRole("button", { name: "Finalizar inspección" }).disabled).toBe(true);
    load(SIN_CHECKLIST);
    await waitFor(() => expect(screen.getByRole("button", { name: "Finalizar inspección" }).disabled).toBe(false));
  });
});

describe("InspectionForm: nota y marca seguidas", () => {
  const note = () => within(screen.getByRole("group", { name: "Encimera" })).getByLabelText(/Nota/);

  it("al salir de la nota el punto no se vuelve a crear: el toque siguiente llega y el foco no se pierde", async () => {
    api.get.mockResolvedValue(conChecklist());
    api.patch.mockReturnValue(new Promise(() => {}));
    await abrirCocina();
    const danger = mark(/^Daño —/);
    await userEvent.type(note(), "Quemadura");
    await userEvent.tab();
    expect(danger.isConnected).toBe(true);
    expect(mark(/^Daño —/)).toBe(danger);
    expect(document.activeElement).not.toBe(document.body);
  });

  it("si la nota aún no ha llegado, la marca siguiente la lleva también: el servidor descarta la más antigua", async () => {
    api.get.mockResolvedValue(conChecklist());
    api.patch.mockReturnValue(new Promise(() => {}));
    await abrirCocina();
    fireEvent.change(note(), { target: { value: "Quemadura" } });
    fireEvent.blur(note());
    await userEvent.click(mark(/^Daño —/));
    expect(api.patch).toHaveBeenCalledTimes(2);
    expect(api.patch.mock.calls[1][1]).toMatchObject({ nota: "Quemadura", resultado: "DANO" });
  });

  it("si el servidor rechaza las dos, se deshacen las dos", async () => {
    api.get.mockResolvedValue(conChecklist());
    const rejections = [];
    api.patch.mockImplementation(() => new Promise((_, reject) => rejections.push(reject)));
    await abrirCocina();
    fireEvent.change(note(), { target: { value: "Quemadura" } });
    fireEvent.blur(note());
    await userEvent.click(mark(/^Daño —/));
    const error = { response: { status: 409, data: { error: "Ya está completada." } } };
    rejections.forEach((reject) => reject(error));
    expect(await screen.findByText(/Ya está completada/)).toBeTruthy();
    expect(note().value).toBe("");
    expect(mark(/^Daño —/).getAttribute("aria-pressed")).toBe("false");
  });

  it("si la nota se guardó y solo se rechaza el resultado, la nota se queda", async () => {
    api.get.mockResolvedValue(conChecklist());
    const requests = [];
    api.patch.mockImplementation(() => new Promise((resolve, reject) => requests.push({ resolve, reject })));
    await abrirCocina();
    fireEvent.change(note(), { target: { value: "Quemadura" } });
    fireEvent.blur(note());
    await userEvent.click(mark(/^Daño —/));
    requests[0].resolve({ data: { aplicado: true, punto: { ...CHECKLIST.estancias[0].puntos[0], nota: "Quemadura" } } });
    await waitFor(() => expect(offline.quitarMarcaOffline).toHaveBeenCalled());
    requests[1].reject({ response: { status: 409, data: { error: "Ya está completada." } } });
    expect(await screen.findByText(/Ya está completada/)).toBeTruthy();
    expect(note().value).toBe("Quemadura");
    expect(mark(/^Daño —/).getAttribute("aria-pressed")).toBe("false");
  });

  it("con una marca en camino no se puede finalizar: llegaría tarde y se perdería", async () => {
    api.get.mockResolvedValue(conChecklist({ 10: { resultado: "OK" }, 11: { resultado: "NO_APLICA" } }));
    api.patch.mockReturnValue(new Promise(() => {}));
    render(<InspectionForm inspectionId={5} />);
    await userEvent.click(await screen.findByRole("button", { name: /Cocina, 2 de 2/ }));
    fireEvent.change(note(), { target: { value: "Quemadura" } });
    fireEvent.blur(note());
    await userEvent.click(screen.getByRole("button", { name: "Volver a estancias" }));
    await userEvent.click(screen.getByRole("button", { name: "Finalizar inspección" }));
    expect(await screen.findByText(/Todavía se está guardando una marca/)).toBeTruthy();
    expect(window.confirm).not.toHaveBeenCalled();
    expect(api.patch).toHaveBeenCalledTimes(1);
  });
});

describe("InspectionForm: avisos de la barra", () => {
  it("un aviso repetido se vuelve a pintar para que se anuncie otra vez", async () => {
    api.get.mockResolvedValue(conChecklist());
    render(<InspectionForm inspectionId={5} />);
    await screen.findByText(/Checklist · Vivienda/);
    await userEvent.click(screen.getByRole("button", { name: "Finalizar inspección" }));
    const first = await screen.findByText(/Faltan puntos del checklist/);
    await userEvent.click(screen.getByRole("button", { name: "Finalizar inspección" }));
    await waitFor(() => expect(first.isConnected).toBe(false));
    expect(screen.getByText(/Faltan puntos del checklist/).closest('[role="alert"]')).toBeTruthy();
  });

  it("al entrar en una estancia se va el aviso anterior", async () => {
    api.get.mockResolvedValue(conChecklist());
    render(<InspectionForm inspectionId={5} />);
    await screen.findByText(/Checklist · Vivienda/);
    await userEvent.click(screen.getByRole("button", { name: "Finalizar inspección" }));
    await screen.findByText(/Faltan puntos del checklist/);
    await userEvent.click(screen.getByRole("button", { name: /Cocina, 0 de 2/ }));
    expect(screen.queryByText(/Faltan puntos del checklist/)).toBeNull();
  });
});

describe("InspectionForm: al finalizar", () => {
  it("avisa a la página cuando el servidor la da por cerrada, no antes", async () => {
    const onCompleted = vi.fn();
    let answer;
    api.patch.mockReturnValue(new Promise((resolve) => (answer = resolve)));
    render(<InspectionForm inspectionId={5} onCompleted={onCompleted} />);
    await waitFor(() => expect(screen.getByRole("button", { name: "Finalizar inspección" }).disabled).toBe(false));
    await userEvent.click(screen.getByRole("button", { name: "Finalizar inspección" }));
    await screen.findByText("Finalizando inspección…");
    expect(onCompleted).not.toHaveBeenCalled();
    answer({ data: {} });
    await waitFor(() => expect(onCompleted).toHaveBeenCalledTimes(1));
  });

  it("si el servidor la rechaza, no avisa a la página", async () => {
    const onCompleted = vi.fn();
    api.patch.mockRejectedValue(new Error("sin red"));
    render(<InspectionForm inspectionId={5} onCompleted={onCompleted} />);
    await waitFor(() => expect(screen.getByRole("button", { name: "Finalizar inspección" }).disabled).toBe(false));
    await userEvent.click(screen.getByRole("button", { name: "Finalizar inspección" }));
    expect(await screen.findByText(/Error al finalizar la inspección/)).toBeTruthy();
    expect(onCompleted).not.toHaveBeenCalled();
  });
});

describe("InspectionForm: avisos con la cámara del ordenador abierta", () => {
  const pick = () =>
    fireEvent.change(screen.getByLabelText("Seleccionar archivo"), {
      target: { files: [new File(["x"], "f.jpg", { type: "image/jpeg" })] },
    });
  const openCamera = async () => {
    irAlPaso2();
    await userEvent.click(screen.getByRole("button", { name: /Abrir cámara/ }));
  };

  it("cada foto se anuncia una vez, en la cámara; al cerrarla sale el resumen", async () => {
    await openCamera();
    pick();
    await screen.findByText("1 foto hecha");
    expect(screen.queryByText(/Foto guardada/)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Hecho, cerrar la cámara" }));
    expect(screen.getByText(/Foto guardada \(1 en esta visita\)/)).toBeTruthy();
  });

  it("si no se guarda, lo dice solo la cámara", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    offline.saveEvidenceOffline.mockRejectedValue(new Error("QuotaExceededError"));
    await openCamera();
    pick();
    await screen.findByText(/La última foto no se ha guardado/);
    expect(screen.queryByText(/No se ha podido guardar la foto/)).toBeNull();
  });

  it("lo que no es de la foto se sigue anunciando: una marca rechazada", async () => {
    api.get.mockResolvedValue(conChecklist());
    let reject;
    api.patch.mockReturnValue(new Promise((_, r) => (reject = r)));
    render(<InspectionForm inspectionId={5} />);
    await userEvent.click(await screen.findByRole("button", { name: /Cocina, 0 de 2/ }));
    await userEvent.click(mark(/^OK —/));
    await userEvent.click(within(screen.getByRole("group", { name: "Encimera" })).getByRole("button", { name: /Añadir foto/ }));
    reject({ response: { status: 400, data: { error: "No válida." } } });
    expect((await screen.findByText(/No se ha guardado la marca/)).closest('[role="alert"]')).toBeTruthy();
    expect(screen.getByRole("dialog", { name: "Cámara" })).toBeTruthy();
  });
});
