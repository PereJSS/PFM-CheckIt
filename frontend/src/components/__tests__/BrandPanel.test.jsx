// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../services/api", () => ({
  default: { get: vi.fn(), patch: vi.fn(), put: vi.fn(), delete: vi.fn() },
  salir: vi.fn(),
}));

const { default: api } = await import("../../services/api");
const { default: BrandPanel } = await import("../BrandPanel");

const LOGO = "data:image/png;base64,AAAA";
const png = (size = 10, type = "image/png") => {
  const file = new File(["x"], "logo.png", { type });
  Object.defineProperty(file, "size", { value: size });
  return file;
};
const rejected = (status, data) => Object.assign(new Error("HTTP"), { response: { status, data } });
const open = async (data = { display_name: "Casa Ejemplo", logo: LOGO }) => {
  api.get.mockResolvedValue({ data });
  render(<BrandPanel />);
  return screen.findByLabelText("Nombre en el acta");
};

const alerts = () => screen.queryAllByRole("alert").map((a) => a.textContent).join(" ");
const deferred = () => {
  let resolve;
  const promise = new Promise((done) => (resolve = done));
  return { promise, resolve };
};

beforeEach(() => {
  vi.resetAllMocks();
  vi.spyOn(window, "confirm").mockReturnValue(true);
});
afterEach(cleanup);

