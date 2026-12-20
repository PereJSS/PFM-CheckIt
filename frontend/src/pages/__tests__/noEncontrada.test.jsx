// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import NoEncontrada from "../noEncontrada";

const pintar = () => render(<MemoryRouter><NoEncontrada /></MemoryRouter>);

beforeEach(() => sessionStorage.clear());
afterEach(cleanup);

describe("página no encontrada", () => {
  it("dice qué pasa, en el encabezado y en el título de la pestaña", () => {
    pintar();
    expect(screen.getByRole("heading", { level: 1, name: "Esta página no existe" })).toBeTruthy();
    expect(document.title).toBe("Página no encontrada · CheckIt");
  });

  it("sin sesión ofrece iniciar sesión", () => {
    pintar();
    expect(screen.getByRole("link", { name: "Iniciar sesión" }).getAttribute("href")).toBe("/login");
  });

  it("con sesión lleva a la pantalla de su rol y no pide entrar otra vez", () => {
    sessionStorage.setItem("access_token", "a");
    pintar();
    expect(screen.getByRole("link", { name: "Volver a CheckIt" }).getAttribute("href")).toBe("/");
    expect(screen.queryByRole("link", { name: "Iniciar sesión" })).toBeNull();
  });

  it("ofrece verificar una foto a quien llega de fuera", () => {
    pintar();
    expect(screen.getByRole("link", { name: "Verificar una foto" }).getAttribute("href")).toBe("/verificar");
  });
});
