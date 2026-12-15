// @vitest-environment jsdom
// Título de la pestaña por pantalla: lo que oye primero un lector de pantalla y lo que se ve en el historial
import { cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { useTituloPagina } from "../useTituloPagina";

function Pantalla({ titulo }) {
  useTituloPagina(titulo);
  return null;
}

beforeEach(() => {
  document.title = "CheckIt";
});
afterEach(cleanup);

describe("useTituloPagina", () => {
  it("pone el título de la pantalla con el nombre de la app", () => {
    render(<Pantalla titulo="Iniciar sesión" />);
    expect(document.title).toBe("Iniciar sesión · CheckIt");
  });

  it("lo cambia si cambia la pantalla dentro de la misma página", () => {
    const { rerender } = render(<Pantalla titulo="Inspecciones" />);
    rerender(<Pantalla titulo="Propiedades" />);
    expect(document.title).toBe("Propiedades · CheckIt");
  });

  it("al salir deja el título que había", () => {
    const { unmount } = render(<Pantalla titulo="Iniciar sesión" />);
    unmount();
    expect(document.title).toBe("CheckIt");
  });
});
