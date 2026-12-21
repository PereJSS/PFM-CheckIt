import { describe, expect, it } from "vitest";
import { erroresDelServidor, validarLogin, validarOperario, validarPropiedad } from "../validacionFormularios";

const OPERARIO = { username: "juan_perez", email: "", first_name: "", last_name: "", password: "clave-larga-9" };
const PROPIEDAD = { nombre: "Piso", direccion: "Calle 1", descripcion: "", external_id: "", plantilla_checklist: "" };

describe("validarLogin", () => {
  it("pide los dos campos", () => {
    expect(validarLogin({ username: "  ", password: "" })).toEqual({
      username: "Escribe tu usuario.",
      password: "Escribe tu contraseña.",
    });
    expect(validarLogin({ username: "ana", password: "x" })).toEqual({});
  });
});

describe("validarPropiedad", () => {
  it("nombre y dirección no pueden ir vacíos ni solo con espacios", () => {
    expect(Object.keys(validarPropiedad({ ...PROPIEDAD, nombre: " ", direccion: "\n" }))).toEqual(["nombre", "direccion"]);
    expect(validarPropiedad(PROPIEDAD)).toEqual({});
  });

  it("cuenta como el servidor: sin espacios en los extremos y un emoji como uno", () => {
    expect(validarPropiedad({ ...PROPIEDAD, nombre: `  ${"🏠".repeat(200)}  ` })).toEqual({});
    expect(validarPropiedad({ ...PROPIEDAD, nombre: "n".repeat(201) }).nombre).toMatch(/200 caracteres/);
    expect(validarPropiedad({ ...PROPIEDAD, external_id: "e".repeat(101) }).external_id).toMatch(/100 caracteres/);
  });
});

describe("validarOperario", () => {
  it("solo exige usuario y contraseña", () => {
    expect(validarOperario(OPERARIO)).toEqual({});
    expect(Object.keys(validarOperario({ ...OPERARIO, username: "", password: "" }))).toEqual(["username", "password"]);
  });

  it.each(["josé.núñez", "ana+1@casa", "a_b-c", "  ana  "])("acepta el usuario «%s», como Django", (username) => {
    expect(validarOperario({ ...OPERARIO, username })).toEqual({});
  });

  it.each(["juan pérez", "ana/2", "ana#"])("rechaza el usuario «%s»", (username) => {
    expect(validarOperario({ ...OPERARIO, username }).username).toMatch(/letras, números/);
  });

  it("contraseña: 8 caracteres y no solo números", () => {
    expect(validarOperario({ ...OPERARIO, password: "corta" }).password).toMatch(/8 caracteres/);
    expect(validarOperario({ ...OPERARIO, password: "1234567890" }).password).toMatch(/solo números/);
  });

  it("el correo es opcional, pero con forma de correo", () => {
    expect(validarOperario({ ...OPERARIO, email: "ana" }).email).toBeTruthy();
    expect(validarOperario({ ...OPERARIO, email: "ana@empresa.com" })).toEqual({});
  });

  it("nombre y apellidos tienen el tope del servidor", () => {
    const errores = validarOperario({ ...OPERARIO, first_name: "a".repeat(151), last_name: "b".repeat(151) });
    expect(Object.keys(errores)).toEqual(["first_name", "last_name"]);
  });
});

describe("erroresDelServidor", () => {
  const campos = ["nombre", "direccion"];
  const con = (status, data) => ({ response: { status, data }, message: "mensaje del interceptor" });

  it("pone cada mensaje en su campo", () => {
    expect(erroresDelServidor(con(400, { nombre: ["Uno.", "Dos."] }), campos)).toEqual({ nombre: "Uno. Dos." });
  });

  it("lo que no es de un campo visible va al aviso general, sin perderse", () => {
    expect(erroresDelServidor(con(400, { nombre: ["Uno."], otro: ["Raro."] }), campos)).toEqual({
      nombre: "Uno.",
      general: "Raro.",
    });
    expect(erroresDelServidor(con(403, { detail: "Sin permiso." }), campos)).toEqual({ general: "Sin permiso." });
  });

  it("distingue sin conexión, demasiados intentos y fallo del servidor", () => {
    expect(erroresDelServidor(new Error("Network Error"), campos).general).toMatch(/conexión/);
    expect(erroresDelServidor(con(429, { detail: "x" }), campos).general).toBe("mensaje del interceptor");
    // Un 500 puede traer HTML o detalles internos: no se enseñan
    expect(erroresDelServidor(con(500, "<h1>Error</h1>"), campos).general).toMatch(/servidor/);
    expect(erroresDelServidor(con(502, { nombre: ["x"] }), campos)).toEqual({ general: expect.stringMatching(/servidor/) });
    expect(erroresDelServidor(con(400, {}), campos).general).toMatch(/servidor/);
  });
});
