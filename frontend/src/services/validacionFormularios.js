// Validación de login, propiedades, operarios e integraciones antes de enviar, y reparto de los errores del
// servidor por campo. Las reglas copian las del backend (users/, propiedades/ e integraciones/) y nunca son más
// estrictas: lo que aquí pase dudoso lo decide él.

// Como el servidor: sin espacios en los extremos y un emoji como un carácter
const longitud = (texto) => [...texto.trim()].length;
const vacio = (texto) => !texto.trim();
const largo = (texto, maximo) => (longitud(texto) > maximo ? `No puede tener más de ${maximo} caracteres.` : null);

// Solo los campos con error, en el orden del formulario
const conError = (motivos) => Object.fromEntries(Object.entries(motivos).filter(([, motivo]) => motivo));

export const validarLogin = ({ username, password }) =>
  conError({
    username: vacio(username) && "Escribe tu usuario.",
    password: !password && "Escribe tu contraseña.",
  });

export const validarPropiedad = ({ nombre, direccion, external_id }) =>
  conError({
    nombre: vacio(nombre) ? "Escribe el nombre de la propiedad." : largo(nombre, 200),
    direccion: vacio(direccion) && "Escribe la dirección de la propiedad.",
    external_id: largo(external_id, 100),
  });

// UnicodeUsernameValidator de Django: letras de cualquier idioma, números y @ . + - _
const USUARIO = /^[\p{L}\p{N}_.@+-]+$/u;

const motivoUsuario = (username) => {
  if (vacio(username)) return "Escribe un nombre de usuario.";
  if (!USUARIO.test(username.trim())) return "Usa solo letras, números y los signos @ . + - _, sin espacios.";
  return largo(username, 150);
};

// Las demás reglas (contraseña habitual o parecida al usuario) solo las sabe el servidor
const motivoClave = (password) => {
  if (vacio(password)) return "Escribe una contraseña.";
  if (longitud(password) < 8) return "Debe tener al menos 8 caracteres.";
  return /^\d+$/.test(password.trim()) ? "No puede tener solo números." : null;
};

export const validarOperario = ({ first_name, last_name, username, email, password }) =>
  conError({
    first_name: largo(first_name, 150),
    last_name: largo(last_name, 150),
    username: motivoUsuario(username),
    email: vacio(email)
      ? null
      : /^\S+@[^\s@]+$/.test(email.trim())
        ? largo(email, 254)
        : "Escribe un correo válido, como juan@empresa.com.",
    password: motivoClave(password),
  });

// Integraciones (integraciones/serializers.py)
export const validarApiKey = ({ nombre }) =>
  conError({ nombre: vacio(nombre) ? "Escribe un nombre para la API key." : largo(nombre, 100) });

// Solo la forma de la URL. https obligatorio, credenciales e IPs privadas los decide el
// servidor: en local admite http y es quien sabe qué destinos se permiten
const motivoUrl = (url) => {
  if (vacio(url)) return "Escribe la URL del destino.";
  let protocolo;
  try {
    protocolo = new URL(url.trim()).protocol;
  } catch {
    protocolo = null;
  }
  if (protocolo !== "https:" && protocolo !== "http:") {
    return "Escribe la URL completa, como https://erp.ejemplo.com/webhooks.";
  }
  return largo(url, 500);
};

export const validarDestino = ({ nombre, url, eventos }) =>
  conError({
    nombre: largo(nombre, 100),
    url: motivoUrl(url),
    eventos: eventos.length === 0 && "Selecciona al menos un evento.",
  });

const SIN_CONEXION = "No hay conexión con el servidor. Revisa tu red e inténtalo de nuevo.";
const FALLO_SERVIDOR = "El servidor no ha podido completar la petición. Inténtalo de nuevo.";

// Un fallo que no depende de lo escrito: mensaje general, o null si el servidor lo rechazó (4xx)
export const falloGeneral = (err) => {
  const status = err?.response?.status;
  if (!status) return SIN_CONEXION;
  if (status === 429) return err.message; // el interceptor de api.js ya lo redacta
  return status >= 500 ? FALLO_SERVIDOR : null;
};

// Los textos de un error de DRF: una lista, o un objeto por posición si es de un elemento de una
// lista ({"0": ["…"]})
const textosDe = (valor) =>
  typeof valor === "string"
    ? [valor]
    : valor && typeof valor === "object"
      ? Object.values(valor).flatMap(textosDe)
      : [];

// DRF manda una lista de mensajes por campo. Lo que no sea de un campo del formulario va a
// `general`: que ningún motivo se quede sin enseñar
export const erroresDelServidor = (err, campos) => {
  const fallo = falloGeneral(err);
  if (fallo) return { general: fallo };
  const data = err.response.data;
  const errores = {};
  const sueltos = [];
  if (data && typeof data === "object") {
    for (const [clave, valor] of Object.entries(data)) {
      const texto = textosDe(valor).join(" ");
      if (!texto) continue;
      if (campos.includes(clave)) errores[clave] = texto;
      else sueltos.push(texto);
    }
  }
  if (sueltos.length) errores.general = sueltos.join(" ");
  return Object.keys(errores).length ? errores : { general: FALLO_SERVIDOR };
};
