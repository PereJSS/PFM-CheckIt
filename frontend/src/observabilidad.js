// Sentry (región UE): errores y una muestra de trazas del navegador, sin datos personales.
// Solo se activa si el build tiene VITE_SENTRY_DSN (Vercel). Sin Session Replay: grabaría las
// fotos de las inspecciones. Sin cabeceras de traza hacia la API: no cambia el CORS del backend.
import * as Sentry from "@sentry/react";

const sinParametros = (url) => (typeof url === "string" ? url.split(/[?#]/)[0] : url);

// Del evento solo queda la URL de la página, sin parámetros. ip_address null: el SDK no deduce la
// IP. La ciudad que Sentry saca de la conexión la quita la regla de limpieza de cada proyecto
export function sinDatosPrivados(evento) {
  evento.user = { ip_address: null };
  if (evento.request) evento.request = { url: sinParametros(evento.request.url) };
  return evento;
}

// Las trazas van como spans sueltos (v11): sin parámetros en las URL ni datos del usuario.
// Un atributo puede venir como valor suelto o como { value, unit }
export function spanSinDatos(span) {
  span.name = sinParametros(span.name);
  const atributos = span.attributes ?? {};
  for (const [clave, valor] of Object.entries(atributos)) {
    if (/query/i.test(clave) || /^(user|client)\./.test(clave)) delete atributos[clave];
    else if (/url|href|referrer/i.test(clave)) {
      if (valor && typeof valor === "object") valor.value = sinParametros(valor.value);
      else atributos[clave] = sinParametros(valor);
    }
  }
  return span;
}

function migaSinDatos(miga) {
  // Los console.* pueden llevar cualquier cosa
  if (miga.category === "console") return null;
  if (miga.data) {
    for (const campo of ["url", "from", "to"]) {
      if (campo in miga.data) miga.data[campo] = sinParametros(miga.data[campo]);
    }
  }
  return miga;
}

// Fallos que la app sortea sin que el usuario lo note (p. ej. el worker de las fotos): un aviso
// con un mensaje fijo, sin el error original, que puede llevar cualquier dato. Sin Sentry
// iniciado, captureMessage no hace nada
export function avisarFallo(mensaje, etiquetas = {}) {
  try {
    Sentry.captureMessage(mensaje, { level: "warning", tags: etiquetas });
  } catch (error) {
    // Avisar es secundario: quien llama (p. ej. con una foto a medias) debe seguir
    console.warn("No se pudo avisar a Sentry", error);
  }
}

// Si Sentry no arranca (un DSN mal escrito, una opción que cambie con el SDK), la app sigue sin él
export function iniciarSentry({ dsn, entorno = "production", version } = {}) {
  if (!dsn) return false;
  try {
    iniciar({ dsn, entorno, version });
  } catch (error) {
    console.error("Sentry no se pudo iniciar: la app sigue sin él", error);
    return false;
  }
  return true;
}

// Para createRoot. Solo con Sentry activo: sin él, los manejadores de Sentry sustituirían a los
// de React y los errores de los componentes no saldrían ni en la consola. Con él, también salen
export function manejadoresDeErrores(activo) {
  if (!activo) return {};
  const aSentry = () => Sentry.reactErrorHandler((error, info) => console.error(error, info?.componentStack));
  return { onUncaughtError: aSentry(), onCaughtError: aSentry(), onRecoverableError: aSentry() };
}

function iniciar({ dsn, entorno, version }) {
  Sentry.init({
    dsn,
    environment: entorno,
    release: version || undefined,
    // En la v11 sendDefaultPii ya no cuenta y por defecto se recoge todo: se apaga aquí
    dataCollection: {
      userInfo: false,
      cookies: false,
      httpHeaders: false,
      httpBodies: [],
      urlQueryParams: false,
      graphQL: { document: false, variables: false },
      genAI: { inputs: false, outputs: false },
      mcp: { inputs: false, outputs: false },
      databaseQueryData: false,
      queues: false,
      stackFrameVariables: false,
    },
    integrations: [Sentry.browserTracingIntegration()],
    tracesSampleRate: 0.1,
    tracePropagationTargets: [],
    beforeSend: sinDatosPrivados,
    beforeSendSpan: spanSinDatos,
    beforeBreadcrumb: migaSinDatos,
  });
}
