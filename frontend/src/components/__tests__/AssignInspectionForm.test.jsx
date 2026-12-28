// @vitest-environment jsdom
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../services/api", () => ({ default: { post: vi.fn(), patch: vi.fn() } }));
const { default: api } = await import("../../services/api");
const { default: AssignInspectionForm } = await import("../AssignInspectionForm");

const DONE = { propiedad: 1, propiedad_nombre: "Piso", estado: "COMPLETADA", fecha_creacion: "2026-11-19T10:00:00Z", kind: null, baseline: null };
const LIST = [
  { ...DONE, id: 4, kind: "CHECK_IN" },
  { ...DONE, id: 9 },
  { ...DONE, id: 10, estado: "EN_PROGRESO" },
  { ...DONE, id: 11, propiedad: 2 },
];
// Como las crea el PMS: salida con referencia y sin operario
const FROM_PMS = { ...DONE, id: 12, estado: "PENDIENTE", kind: "CHECK_OUT", baseline: 9, operario: null, operario_nombre: null };
const PROPS = {
  inspections: LIST,
  propiedades: [{ id: 1, nombre: "Piso" }, { id: 2, nombre: "Ático" }, { id: 3, nombre: "Nuevo" }],
  operarios: [{ id: 5, nombre: "Ana" }, { id: 6, nombre: "Luis" }],
};

const rejection = (status, data) => Object.assign(new Error("x"), { response: { status, data } });
const setup = (extra = {}) => {
  const onSaved = vi.fn();
  const onRejected = vi.fn();
  const build = (more = {}) => <AssignInspectionForm {...PROPS} {...extra} {...more} onSaved={onSaved} onRejected={onRejected} />;
  const { rerender } = render(build());
  return { user: userEvent.setup(), onSaved, onRejected, update: (more) => rerender(build(more)) };
};
const select = (name) => screen.getByRole("combobox", { name });
const optionsOf = (name) => within(select(name)).getAllByRole("option").map((o) => o.textContent);
const save = (user) => user.click(screen.getByRole("button", { name: /Crear inspección|Guardar cambios/ }));
const fill = async (user, kind, propiedad = "1") => {
  await user.selectOptions(select("Propiedad"), propiedad);
  await user.selectOptions(select("Operario"), "5");
  if (kind) await user.selectOptions(select("Tipo"), kind);
};

beforeEach(() => {
  vi.clearAllMocks();
  api.post.mockResolvedValue({ data: {} });
  api.patch.mockResolvedValue({ data: {} });
});
afterEach(cleanup);

