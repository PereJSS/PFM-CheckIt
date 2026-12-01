// @vitest-environment jsdom
import { beforeEach, describe, expect, it } from "vitest";
import { clearAuthTokens, getUsuarioIdGuardado, guardarUsuarioId, setAuthTokens } from "../authStorage";

// JWT de pruebas: solo importa la carga útil (la firma la comprueba el servidor)
const b64url = (obj) =>
  btoa(JSON.stringify(obj)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const jwt = (carga) => `${b64url({ alg: "HS256" })}.${b64url(carga)}.firma`;

// ADR-004, paso 3: el id del usuario de la pestaña marca de quién es cada elemento de la cola
beforeEach(() => sessionStorage.clear());

describe("id del usuario recordado en la pestaña", () => {
  it("guarda y devuelve el id como número", () => {
    guardarUsuarioId(42);
    expect(getUsuarioIdGuardado()).toBe(42);
  });

  it("sin guardar devuelve null", () => {
    expect(getUsuarioIdGuardado()).toBeNull();
  });

  it("un id no válido borra el anterior: nunca queda el de otra sesión", () => {
    for (const raro of [0, -1, 1.5, "abc", "", null, undefined]) {
      guardarUsuarioId(42);
      guardarUsuarioId(raro);
      expect(getUsuarioIdGuardado()).toBeNull();
    }
  });

  it("ignora al leer un valor no válido escrito a mano", () => {
    sessionStorage.setItem("usuario_id", "<script>");
    expect(getUsuarioIdGuardado()).toBeNull();
  });

  it("cerrar sesión lo borra", () => {
    guardarUsuarioId(42);
    clearAuthTokens();
    expect(getUsuarioIdGuardado()).toBeNull();
  });
});

describe("id del usuario sacado del access token", () => {
  it("sin id guardado lo lee del token: también sin red, en pestañas de antes del cambio", () => {
    setAuthTokens({ accessToken: jwt({ user_id: 7 }) });
    expect(getUsuarioIdGuardado()).toBe(7);
  });

  it("acepta el user_id como texto", () => {
    setAuthTokens({ accessToken: jwt({ user_id: "7" }) });
    expect(getUsuarioIdGuardado()).toBe(7);
  });

  it("el del token manda sobre el guardado: es la credencial con la que se sube", () => {
    guardarUsuarioId(42);
    setAuthTokens({ accessToken: jwt({ user_id: 7 }) });
    expect(getUsuarioIdGuardado()).toBe(7);
  });

  it("un token ilegible o sin user_id válido recurre al guardado", () => {
    guardarUsuarioId(42);
    for (const malo of ["basura", "a.b.c", jwt({}), jwt({ user_id: "x" }), jwt({ user_id: 0 })]) {
      setAuthTokens({ accessToken: malo });
      expect(getUsuarioIdGuardado()).toBe(42);
    }
  });
});
