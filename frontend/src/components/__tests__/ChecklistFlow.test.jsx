// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import ChecklistFlow from "../ChecklistFlow";

const checklist = {
  tiene_checklist: true,
  plantilla_nombre: "Vivienda",
  estancias: [
    {
      id: 1,
      nombre: "Cocina",
      puntos: [
        { id: 10, texto: "Encimera", requiere_foto: false, resultado: "DANO", nota: "", evidencias: [] },
        { id: 11, texto: "Vista general", requiere_foto: true, resultado: null, nota: "", evidencias: [] },
      ],
    },
    { id: 2, nombre: "Baño", puntos: [{ id: 20, texto: "Grifo", requiere_foto: false, resultado: "OK", nota: "", evidencias: [] }] },
  ],
};

// La estancia abierta la lleva el formulario, que pone el botón de volver en su barra
function Harness(props) {
  const [roomId, setRoomId] = useState(null);
  return (
    <>
      <ChecklistFlow roomId={roomId} onRoomChange={setRoomId} {...props} />
      {roomId !== null && <button onClick={() => setRoomId(null)}>Estancias</button>}
    </>
  );
}

const pintar = (props = {}) => {
  const onMarcar = vi.fn();
  const onFoto = vi.fn();
  render(<Harness checklist={checklist} fotosPendientes={{}} onMarcar={onMarcar} onFoto={onFoto} {...props} />);
  return { onMarcar, onFoto };
};

afterEach(cleanup);

