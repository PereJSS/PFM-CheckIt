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
  try {
    limpiarSpan(span);
  } catch {
    // Si esto lanzara, el SDK enviaría el span sin limpiar
    span.name = "span sin limpiar";
    span.attributes = {};
  }
  return span;
}

function limpiarSpan(span) {
  span.name = sinParametros(span.name);
  const atributos = span.attributes ?? {};
  for (const [clave, valor] of Object.entries(atributos)) {
    if (/query/i.test(clave) || /^(user|client)\./.test(clave)) delete atributos[clave];
    else if (/url|href|referrer/i.test(clave)) {
      if (valor && typeof valor === "object") valor.value = sinParametros(valor.value);
      else atributos[clave] = sinParametros(valor);
    }
  }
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

// Sin red (operarios en campo) los sobres que fallan se guardan en IndexedDB (base
// "sentry-offline", aparte de la de la app) y se envían al volver la red o al abrir la app.
// Solo los errores y avisos: las trazas (10 %) llenarían las 30 plazas y echarían a los
// errores. Se guarda el evento ya limpio (beforeSend…): lo mismo que iría a Sentry. Los
// errores internos del SDK se saltan beforeSend: sin su marca (ip_address null) no se guardan
export function guardarSinRed(sobre) {
  const elementos = Array.isArray(sobre) ? sobre[1] : undefined;
  if (!Array.isArray(elementos)) return false;
  return elementos.some(
    (elemento) =>
      Array.isArray(elemento) && elemento[0]?.type === "event" && elemento[1]?.user?.ip_address === null,
  );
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

// Las trazas pesan casi la mitad de Sentry y no hacen falta para arrancar: van en un archivo
// aparte. El SDK fecha la carga en el inicio de la página y los tiempos de pintura (web vitals)
// salen bien, pero la duración del span «pageload» incluye esta espera: no usarla para medir.
// Los errores no esperan a esto, se recogen desde iniciarSentry
export async function cargarTrazas() {
  try {
    const { trazasDelNavegador } = await import("./trazas.js");
    Sentry.addIntegration(trazasDelNavegador());
  } catch (error) {
    // Se queda sin trazas, no sin app. Sin red es normal; con red, que se sepa
    console.warn("No se pudieron cargar las trazas de Sentry", error);
    if (navigator.onLine !== false) avisarFallo("No se pudieron cargar las trazas", { etapa: "trazas" });
  }
}

// Con margen: en un móvil lento competirían por la red con el panel y las primeras peticiones
export const ESPERA_TRAZAS_MS = 3000;

export function cargarTrazasTrasElArranque() {
  const esperar = () => setTimeout(cargarTrazas, ESPERA_TRAZAS_MS);
  if (document.readyState === "complete") esperar();
  else window.addEventListener("load", esperar, { once: true });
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
    transport: Sentry.makeBrowserOfflineTransport(Sentry.makeFetchTransport),
    transportOptions: { shouldStore: guardarSinRed, flushAtStartup: true, maxQueueSize: 30 },
    tracesSampleRate: 0.1,
    tracePropagationTargets: [],
    beforeSend: sinDatosPrivados,
    beforeSendSpan: spanSinDatos,
    beforeBreadcrumb: migaSinDatos,
  });
}
