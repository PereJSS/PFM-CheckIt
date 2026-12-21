// @vitest-environment jsdom
// ProtectedRoute (#15): sin red no se cierra la sesión; solo un 401/403 la cierra.
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../services/api", () => ({ default: { get: vi.fn() } }));
// El operario tiene encabezado y el admin no: así se prueban los dos destinos del foco
vi.mock("../pages/inspeccion", () => ({ default: () => <h1>Página del operario</h1> }));
vi.mock("../pages/admin", () => ({ default: () => <p>Página del admin</p> }));
vi.mock("../pages/login", () => ({ default: () => <p>Página de login</p> }));
vi.mock("../pages/register", () => ({ default: () => null }));
vi.mock("../pages/verificar", () => ({ default: () => null }));
vi.mock("../components/AvisoActualizacion", () => ({ default: () => null }));

const { default: api } = await import("../services/api");
const { default: App } = await import("../App");

const sinRed = () => Object.assign(new Error("Network Error"), { code: "ERR_NETWORK" });
const conEstado = (status) => Object.assign(new Error(`HTTP ${status}`), { response: { status } });

beforeEach(() => {
  vi.clearAllMocks();
  sessionStorage.clear();
  sessionStorage.setItem("access_token", "a");
  sessionStorage.setItem("refresh_token", "r");
  window.history.pushState({}, "", "/operario");
});
afterEach(cleanup);

describe("ProtectedRoute", () => {
  it("con red entra y recuerda el rol en la pestaña", async () => {
    api.get.mockResolvedValue({ data: { role: "OPERARIO" } });
    render(<App />);
    expect(await screen.findByText("Página del operario")).toBeTruthy();
    expect(sessionStorage.getItem("rol")).toBe("OPERARIO");
  });

  it("sin red usa el rol recordado y no cierra la sesión", async () => {
    sessionStorage.setItem("rol", "OPERARIO");
    api.get.mockRejectedValue(sinRed());
    render(<App />);
    expect(await screen.findByText("Página del operario")).toBeTruthy();
    expect(sessionStorage.getItem("refresh_token")).toBe("r");
  });

  it.each([500, 503, 429])("un %i tampoco cierra la sesión", async (status) => {
    sessionStorage.setItem("rol", "OPERARIO");
    api.get.mockRejectedValue(conEstado(status));
    render(<App />);
    expect(await screen.findByText("Página del operario")).toBeTruthy();
    expect(sessionStorage.getItem("access_token")).toBe("a");
  });

  it.each([503, 429])("un %i sin rol recordado deja reintentar", async (status) => {
    api.get.mockRejectedValue(conEstado(status));
    render(<App />);
    expect(await screen.findByRole("button", { name: "Reintentar" })).toBeTruthy();
    expect(sessionStorage.getItem("refresh_token")).toBe("r");
  });

  it("si reintentar vuelve a fallar, avisa otra vez", async () => {
    api.get.mockRejectedValue(sinRed());
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: "Reintentar" }));
    expect(await screen.findByRole("button", { name: "Reintentar" })).toBeTruthy();
    expect(api.get).toHaveBeenCalledTimes(2);
  });

  it("sin red y sin rol recordado, avisa y deja reintentar", async () => {
    api.get.mockRejectedValueOnce(sinRed());
    render(<App />);
    expect(await screen.findByText(/No se pudo comprobar la sesión: no hay conexión/)).toBeTruthy();
    expect(sessionStorage.getItem("refresh_token")).toBe("r");

    api.get.mockResolvedValueOnce({ data: { role: "OPERARIO" } });
    await userEvent.click(screen.getByRole("button", { name: "Reintentar" }));
    expect(await screen.findByText("Página del operario")).toBeTruthy();
  });

  it("un 401 cierra la sesión y lleva al login", async () => {
    sessionStorage.setItem("rol", "OPERARIO");
    api.get.mockRejectedValue(conEstado(401));
    render(<App />);
    expect(await screen.findByText("Página de login")).toBeTruthy();
    expect(sessionStorage.getItem("refresh_token")).toBeNull();
    expect(sessionStorage.getItem("rol")).toBeNull();
  });

  it("un 403 también cierra la sesión", async () => {
    api.get.mockRejectedValue(conEstado(403));
    sessionStorage.setItem("rol", "OPERARIO");
    render(<App />);
    expect(await screen.findByText("Página de login")).toBeTruthy();
    expect(sessionStorage.getItem("access_token")).toBeNull();
    expect(sessionStorage.getItem("rol")).toBeNull();
  });

  it("el rol recordado no da acceso a otra área: un operario no entra en el admin", async () => {
    sessionStorage.setItem("rol", "OPERARIO");
    window.history.pushState({}, "", "/");
    api.get.mockRejectedValue(sinRed());
    render(<App />);
    expect(await screen.findByText("Página del operario")).toBeTruthy();
    expect(screen.queryByText("Página del admin")).toBeNull();
  });
});

