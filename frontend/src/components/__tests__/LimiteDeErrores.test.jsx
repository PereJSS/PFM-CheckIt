// @vitest-environment jsdom
import { act, cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import LimiteDeErrores from "../LimiteDeErrores";

// Falla mientras `estado.falla` sea true: así se prueba el reintento
const estado = { falla: true };
function Pantalla() {
  if (estado.falla) throw new Error("fallo al pintar");
  return <p>Contenido de la pantalla</p>;
}

describe("LimiteDeErrores", () => {
  let consola;
  beforeEach(() => {
    estado.falla = true;
    // React avisa en la consola del error atrapado: aquí solo ensucia la salida
    consola = vi.spyOn(console, "error").mockImplementation(() => {});
  });
  afterEach(() => {
    cleanup();
    consola.mockRestore();
    vi.unstubAllGlobals();
  });

  it("sin errores muestra la pantalla tal cual", () => {
    estado.falla = false;
    render(
      <LimiteDeErrores>
        <Pantalla />
      </LimiteDeErrores>,
    );
    expect(screen.getByText("Contenido de la pantalla")).toBeTruthy();
  });

  it("si la pantalla falla, en vez de dejarla en blanco avisa y lleva el foco al aviso", () => {
    render(
      <LimiteDeErrores>
        <Pantalla />
      </LimiteDeErrores>,
    );
    const titulo = screen.getByRole("heading", { name: /algo ha fallado/i });
    expect(document.activeElement).toBe(titulo);
    // Se anuncia entero, no solo el título enfocado
    expect(screen.getByRole("alert").textContent).toMatch(/algo ha fallado.*fotos pendientes de subir se conservan/i);
    expect(screen.getByRole("button", { name: "Reintentar" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Recargar la página" })).toBeTruthy();
    // No enseña el error al operario
    expect(document.body.textContent).not.toContain("fallo al pintar");
  });

  it("Reintentar vuelve a pintar la pantalla", async () => {
    render(
      <LimiteDeErrores>
        <Pantalla />
      </LimiteDeErrores>,
    );
    estado.falla = false;
    await userEvent.click(screen.getByRole("button", { name: "Reintentar" }));
    expect(screen.getByText("Contenido de la pantalla")).toBeTruthy();
  });

  it("volver atrás con el navegador quita el aviso", () => {
    render(
      <LimiteDeErrores>
        <Pantalla />
      </LimiteDeErrores>,
    );
    estado.falla = false;
    act(() => window.dispatchEvent(new PopStateEvent("popstate")));
    expect(screen.getByText("Contenido de la pantalla")).toBeTruthy();
  });

  it("Recargar la página recarga la app (p. ej., tras una versión nueva)", async () => {
    const reload = vi.fn();
    vi.stubGlobal("location", { ...window.location, reload });
    render(
      <LimiteDeErrores>
        <Pantalla />
      </LimiteDeErrores>,
    );
    await userEvent.click(screen.getByRole("button", { name: "Recargar la página" }));
    expect(reload).toHaveBeenCalledOnce();
  });

  it("el error sigue llegando al manejador de React (el que lo envía a Sentry)", () => {
    const onCaughtError = vi.fn();
    render(
      <LimiteDeErrores>
        <Pantalla />
      </LimiteDeErrores>,
      { onCaughtError },
    );
    expect(onCaughtError).toHaveBeenCalledOnce();
    expect(onCaughtError.mock.calls[0][0].message).toBe("fallo al pintar");
  });
});