describe("Marca del cliente", () => {
  it("carga lo guardado y enseña cómo queda en el acta", async () => {
    expect((await open()).value).toBe("Casa Ejemplo");
    expect(screen.getByRole("img", { name: "Tu logotipo" }).getAttribute("src")).toBe(LOGO);
    expect(screen.getByText("Inspección encargada por")).toBeTruthy();
  });

  it("sin marca dice que el acta sale sin ella", async () => {
    await open({ display_name: "", logo: null });
    expect(screen.getByText(/sin marca/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Quitar logotipo" })).toBeNull();
  });

  it("si no carga, avisa y no enseña un formulario vacío que borraría lo guardado", async () => {
    api.get.mockRejectedValue(rejected(500, {}));
    render(<BrandPanel />);
    expect((await screen.findByRole("alert")).textContent).toContain("No se pudo cargar");
    expect(screen.queryByLabelText("Nombre en el acta")).toBeNull();
    const retry = screen.getByRole("button", { name: "Reintentar" });
    await userEvent.click(retry);
    await waitFor(() => expect(retry.textContent).toBe("Reintentar"));
    expect(document.activeElement).toBe(retry);
    api.get.mockResolvedValue({ data: { display_name: "Casa", logo: null } });
    await userEvent.click(retry);
    const field = await screen.findByLabelText("Nombre en el acta");
    expect(field.value).toBe("Casa");
    expect(document.activeElement).toBe(field);
  });

  it("guarda el nombre y lo anuncia", async () => {
    const field = await open();
    api.patch.mockResolvedValue({ data: { display_name: "Otra", logo: LOGO } });
    const status = screen.getByRole("status");
    expect(status.textContent).toBe("");
    await userEvent.clear(field);
    await userEvent.type(field, "Otra");
    await userEvent.click(screen.getByRole("button", { name: "Guardar nombre" }));
    expect(api.patch).toHaveBeenCalledWith("/brand/", { display_name: "Otra" });
    await waitFor(() => expect(status.textContent).toContain("Nombre guardado"));
  });

  it("un nombre rechazado sale en su campo, con el foco", async () => {
    const field = await open();
    api.patch.mockRejectedValue(rejected(400, { display_name: ["El nombre es largo."] }));
    await userEvent.click(screen.getByRole("button", { name: "Guardar nombre" }));
    await screen.findByText("El nombre es largo.");
    expect(field.getAttribute("aria-invalid")).toBe("true");
    expect(document.activeElement).toBe(field);
  });

  it("sube el logotipo al elegirlo sin perder el nombre a medio escribir", async () => {
    const field = await open({ display_name: "", logo: null });
    api.put.mockResolvedValue({ data: { display_name: "", logo: LOGO } });
    await userEvent.type(field, "A medias");
    const file = png();
    await userEvent.upload(screen.getByLabelText("Logotipo"), file);
    await screen.findByRole("img", { name: "Tu logotipo" });
    const [url, body] = api.put.mock.calls[0];
    expect(url).toBe("/brand/logo/");
    expect(body.get("logo").name).toBe("logo.png");
    expect(field.value).toBe("A medias");
    expect(screen.getByRole("status").textContent).toContain("Logotipo guardado");
  });

  it.each([
    ["pesado", png(2 * 1024 * 1024 + 1), /2 MB/],
    ["que no es PNG ni JPG", png(10, "image/svg+xml"), /PNG o JPG/],
  ])("un archivo %s no se envía", async (_, file, message) => {
    await open();
    // fireEvent: userEvent respeta `accept` y no dejaría elegirlo, pero el navegador sí permite
    fireEvent.change(screen.getByLabelText("Logotipo"), { target: { files: [file] } });
    expect(await screen.findByText(message, { selector: "[id$='-error']" })).toBeTruthy();
    expect(api.put).not.toHaveBeenCalled();
  });

  it("si el servidor rechaza el logotipo, dice por qué y conserva el anterior", async () => {
    await open();
    api.put.mockRejectedValue(rejected(400, { logo: ["El logotipo no puede ser una imagen animada."] }));
    const input = screen.getByLabelText("Logotipo");
    screen.getByRole("button", { name: "Guardar nombre" }).focus();
    fireEvent.change(input, { target: { files: [png()] } });
    await screen.findByText("El logotipo no puede ser una imagen animada.", { selector: "[id$='-error']" });
    expect(document.activeElement).toBe(input);
    // El foco ya estaba en el campo y no se vuelve a leer: lo dice la región viva
    expect(alerts()).toContain("imagen animada");
    expect(screen.getByRole("img", { name: "Tu logotipo" })).toBeTruthy();
  });

  it("quita el logotipo tras confirmar y lleva el foco al campo", async () => {
    await open();
    window.confirm.mockReturnValueOnce(false);
    await userEvent.click(screen.getByRole("button", { name: "Quitar logotipo" }));
    expect(api.delete).not.toHaveBeenCalled();
    api.delete.mockResolvedValue({});
    await userEvent.click(screen.getByRole("button", { name: "Quitar logotipo" }));
    await waitFor(() => expect(screen.queryByRole("img", { name: "Tu logotipo" })).toBeNull());
    expect(api.delete).toHaveBeenCalledWith("/brand/logo/");
    expect(document.activeElement).toBe(screen.getByLabelText("Logotipo"));
  });

  it("sin conexión al guardar, avisa y deja reintentar", async () => {
    await open();
    api.patch.mockRejectedValue(new Error("Network Error"));
    await userEvent.click(screen.getByRole("button", { name: "Guardar nombre" }));
    await waitFor(() => expect(alerts()).toMatch(/conexión|conectar/i));
    api.patch.mockResolvedValue({ data: { display_name: "Casa Ejemplo", logo: LOGO } });
    await userEvent.click(screen.getByRole("button", { name: "Guardar nombre" }));
    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("Nombre guardado"));
  });

  it("un logotipo elegido mientras se guarda el nombre no se pierde en silencio", async () => {
    await open();
    const saving = deferred();
    api.patch.mockReturnValue(saving.promise);
    const button = screen.getByRole("button", { name: "Guardar nombre" });
    await userEvent.click(button);
    // Con `disabled` el navegador soltaría el foco en <body>
    expect(button.disabled).toBe(false);
    expect(button.getAttribute("aria-disabled")).toBe("true");
    await userEvent.click(button);
    expect(api.patch).toHaveBeenCalledTimes(1);
    fireEvent.change(screen.getByLabelText("Logotipo"), { target: { files: [png()] } });
    await screen.findByText(/Espera a que termine/, { selector: "[id$='-error']" });
    expect(api.put).not.toHaveBeenCalled();
    saving.resolve({ data: { display_name: "Casa Ejemplo", logo: LOGO } });
    await waitFor(() => expect(button.getAttribute("aria-disabled")).toBe("false"));
  });

  it("lo que se escribe mientras se guarda el nombre se conserva, y dice que falta guardarlo", async () => {
    const field = await open({ display_name: "", logo: null });
    const saving = deferred();
    api.patch.mockReturnValue(saving.promise);
    await userEvent.type(field, "Casa");
    expect(screen.getByText(/sin guardar/i)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Guardar nombre" }));
    await userEvent.type(field, " Nueva");
    saving.resolve({ data: { display_name: "Casa", logo: null } });
    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("Nombre guardado"));
    expect(field.value).toBe("Casa Nueva");
    expect(screen.getByText(/sin guardar/i)).toBeTruthy();
    await userEvent.clear(field);
    await userEvent.type(field, "Casa");
    expect(screen.queryByText(/sin guardar/i)).toBeNull();
  });

  it("mientras quita el logotipo no dice que lo guarda", async () => {
    await open();
    const removing = deferred();
    api.delete.mockReturnValue(removing.promise);
    await userEvent.click(screen.getByRole("button", { name: "Quitar logotipo" }));
    expect(screen.getByRole("status").textContent).toBe("Quitando el logotipo…");
    removing.resolve({});
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("Logotipo quitado."));
  });
});
