import { describe, expect, it } from "vitest";
import {
  erroresDelServidor,
  validarApiKey,
  validarDestino,
  validarLogin,
  validarOperario,
  validarPropiedad,
} from "../validacionFormularios";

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

describe("validarApiKey", () => {
  it("pide un nombre de hasta 100 caracteres, como el servidor", () => {
    expect(validarApiKey({ nombre: "  " }).nombre).toMatch(/nombre/);
    expect(validarApiKey({ nombre: "n".repeat(101) }).nombre).toMatch(/100 caracteres/);
    expect(validarApiKey({ nombre: ` ${"🔑".repeat(100)} ` })).toEqual({});
  });
});

describe("validarDestino", () => {
  const DESTINO = { nombre: "", url: "https://erp.ejemplo.com/hooks", eventos: ["pdf.listo"] };

  it("el nombre es opcional, con el tope del servidor", () => {
    expect(validarDestino(DESTINO)).toEqual({});
    expect(validarDestino({ ...DESTINO, nombre: "n".repeat(101) }).nombre).toMatch(/100 caracteres/);
  });

  it("pide la URL completa y con http o https", () => {
    expect(validarDestino({ ...DESTINO, url: " " }).url).toMatch(/Escribe la URL/);
    for (const url of ["erp.ejemplo.com", "ftp://erp.ejemplo.com", "https://", "https://a b.com"]) {
      expect(validarDestino({ ...DESTINO, url }).url, url).toMatch(/https:\/\//);
    }
    expect(validarDestino({ ...DESTINO, url: `https://e.com/${"a".repeat(487)}` }).url).toMatch(/500 caracteres/);
    expect(validarDestino({ ...DESTINO, url: `https://e.com/${"a".repeat(486)}` })).toEqual({});
  });

  it.each(["//erp.com", "javascript:alert(1)", "mailto:a@b.c"])("rechaza «%s»", (url) => {
    expect(validarDestino({ ...DESTINO, url }).url).toMatch(/https:\/\//);
  });

  it("el protocolo en mayúsculas vale, como en el servidor", () => {
    expect(validarDestino({ ...DESTINO, url: "HTTPS://ERP.com/hooks" })).toEqual({});
  });

  // https obligatorio, credenciales e IPs privadas: lo decide el servidor (en local admite http)
  it.each(["http://localhost:8000/hooks", "https://10.0.0.1/x", "https://usuario:clave@erp.com"])(
    "deja la URL «%s» al servidor",
    (url) => expect(validarDestino({ ...DESTINO, url })).toEqual({}),
  );

  it("pide al menos un evento", () => {
    expect(validarDestino({ ...DESTINO, eventos: [] }).eventos).toBe("Selecciona al menos un evento.");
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

  // Los errores de los elementos de una lista llegan como objeto: {"eventos": {"0": ["…"]}}
  it("no pierde los motivos anidados de una lista", () => {
    expect(erroresDelServidor(con(400, { eventos: { 0: ["«x» no es una opción válida."] } }), ["eventos"])).toEqual({
      eventos: "«x» no es una opción válida.",
    });
    expect(erroresDelServidor(con(400, { otro: { campo: ["Raro."] } }), campos)).toEqual({ general: "Raro." });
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
