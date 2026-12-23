// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../../services/api", () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn() },
}));

const { default: api } = await import("../../../services/api");
const { default: ApiKeysSection } = await import("../ApiKeysSection");
const { default: DestinosWebhook } = await import("../DestinosWebhook");

beforeEach(() => {
  vi.clearAllMocks();
  api.post.mockReset();
  api.get.mockResolvedValue({ data: [] });
});
afterEach(cleanup);

const rechazo = (status, data) => ({ response: { status, data } });
// El interceptor de api.js redacta el 429 en err.message
const demasiadas = () =>
  Object.assign(new Error("Demasiados intentos. Espera un minuto."), { response: { status: 429, data: { detail: "x" } } });
// Texto de todo lo que describe al campo (ayuda y error)
const avisoDe = (campo) =>
  (campo.getAttribute("aria-describedby") ?? "")
    .split(" ")
    .filter(Boolean)
    .map((id) => document.getElementById(id).textContent)
    .join(" ");

describe("Integraciones: alta de API key", () => {
  const abrir = async () => {
    render(<ApiKeysSection />);
    await userEvent.click(screen.getByRole("button", { name: "+ Nueva API key" }));
  };
  const campoNombre = () => screen.getByLabelText(/^Nombre descriptivo/);
  const crear = () => userEvent.click(screen.getByRole("button", { name: "Crear API key" }));

  it("sin nombre avisa en el campo, lo enfoca y no la envía", async () => {
    await abrir();
    await userEvent.type(campoNombre(), "   ");
    await crear();
    expect(campoNombre().getAttribute("aria-invalid")).toBe("true");
    expect(avisoDe(campoNombre())).toMatch(/nombre/);
    expect(document.activeElement).toBe(campoNombre());
    expect(api.post).not.toHaveBeenCalled();
  });

  it("el aviso se quita al escribir", async () => {
    await abrir();
    await crear();
    await userEvent.type(campoNombre(), "G");
    expect(campoNombre().getAttribute("aria-invalid")).toBeNull();
  });

  it("un rechazo del servidor se enseña en su campo", async () => {
    api.post.mockRejectedValue(rechazo(400, { nombre: ["Asegúrese de que este campo no tenga más de 100 caracteres."] }));
    await abrir();
    await userEvent.type(campoNombre(), "Guesty");
    await crear();
    await waitFor(() => expect(document.activeElement).toBe(campoNombre()));
    expect(avisoDe(campoNombre())).toMatch(/100 caracteres/);
  });

  it("un 500 avisa en el formulario y conserva lo escrito", async () => {
    api.post.mockRejectedValue(rechazo(500, "<h1>Error</h1>"));
    await abrir();
    await userEvent.type(campoNombre(), "Guesty");
    await crear();
    const aviso = await screen.findByRole("alert");
    expect(aviso.textContent).toMatch(/servidor/);
    expect(aviso.textContent).not.toMatch(/<h1>/);
    await waitFor(() => expect(document.activeElement).toBe(aviso));
    expect(campoNombre().value).toBe("Guesty");
  });

  it.each([
    ["demasiados intentos", demasiadas, /Espera un minuto/],
    ["sin conexión", () => new Error("Network Error"), /conexión/],
  ])("%s: avisa en el formulario", async (_, error, texto) => {
    api.post.mockRejectedValue(error());
    await abrir();
    await userEvent.type(campoNombre(), "Guesty");
    await crear();
    expect((await screen.findByRole("alert")).textContent).toMatch(texto);
    expect(campoNombre().value).toBe("Guesty");
  });

  it("al reenviar se olvida el error anterior del servidor", async () => {
    api.post
      .mockRejectedValueOnce(rechazo(400, { nombre: ["Nombre repetido."] }))
      .mockResolvedValueOnce({ data: { nombre: "Guesty 2", clave: "ck_live_def" } });
    await abrir();
    await userEvent.type(campoNombre(), "Guesty");
    await crear();
    await waitFor(() => expect(avisoDe(campoNombre())).toMatch(/repetido/));
    await crear();
    expect(await screen.findByDisplayValue("ck_live_def")).toBeTruthy();
    expect(screen.queryByText(/repetido/)).toBeNull();
  });

  it("al crearla envía el nombre sin espacios y enseña la clave una vez", async () => {
    api.post.mockResolvedValue({ data: { nombre: "Guesty", clave: "ck_live_abc" } });
    await abrir();
    await userEvent.type(campoNombre(), "  Guesty  ");
    await crear();
    expect(api.post).toHaveBeenCalledWith("/integraciones/api-keys/", { nombre: "Guesty" });
    expect(await screen.findByDisplayValue("ck_live_abc")).toBeTruthy();
  });
});

