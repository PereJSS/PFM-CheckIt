// Claves centralizadas para evitar typos al leer/escribir tokens en storage.
const ACCESS_TOKEN_KEY = "access_token";
const REFRESH_TOKEN_KEY = "refresh_token";
// Rol del usuario de esta pestaña (#15): no es secreto ni da permisos (los decide el
// servidor en cada petición); solo deja abrir la app sin red sin cerrar la sesión.
const ROL_KEY = "rol";

// Lee el access token activo desde sessionStorage.
export const getAccessToken = () => sessionStorage.getItem(ACCESS_TOKEN_KEY);

// Lee el refresh token activo desde sessionStorage.
export const getRefreshToken = () => sessionStorage.getItem(REFRESH_TOKEN_KEY);

const ROLES = ["ADMINISTRADOR", "ADMIN", "OPERARIO"];

export const getRolGuardado = () => {
  const rol = sessionStorage.getItem(ROL_KEY);
  return ROLES.includes(rol) ? rol : null;
};

// Un rol desconocido o vacío borra el guardado: nunca queda el de otra sesión
export const guardarRol = (rol) => {
  if (ROLES.includes(rol)) sessionStorage.setItem(ROL_KEY, rol);
  else sessionStorage.removeItem(ROL_KEY);
};

// Id del usuario de esta pestaña (ADR-004, paso 3): marca de quién es cada elemento de
// la cola local, para no subir con una sesión lo que guardó otra. No es secreto.
const USUARIO_ID_KEY = "usuario_id";
const esIdValido = (id) => Number.isInteger(id) && id > 0;

const aId = (valor) => {
  if (typeof valor === "string") valor = valor.trim() === "" ? NaN : Number(valor);
  return esIdValido(valor) ? valor : null;
};

// user_id de la carga útil del access token (claim por defecto de SimpleJWT). No se
// comprueba la firma: solo dice de quién es la credencial con la que se va a subir.
const usuarioDelToken = () => {
  const token = getAccessToken();
  if (!token) return null;
  try {
    const carga = token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
    return aId(JSON.parse(atob(carga)).user_id);
  } catch {
    return null;
  }
};

// El del token manda (sirve sin red y en pestañas abiertas antes de guardar el id); el
// guardado queda para cuando no haya token (sesión de Django, ADR-004 paso 4)
export const getUsuarioIdGuardado = () =>
  usuarioDelToken() ?? aId(sessionStorage.getItem(USUARIO_ID_KEY));

// Un id no válido borra el guardado: nunca queda el de otra sesión
export const guardarUsuarioId = (id) => {
  const numero = aId(id);
  if (numero !== null) sessionStorage.setItem(USUARIO_ID_KEY, String(numero));
  else sessionStorage.removeItem(USUARIO_ID_KEY);
};

// Guarda ambos tokens cuando llegan en login o refresco inicial.
export const setAuthTokens = ({ accessToken, refreshToken }) => {
  if (accessToken) {
    sessionStorage.setItem(ACCESS_TOKEN_KEY, accessToken);
  }
  if (refreshToken) {
    sessionStorage.setItem(REFRESH_TOKEN_KEY, refreshToken);
  }
};

// Cierra sesión local eliminando tokens de almacenamiento de sesión y legado.
export const clearAuthTokens = () => {
  sessionStorage.removeItem(ACCESS_TOKEN_KEY);
  sessionStorage.removeItem(REFRESH_TOKEN_KEY);
  sessionStorage.removeItem(ROL_KEY);
  // La cola local no se toca: lo pendiente espera a que su usuario vuelva a entrar
  sessionStorage.removeItem(USUARIO_ID_KEY);
  // Limpieza de compatibilidad con sesiones antiguas compartidas por pestañas.
  localStorage.removeItem(ACCESS_TOKEN_KEY);
  localStorage.removeItem(REFRESH_TOKEN_KEY);
};