// Al pulsar «Reintentar» el botón desaparece: sin esto el foco caería en el <body> y un
// lector de pantalla no diría nada (WCAG 2.4.3)
describe("ProtectedRoute: foco tras «Reintentar»", () => {
  // El aviso (role=alert) se anuncia solo al aparecer; enfocarlo lo haría leer dos veces
  it("si vuelve a fallar, el foco va al nuevo «Reintentar» y el aviso se anuncia", async () => {
    api.get.mockRejectedValue(sinRed());
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: "Reintentar" }));
    expect(await screen.findByRole("alert")).toBeTruthy();
    const boton = screen.getByRole("button", { name: "Reintentar" });
    await waitFor(() => expect(document.activeElement).toBe(boton));
  });

  it("si entra, el foco va al encabezado de la pantalla", async () => {
    api.get.mockRejectedValueOnce(sinRed()).mockResolvedValueOnce({ data: { role: "OPERARIO" } });
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: "Reintentar" }));
    const titulo = await screen.findByRole("heading", { name: "Página del operario" });
    await waitFor(() => expect(document.activeElement).toBe(titulo));
  });

  it("si la pantalla aún no tiene encabezado, el foco va a su contenedor", async () => {
    window.history.pushState({}, "", "/");
    api.get.mockRejectedValueOnce(sinRed()).mockResolvedValueOnce({ data: { role: "ADMINISTRADOR" } });
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: "Reintentar" }));
    const pagina = await screen.findByText("Página del admin");
    await waitFor(() => expect(document.activeElement).toBe(pagina.parentElement));
  });

  it("si el rol lleva a la otra área, el foco va al encabezado de esa pantalla", async () => {
    window.history.pushState({}, "", "/");
    // Sin rol recordado sale «Reintentar»; luego entra como operario y lo lleva a /operario
    api.get.mockRejectedValueOnce(sinRed()).mockResolvedValueOnce({ data: { role: "OPERARIO" } });
    render(<App />);
    await userEvent.click(await screen.findByRole("button", { name: "Reintentar" }));
    const titulo = await screen.findByRole("heading", { name: "Página del operario" });
    expect(window.location.pathname).toBe("/operario");
    await waitFor(() => expect(document.activeElement).toBe(titulo));
  });

  it("una redirección por rol sin pulsar «Reintentar» no mueve el foco", async () => {
    window.history.pushState({}, "", "/");
    api.get.mockResolvedValue({ data: { role: "OPERARIO" } });
    // Salvaguarda: el arreglo del foco tras una redirección no debe enfocar sin pulsación
    const enfocar = vi.spyOn(HTMLElement.prototype, "focus");
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Página del operario" })).toBeTruthy();
    expect(window.location.pathname).toBe("/operario");
    expect(enfocar).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(document.body);
    enfocar.mockRestore();
  });

  it("en la primera carga no mueve el foco", async () => {
    api.get.mockRejectedValue(sinRed());
    render(<App />);
    expect(await screen.findByText(/No se pudo comprobar la sesión/)).toBeTruthy();
    expect(document.activeElement).toBe(document.body);
  });
});