describe("Integraciones: alta de destino de webhook", () => {
  const abrir = async () => {
    render(<DestinosWebhook destinos={[]} cargando={false} error={null} recargar={vi.fn()} />);
    await userEvent.click(screen.getByRole("button", { name: "+ Nuevo destino" }));
  };
  const campoUrl = () => screen.getByLabelText(/^URL/);
  const casillas = () => screen.getAllByRole("checkbox");
  const crear = () => userEvent.click(screen.getByRole("button", { name: "Crear destino" }));

  it("sin URL ni eventos avisa en los dos, enfoca la URL y no lo envía", async () => {
    await abrir();
    for (const casilla of casillas()) await userEvent.click(casilla);
    await crear();
    expect(avisoDe(campoUrl())).toMatch(/Escribe la URL/);
    expect(document.activeElement).toBe(campoUrl());
    expect(casillas()[0].getAttribute("aria-invalid")).toBe("true");
    expect(avisoDe(casillas()[0])).toMatch(/al menos un evento/);
    expect(api.post).not.toHaveBeenCalled();
  });

  it("sin eventos, el foco va a la primera casilla", async () => {
    await abrir();
    await userEvent.type(campoUrl(), "https://erp.ejemplo.com/hooks");
    for (const casilla of casillas()) await userEvent.click(casilla);
    await crear();
    expect(document.activeElement).toBe(casillas()[0]);
    await userEvent.click(casillas()[1]);
    expect(casillas()[0].getAttribute("aria-invalid")).toBeNull();
  });

  it("con varios errores, el foco va al primero del formulario", async () => {
    await abrir();
    await userEvent.type(screen.getByLabelText(/^Nombre/), "n".repeat(101));
    for (const casilla of casillas()) await userEvent.click(casilla);
    await crear();
    expect(document.activeElement).toBe(screen.getByLabelText(/^Nombre/));
    expect(avisoDe(screen.getByLabelText(/^Nombre/))).toMatch(/100 caracteres/);
    expect(campoUrl().getAttribute("aria-invalid")).toBe("true");
    expect(casillas()[0].getAttribute("aria-invalid")).toBe("true");
  });

  it("el motivo del servidor sobre los eventos se enseña en las casillas", async () => {
    api.post.mockRejectedValue(rechazo(400, { eventos: { 0: ["«x» no es una opción válida."] } }));
    await abrir();
    await userEvent.type(campoUrl(), "https://erp.ejemplo.com/hooks");
    await crear();
    await waitFor(() => expect(document.activeElement).toBe(casillas()[0]));
    expect(avisoDe(casillas()[0])).toMatch(/no es una opción válida/);
  });

  it("demasiados intentos: avisa en el formulario y enfoca el aviso", async () => {
    api.post.mockRejectedValue(demasiadas());
    await abrir();
    await userEvent.type(campoUrl(), "https://erp.ejemplo.com/hooks");
    await crear();
    const aviso = await screen.findByRole("alert");
    expect(aviso.textContent).toMatch(/Espera un minuto/);
    await waitFor(() => expect(document.activeElement).toBe(aviso));
  });

  it("al reenviar, un error nuevo sustituye al anterior", async () => {
    api.post
      .mockRejectedValueOnce(rechazo(400, { url: ["La URL debe usar https."] }))
      .mockRejectedValueOnce(rechazo(400, { detail: "Máximo de 5 destinos activos." }));
    await abrir();
    await userEvent.type(campoUrl(), "http://erp.ejemplo.com/hooks");
    await crear();
    await waitFor(() => expect(avisoDe(campoUrl())).toMatch(/https/));
    await crear();
    await waitFor(() => expect(screen.getByRole("alert").textContent).toMatch(/Máximo/));
    expect(campoUrl().getAttribute("aria-invalid")).toBeNull();
    expect(screen.getAllByRole("alert")).toHaveLength(1);
  });

  it("una URL que no es http ni https no se envía", async () => {
    await abrir();
    await userEvent.type(campoUrl(), "ftp://erp.ejemplo.com");
    await crear();
    expect(avisoDe(campoUrl())).toMatch(/https:\/\//);
    expect(api.post).not.toHaveBeenCalled();
  });

  it("el motivo del servidor sobre la URL se enseña en su campo", async () => {
    api.post.mockRejectedValue(rechazo(400, { url: ["No se permiten IPs privadas, loopback o link-local."] }));
    await abrir();
    await userEvent.type(campoUrl(), "https://10.0.0.1/hooks");
    await crear();
    await waitFor(() => expect(document.activeElement).toBe(campoUrl()));
    expect(avisoDe(campoUrl())).toMatch(/IPs privadas/);
  });

  it("el tope de destinos activos sale como aviso general y conserva lo escrito", async () => {
    api.post.mockRejectedValue(rechazo(400, { detail: "Máximo de 5 destinos activos." }));
    await abrir();
    await userEvent.type(campoUrl(), "https://erp.ejemplo.com/hooks");
    await crear();
    const aviso = await screen.findByRole("alert");
    expect(aviso.textContent).toMatch(/Máximo de 5 destinos activos/);
    await waitFor(() => expect(document.activeElement).toBe(aviso));
    expect(campoUrl().value).toBe("https://erp.ejemplo.com/hooks");
  });

  it("al crearlo envía los datos limpios y enseña el secreto", async () => {
    api.post.mockResolvedValue({ data: { url: "https://erp.ejemplo.com/hooks", secreto: "whsec_123" } });
    await abrir();
    await userEvent.type(screen.getByLabelText(/^Nombre/), " ERP ");
    await userEvent.type(campoUrl(), " https://erp.ejemplo.com/hooks ");
    await crear();
    expect(api.post).toHaveBeenCalledWith("/integraciones/destinos/", {
      nombre: "ERP",
      url: "https://erp.ejemplo.com/hooks",
      eventos: ["inspeccion.completada", "pdf.listo", "manifiesto.sellado", "inspeccion.reabierta"],
    });
    expect(await screen.findByDisplayValue("whsec_123")).toBeTruthy();
  });
});