describe("ChecklistFlow", () => {
  it("lista las estancias con su progreso", () => {
    pintar();
    expect(screen.getByRole("button", { name: /Cocina, 1 de 2/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /Baño, 1 de 1/ })).toBeTruthy();
  });

  it("los encabezados van detrás del h1 de la página, sin saltar de nivel", async () => {
    pintar();
    expect(screen.getByRole("heading", { level: 2, name: /Checklist · Vivienda/ })).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: /Cocina/ }));
    expect(screen.getByRole("heading", { level: 2, name: "Cocina" })).toBeTruthy();
  });

  it("dentro de una estancia marca puntos con botones que dicen su estado", async () => {
    const { onMarcar } = pintar();
    await userEvent.click(screen.getByRole("button", { name: /Cocina/ }));
    const encimera = screen.getByRole("group", { name: "Encimera" });
    expect(within(encimera).getByRole("button", { name: /^Daño —/ }).getAttribute("aria-pressed")).toBe("true");
    expect(within(encimera).getByRole("button", { name: /^OK —/ }).getAttribute("aria-pressed")).toBe("false");

    const vista = screen.getByRole("group", { name: "Vista general" });
    await userEvent.click(within(vista).getByRole("button", { name: /^OK —/ }));
    expect(onMarcar).toHaveBeenCalledWith(checklist.estancias[0].puntos[1], { resultado: "OK" });
  });

  it("avisa de la foto que falta y de la obligatoria", async () => {
    pintar();
    await userEvent.click(screen.getByRole("button", { name: /Cocina/ }));
    expect(within(screen.getByRole("group", { name: "Encimera" })).getByText(/Falta una foto del daño/)).toBeTruthy();
    expect(within(screen.getByRole("group", { name: "Vista general" })).getByText(/Foto obligatoria/)).toBeTruthy();
  });

  it("una foto guardada en el móvil cuenta", async () => {
    pintar({ fotosPendientes: { 10: 1 } });
    await userEvent.click(screen.getByRole("button", { name: /Cocina/ }));
    const encimera = screen.getByRole("group", { name: "Encimera" });
    expect(within(encimera).queryByText(/Falta una foto/)).toBeNull();
    expect(within(encimera).getByText(/1 foto/)).toBeTruthy();
  });

  it("la nota se guarda al salir del campo, solo si cambió", async () => {
    const { onMarcar } = pintar();
    await userEvent.click(screen.getByRole("button", { name: /Cocina/ }));
    const nota = within(screen.getByRole("group", { name: "Encimera" })).getByLabelText(/Nota/);
    expect(nota.hasAttribute("maxlength")).toBe(false);
    fireEvent.blur(nota);
    expect(onMarcar).not.toHaveBeenCalled();
    await userEvent.type(nota, "Quemadura");
    fireEvent.blur(nota);
    expect(onMarcar).toHaveBeenCalledWith(checklist.estancias[0].puntos[0], { nota: "Quemadura" });
  });

  it("una nota de más de 1000 caracteres no se guarda y dice por qué; corregida, sí", async () => {
    const { onMarcar } = pintar();
    await userEvent.click(screen.getByRole("button", { name: /Cocina/ }));
    const encimera = within(screen.getByRole("group", { name: "Encimera" }));
    const nota = encimera.getByLabelText(/Nota/);
    fireEvent.change(nota, { target: { value: "a".repeat(1001) } });
    fireEvent.blur(nota);
    expect(onMarcar).not.toHaveBeenCalled();
    // Aviso cortés (role=status): al tabular no corta el anuncio del siguiente control
    const alerta = encimera.getByText(/La nota no se ha guardado: .*más de 1000 caracteres/);
    expect(alerta.closest('[role="status"]')).toBeTruthy();
    expect(nota.getAttribute("aria-invalid")).toBe("true");
    expect(nota.getAttribute("aria-describedby")).toContain(alerta.id);
    // Al escribir algo válido, el error se va sin esperar a salir del campo
    fireEvent.change(nota, { target: { value: "a".repeat(999) } });
    expect(encimera.queryByText(/La nota no se ha guardado/)).toBeNull();
    expect(nota.getAttribute("aria-invalid")).toBeNull();
    fireEvent.change(nota, { target: { value: "a".repeat(1000) } });
    fireEvent.blur(nota);
    expect(onMarcar).toHaveBeenCalledWith(checklist.estancias[0].puntos[0], { nota: "a".repeat(1000) });
    expect(nota.getAttribute("aria-invalid")).not.toBe("true");
  });

  it("el error de la nota se va al deshacerla hasta lo guardado, sin guardar nada", async () => {
    const { onMarcar } = pintar();
    await userEvent.click(screen.getByRole("button", { name: /Cocina/ }));
    const encimera = within(screen.getByRole("group", { name: "Encimera" }));
    const nota = encimera.getByLabelText(/Nota/);
    fireEvent.change(nota, { target: { value: "a".repeat(1001) } });
    fireEvent.blur(nota);
    expect(encimera.getByText(/La nota no se ha guardado/)).toBeTruthy();
    fireEvent.change(nota, { target: { value: "a".repeat(1002) } });
    fireEvent.change(nota, { target: { value: "" } });
    fireEvent.blur(nota);
    expect(encimera.queryByText(/La nota no se ha guardado/)).toBeNull();
    expect(nota.getAttribute("aria-invalid")).not.toBe("true");
    expect(onMarcar).not.toHaveBeenCalled();
  });

  it("la nota se guarda sin caracteres invisibles", async () => {
    const { onMarcar } = pintar();
    await userEvent.click(screen.getByRole("button", { name: /Cocina/ }));
    const nota = within(screen.getByRole("group", { name: "Encimera" })).getByLabelText(/Nota/);
    fireEvent.change(nota, { target: { value: "Quema\u200bdura\u202e" } });
    expect(nota.value).toBe("Quemadura");
    expect(screen.getByText(/Se han quitado caracteres invisibles/).closest('[role="status"]')).toBeTruthy();
    fireEvent.blur(nota);
    expect(onMarcar).toHaveBeenCalledWith(checklist.estancias[0].puntos[0], { nota: "Quemadura" });
  });

  it("añadir foto avisa con el punto y se puede volver a las estancias", async () => {
    const { onFoto } = pintar();
    await userEvent.click(screen.getByRole("button", { name: /Baño/ }));
    await userEvent.click(within(screen.getByRole("group", { name: "Grifo" })).getByRole("button", { name: /Añadir foto/ }));
    expect(onFoto).toHaveBeenCalledWith(checklist.estancias[1].puntos[0], "Baño");
    await userEvent.click(screen.getByRole("button", { name: /Estancias/ }));
    expect(screen.getByRole("button", { name: /Cocina/ })).toBeTruthy();
    // El foco vuelve a la estancia que se dejó
    expect(document.activeElement).toBe(screen.getByRole("button", { name: /Baño/ }));
  });

  it("deshabilitado no deja marcar", async () => {
    const { onMarcar } = pintar({ deshabilitado: true });
    await userEvent.click(screen.getByRole("button", { name: /Baño/ }));
    const ok = within(screen.getByRole("group", { name: "Grifo" })).getByRole("button", { name: /^No aplica —/ });
    expect(ok.disabled).toBe(true);
    await userEvent.click(ok);
    expect(onMarcar).not.toHaveBeenCalled();
  });
});