// El panel va en un archivo aparte: el operario entra sin esperarlo
describe("carga del panel de administrador", () => {
  const conPanelLento = async () => {
    vi.resetModules();
    let entregar;
    const archivo = new Promise((resolver) => {
      entregar = () => resolver({ default: () => <h1>Panel</h1> });
    });
    const cargado = vi.fn();
    vi.doMock("../pages/admin", () => {
      cargado();
      return archivo;
    });
    const { default: apiNueva } = await import("../services/api");
    const { default: AppNueva } = await import("../App");
    return { AppNueva, apiNueva, cargado, entregar };
  };
  afterEach(() => {
    vi.doMock("../pages/admin", () => ({ default: () => <p>Página del admin</p> }));
    vi.resetModules();
  });

  it("empieza a cargarse a la vez que se valida la sesión, no después", async () => {
    window.history.pushState({}, "", "/");
    const { AppNueva, apiNueva, cargado } = await conPanelLento();
    apiNueva.get.mockReturnValue(new Promise(() => {}));
    render(<AppNueva />);
    await waitFor(() => expect(cargado).toHaveBeenCalled());
    expect(screen.getByRole("status").textContent).toContain("Validando sesión");
  });

  it("con el rol de operario recordado no lo pide, ni en la raíz", async () => {
    window.history.pushState({}, "", "/");
    sessionStorage.setItem("rol", "OPERARIO");
    const { AppNueva, apiNueva, cargado } = await conPanelLento();
    apiNueva.get.mockResolvedValue({ data: { role: "OPERARIO" } });
    render(<AppNueva />);
    expect(await screen.findByText("Página del operario")).toBeTruthy();
    expect(cargado).not.toHaveBeenCalled();
  });

  it("tras «Reintentar», el foco espera al panel y va a su encabezado", async () => {
    window.history.pushState({}, "", "/");
    const { AppNueva, apiNueva, entregar } = await conPanelLento();
    apiNueva.get.mockRejectedValueOnce(sinRed()).mockResolvedValueOnce({ data: { role: "ADMINISTRADOR" } });
    render(<AppNueva />);
    await userEvent.click(await screen.findByRole("button", { name: "Reintentar" }));
    await waitFor(() => expect(apiNueva.get).toHaveBeenCalledTimes(2));
    // La misma espera hasta el final: un segundo aviso distinto se anunciaría de más
    expect(screen.getByRole("status").textContent).toContain("Validando sesión");
    expect(document.activeElement).toBe(document.body);
    entregar();
    const titulo = await screen.findByRole("heading", { name: "Panel" });
    await waitFor(() => expect(document.activeElement).toBe(titulo));
  });
});

describe("si el archivo del panel no se descarga", () => {
  it("sale la pantalla de error, y su «Reintentar» recarga la página", async () => {
    vi.resetModules();
    window.history.pushState({}, "", "/");
    vi.doMock("../pages/admin", () => {
      throw new Error("sin red");
    });
    const recargar = vi.fn();
    vi.stubGlobal("location", { ...window.location, pathname: "/", reload: recargar });
    const { default: apiNueva } = await import("../services/api");
    const { default: AppNueva } = await import("../App");
    const { default: Limite } = await import("../components/LimiteDeErrores");
    apiNueva.get.mockResolvedValue({ data: { role: "ADMINISTRADOR" } });
    const consola = vi.spyOn(console, "error").mockImplementation(() => {});
    render(
      <Limite>
        <AppNueva />
      </Limite>,
    );
    expect(await screen.findByRole("heading", { name: "Algo ha fallado en esta pantalla" })).toBeTruthy();
    // El navegador no repite un import() fallido: volver a pintar daría el mismo error
    await userEvent.click(screen.getByRole("button", { name: "Reintentar" }));
    expect(recargar).toHaveBeenCalledOnce();
    vi.unstubAllGlobals();
    consola.mockRestore();
    vi.doMock("../pages/admin", () => ({ default: () => <p>Página del admin</p> }));
    vi.resetModules();
  });
});

describe("ruta desconocida", () => {
  it("muestra la página 404 sin cerrar la sesión ni llevar al login", async () => {
    window.history.pushState({}, "", "/no-existe");
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Esta página no existe" })).toBeTruthy();
    expect(screen.queryByText("Página de login")).toBeNull();
    expect(window.location.pathname).toBe("/no-existe");
    expect(sessionStorage.getItem("access_token")).toBe("a");
  });
});
