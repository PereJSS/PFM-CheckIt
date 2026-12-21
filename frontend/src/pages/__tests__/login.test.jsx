// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../services/api", () => ({ default: { post: vi.fn(), get: vi.fn() } }));

const { default: api } = await import("../../services/api");
const { default: Login } = await import("../login");

beforeEach(() => {
  vi.clearAllMocks();
  sessionStorage.clear();
});
afterEach(cleanup);

describe("Login: rol recordado (#15)", () => {
  it("guarda el rol del usuario que entra, no el de una sesión anterior", async () => {
    sessionStorage.setItem("rol", "ADMINISTRADOR");
    api.post.mockResolvedValue({ data: { access: "a", refresh: "r" } });
    api.get.mockResolvedValue({ data: { role: " operario " } });
    render(<MemoryRouter><Login /></MemoryRouter>);
    await userEvent.type(screen.getByLabelText(/Usuario/i), "op");
    await userEvent.type(screen.getByLabelText(/Contraseña/i), "clave");
    await userEvent.click(screen.getByRole("button", { name: /Entrar/i }));
    await waitFor(() => expect(sessionStorage.getItem("rol")).toBe("OPERARIO"));
  });
});

describe("Login: registro cerrado (B3)", () => {
  it("no enlaza a un registro público", () => {
    render(<MemoryRouter><Login /></MemoryRouter>);
    expect(screen.queryByRole("link", { name: /Regístrate/i })).toBeNull();
  });
});

describe("Login: título de la pestaña", () => {
  it("dice que es la pantalla de iniciar sesión", () => {
    render(<MemoryRouter><Login /></MemoryRouter>);
    expect(document.title).toBe("Iniciar sesión · CheckIt");
  });
});

describe("Login: validación y avisos", () => {
  const entrar = async (usuario, clave) => {
    render(<MemoryRouter><Login /></MemoryRouter>);
    if (usuario) await userEvent.type(screen.getByLabelText(/Usuario/i), usuario);
    if (clave) await userEvent.type(screen.getByLabelText(/Contraseña/i), clave);
    await userEvent.click(screen.getByRole("button", { name: /Entrar/i }));
  };

  it("sin datos no llama al servidor: avisa en cada campo y enfoca el primero", async () => {
    await entrar();
    const usuario = screen.getByLabelText(/Usuario/i);
    expect(api.post).not.toHaveBeenCalled();
    expect(usuario.getAttribute("aria-invalid")).toBe("true");
    expect(document.getElementById(usuario.getAttribute("aria-describedby")).textContent).toContain("Escribe tu usuario.");
    expect(document.activeElement).toBe(usuario);
    expect(screen.getByText(/Escribe tu contraseña\./)).toBeTruthy();
  });

  it("al escribir se quita el aviso de ese campo, no el del otro", async () => {
    await entrar();
    await userEvent.type(screen.getByLabelText(/Usuario/i), "a");
    expect(screen.queryByText(/Escribe tu usuario\./)).toBeNull();
    expect(screen.getByText(/Escribe tu contraseña\./)).toBeTruthy();
  });

  it.each([
    ["401", { response: { status: 401 } }, /Usuario o contraseña incorrectos/],
    ["sin conexión", { message: "Network Error" }, /conexión/],
    ["500", { response: { status: 500 } }, /servidor/],
    ["429", { response: { status: 429 }, message: "Demasiados intentos. Espera 1 minuto." }, /Demasiados intentos/],
  ])("%s: dice lo que ha pasado", async (_caso, fallo, mensaje) => {
    api.post.mockRejectedValue(Object.assign(new Error(fallo.message ?? "x"), fallo));
    await entrar("ana", "clave");
    expect((await screen.findByRole("alert")).textContent).toMatch(mensaje);
  });
});
