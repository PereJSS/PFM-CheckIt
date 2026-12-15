// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import {
  DESCRIPCION_MAX,
  formularioEvidencia,
  limpiarDescripcion,
  motivoDescripcionNoValida,
} from "../formularioEvidencia";

const foto = new File(["x"], "foto.jpg", { type: "image/jpeg" });

const campos = (fd) =>
  Object.fromEntries([...fd.entries()].filter(([k]) => k !== "foto"));

describe("formularioEvidencia", () => {
  it("manda estancia y descripción por separado", () => {
    const fd = formularioEvidencia({
      file: foto,
      room: "Cocina",
      description: "Grieta junto al fregadero",
      hash: "a".repeat(64),
      capturedAt: "2026-11-17T10:00:00.000Z",
    });
    expect(campos(fd)).toEqual({
      estancia: "Cocina",
      descripcion: "Grieta junto al fregadero",
      hash_sha256: "a".repeat(64),
      capturada_en: "2026-11-17T10:00:00.000Z",
    });
    expect(fd.get("foto").name).toBe("foto.jpg");
  });

  it("sin descripción no la rellena con la estancia", () => {
    const fd = formularioEvidencia({ file: foto, room: "Baño Principal" });
    expect(fd.get("estancia")).toBe("Baño Principal");
    expect(fd.has("descripcion")).toBe(false);
  });

  it("omite lo que no hay: sin estancia, hash ni hora", () => {
    const fd = formularioEvidencia({ file: foto, description: "Algo" });
    expect(campos(fd)).toEqual({ descripcion: "Algo" });
  });

  it("da nombre a un archivo sin nombre (registros antiguos de la cola)", () => {
    const blob = new Blob(["x"], { type: "image/jpeg" });
    const fd = formularioEvidencia({ file: blob, room: "Salón" });
    expect(fd.get("foto").name).toMatch(/^evidencia_\d+\.jpg$/);
  });

  it("hash y hora nulos no se mandan", () => {
    const fd = formularioEvidencia({
      file: foto,
      room: "Cocina",
      hash: null,
      capturedAt: null,
    });
    expect(campos(fd)).toEqual({ estancia: "Cocina" });
  });

  it("un archivo con nombre vacío recibe uno de respaldo", () => {
    const sinNombre = new File(["x"], "", { type: "image/jpeg" });
    const fd = formularioEvidencia({ file: sinNombre, room: "Salón" });
    expect(fd.get("foto").name).toMatch(/^evidencia_\d+\.jpg$/);
  });
});

describe("formularioEvidencia con punto del checklist", () => {
  it("manda el punto si lo hay", () => {
    const fd = formularioEvidencia({ file: foto, room: "Cocina", punto: 10 });
    expect(fd.get("punto")).toBe("10");
    expect(formularioEvidencia({ file: foto }).has("punto")).toBe(false);
  });
});


// Misma regla que motivo_descripcion_no_valida (inspecciones/models.py): sirve para
// corregir en el móvil una foto rechazada antes de reenviarla
describe("motivoDescripcionNoValida", () => {
  it("acepta texto normal, vacío, saltos de línea, tabuladores y emojis compuestos", () => {
    for (const ok of [
      "",
      "Grieta junto al fregadero",
      "Línea 1\nLínea 2\r\nLínea 3\tfin",
      "Familia 👨\u200d👩\u200d👧 y ZWNJ \u200c",
      "x".repeat(DESCRIPCION_MAX),
    ]) {
      expect(motivoDescripcionNoValida(ok)).toBeNull();
    }
  });

  it("rechaza control, formato invisible, dirección del texto, separadores y sustitutos sueltos", () => {
    for (const trampa of [
      "Grieta\u0000",
      "a\u200bb",
      "a\u202eb",
      "a\u2066b",
      "a\u2028b",
      "a\u2029b",
      "a\ufeffb",
      "a\ud800b",
    ]) {
      expect(motivoDescripcionNoValida(trampa)).toMatch(/invisibles|control/);
    }
  });

  it("rechaza más de 1000 caracteres, contados como el servidor (NFC, sin espacios en los extremos)", () => {
    expect(motivoDescripcionNoValida("x".repeat(DESCRIPCION_MAX + 1))).toMatch(/1000/);
    expect(motivoDescripcionNoValida(`  ${"x".repeat(DESCRIPCION_MAX)}  `)).toBeNull();
    // «ñ» descompuesta (n + tilde combinable) cuenta como un carácter
    expect(motivoDescripcionNoValida("n\u0303".repeat(DESCRIPCION_MAX))).toBeNull();
  });
});

describe("limpiarDescripcion", () => {
  it("quita lo que el servidor rechaza y deja lo permitido", () => {
    expect(limpiarDescripcion("Gri\u200beta\u0000 \u202een\nla\tpared 👨\u200d👩")).toBe(
      "Grieta en\nla\tpared 👨\u200d👩",
    );
  });

  it("lo que deja siempre es válido en cuanto a caracteres", () => {
    expect(motivoDescripcionNoValida(limpiarDescripcion("a\u2028\u2029\ufeff\ud800b"))).toBeNull();
  });

  it("sin descripción devuelve una cadena vacía", () => {
    expect(limpiarDescripcion(undefined)).toBe("");
    expect(limpiarDescripcion(null)).toBe("");
  });
});