describe("AssignInspectionForm: alta", () => {
  const BASE = { propiedad: 1, operario: 5, estado: "PENDIENTE" };

  it.each([
    ["", { kind: null, baseline: null }],
    ["CHECK_IN", { kind: "CHECK_IN", baseline: null }],
    ["CHECK_OUT", { kind: "CHECK_OUT", baseline: 9 }],
  ])("con tipo «%s» manda lo que se ve", async (kind, expected) => {
    const { user, onSaved } = setup();
    await fill(user, kind);
    expect(screen.queryByRole("combobox", { name: "Comparar con" }) !== null).toBe(kind === "CHECK_OUT");
    await save(user);
    expect(api.post).toHaveBeenCalledExactlyOnceWith("/inspecciones/", { ...BASE, ...expected });
    expect(onSaved).toHaveBeenCalledOnce();
  });

  it("una salida propone la última completada y deja elegir otra o ninguna", async () => {
    const { user } = setup();
    await fill(user, "CHECK_OUT");
    expect(select("Comparar con").value).toBe("9");
    expect(optionsOf("Comparar con")).toEqual(["Ninguna", "#9 · 19/11/2026", "#4 · 19/11/2026 · Entrada"]);

    expect(screen.getByText(/^Propuesta/)).toBeTruthy();
    await user.selectOptions(select("Comparar con"), "4");
    expect(screen.queryByText(/^Propuesta/)).toBeNull(); // ya no es la propuesta
    await save(user);
    expect(api.post).toHaveBeenLastCalledWith("/inspecciones/", expect.objectContaining({ baseline: 4 }));
  });

  it("«Ninguna» manda null: sin el campo, el servidor elegiría la última", async () => {
    const { user } = setup();
    await fill(user, "CHECK_OUT");
    await user.selectOptions(select("Comparar con"), "");
    await save(user);
    expect(api.post.mock.calls[0][1]).toHaveProperty("baseline", null);
  });

  it("al cambiar de propiedad no queda la referencia del otro piso", async () => {
    const { user } = setup();
    await fill(user, "CHECK_OUT");
    await user.selectOptions(select("Comparar con"), "4");
    await user.selectOptions(select("Propiedad"), "2");
    expect(select("Comparar con").value).toBe("11");
    await user.selectOptions(select("Propiedad"), "3");
    expect(optionsOf("Comparar con")).toEqual(["Ninguna"]);
    expect(screen.getByText(/no tiene inspecciones anteriores completadas/)).toBeTruthy();
  });

  it("si el listado no ha cargado, deja que el servidor elija la referencia", async () => {
    const { user } = setup({ inspections: null });
    await fill(user, "CHECK_OUT");
    expect(select("Comparar con").disabled).toBe(true);
    await save(user);
    expect(api.post.mock.calls[0][1]).not.toHaveProperty("baseline");
  });

  it("un doble clic crea una sola inspección", async () => {
    api.post.mockReturnValue(new Promise(() => {}));
    const { user } = setup();
    await fill(user, "");
    const boton = screen.getByRole("button", { name: "Crear inspección" });
    await user.dblClick(boton);
    expect(api.post).toHaveBeenCalledOnce();
    expect(boton.getAttribute("aria-disabled")).toBe("true");
    expect(document.activeElement).toBe(boton); // no pierde el foco mientras guarda
  });

  it("la propuesta no cambia sola si se completa otra con el formulario abierto", async () => {
    const { user, update } = setup();
    await fill(user, "CHECK_OUT");
    update({ inspections: [...LIST, { ...DONE, id: 20 }] });
    expect(select("Comparar con").value).toBe("9");
  });

  it("si la elegida deja de valer, no la cambia por otra sin decirlo", async () => {
    const { user, update } = setup();
    await fill(user, "CHECK_OUT");
    await user.selectOptions(select("Comparar con"), "4");
    update({ inspections: LIST.filter((i) => i.id !== 4) });
    expect(select("Comparar con").value).toBe("4");
    expect(optionsOf("Comparar con")).toContain("#4 · ya no está disponible");
  });

  it("un rechazo de la referencia sale en su campo, con el foco, y recarga el listado", async () => {
    api.post.mockRejectedValue(rejection(400, { baseline: ["La inspección de referencia no está completada."] }));
    const { user, onSaved, onRejected } = setup();
    await fill(user, "CHECK_OUT");
    await save(user);
    const campo = select("Comparar con");
    expect(await screen.findByText(/no está completada/)).toBeTruthy();
    expect(campo.getAttribute("aria-invalid")).toBe("true");
    expect(document.activeElement).toBe(campo);
    expect(onRejected).toHaveBeenCalledOnce();
    expect(onSaved).not.toHaveBeenCalled();
    await save(user); // se puede reintentar
    expect(api.post).toHaveBeenCalledTimes(2);
  });
});

describe("AssignInspectionForm: edición", () => {
  it("asigna operario a una del PMS y manda solo eso", async () => {
    const { user, onSaved } = setup({ inspection: FROM_PMS });
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Editar la inspección #12 · Piso" }));
    expect(screen.queryByRole("combobox", { name: "Propiedad" })).toBeNull();
    expect(select("Comparar con").value).toBe("9");
    await user.selectOptions(select("Operario"), "6");
    await save(user);
    expect(api.patch).toHaveBeenCalledExactlyOnceWith("/inspecciones/12/", { operario: 6 });
    expect(onSaved).toHaveBeenCalledOnce();
  });

  it("al dejar de ser una salida quita también la referencia", async () => {
    const { user } = setup({ inspection: FROM_PMS });
    await user.selectOptions(select("Tipo"), "CHECK_IN");
    await save(user);
    expect(api.patch).toHaveBeenCalledWith("/inspecciones/12/", { kind: "CHECK_IN", baseline: null });
  });

  it("al cambiar de tipo manda siempre la referencia: otro pudo ponerla entretanto", async () => {
    const { user } = setup({ inspection: { ...FROM_PMS, kind: null, baseline: null } });
    await user.selectOptions(select("Tipo"), "CHECK_IN");
    await save(user);
    expect(api.patch).toHaveBeenCalledWith("/inspecciones/12/", { kind: "CHECK_IN", baseline: null });
  });

  it("al pasarla a salida manda la referencia propuesta", async () => {
    const { user } = setup({ inspection: { ...FROM_PMS, kind: null, baseline: null } });
    await user.selectOptions(select("Tipo"), "CHECK_OUT");
    await save(user);
    expect(api.patch).toHaveBeenCalledWith("/inspecciones/12/", { kind: "CHECK_OUT", baseline: 9 });
  });

  it("un rechazo de un campo que no se ve sale en el aviso general", async () => {
    api.patch.mockRejectedValue(rejection(400, { baseline: ["Quita la referencia."] }));
    const { user } = setup({ inspection: { ...FROM_PMS, kind: "CHECK_IN", baseline: null } });
    await user.selectOptions(select("Operario"), "5");
    await save(user);
    expect((await screen.findByRole("alert")).textContent).toMatch(/Quita la referencia/);
  });

  it("el operario se marca como obligatorio solo si ya tenía uno", () => {
    setup({ inspection: { ...FROM_PMS, operario: 5 } });
    expect(select("Operario").getAttribute("aria-required")).toBe("true");
    cleanup();
    setup({ inspection: FROM_PMS });
    expect(select("Operario").hasAttribute("aria-required")).toBe(false);
  });

  it("volver al tipo que tenía recupera su referencia, no la propuesta", async () => {
    const { user, onSaved } = setup({ inspection: { ...FROM_PMS, baseline: 4 } });
    await user.selectOptions(select("Tipo"), "");
    await user.selectOptions(select("Tipo"), "CHECK_OUT");
    expect(select("Comparar con").value).toBe("4");
    await save(user);
    expect(api.patch).not.toHaveBeenCalled(); // nada ha cambiado
    expect(onSaved).toHaveBeenCalledOnce();
  });

  it("una salida sin referencia sigue sin ella hasta que se elija", () => {
    setup({ inspection: { ...FROM_PMS, baseline: null } });
    expect(select("Comparar con").value).toBe("");
  });

  it("solo ofrece inspecciones anteriores a la que se edita", () => {
    setup({ inspection: { ...FROM_PMS, id: 7, baseline: 4 } });
    expect(optionsOf("Comparar con")).toEqual(["Ninguna", "#4 · 19/11/2026 · Entrada"]);
  });

  it("conserva a la vista un operario dado de baja y no permite dejarla sin asignar", async () => {
    const { user } = setup({ inspection: { ...FROM_PMS, operario: 99, operario_nombre: "Eva" } });
    expect(select("Operario").selectedOptions[0].textContent).toBe("Eva");
    await user.selectOptions(select("Operario"), "");
    await save(user);
    expect(document.activeElement).toBe(select("Operario"));
    expect(api.patch).not.toHaveBeenCalled();
  });

  it("si la completaron entretanto (409), lo explica en un aviso y recarga", async () => {
    api.patch.mockRejectedValue(rejection(409, { error: "La inspección está completada: ya no se puede cambiar." }));
    const { user, onRejected } = setup({ inspection: FROM_PMS });
    await user.selectOptions(select("Tipo"), "CHECK_IN");
    await save(user);
    const aviso = await screen.findByRole("alert");
    expect(aviso.textContent).toMatch(/está completada/);
    expect(document.activeElement).toBe(aviso);
    expect(onRejected).toHaveBeenCalledOnce();
  });
});
