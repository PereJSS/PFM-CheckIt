// Huella y miniatura de cada foto antes de guardarla en la cola local.
// En un Web Worker si el navegador tiene Worker y OffscreenCanvas (Safari desde 16.4);
// si no, o si el worker falla, en el hilo principal. La huella es siempre la del
// archivo original: es lo que se sube y lo que sella el servidor.
import { calculateSHA256 } from "../utils/hash";
import { crearMiniatura } from "../utils/miniatura";
import { avisarFallo } from "../observabilidad";

// Plazo para que el worker conteste una foto. Si no, se descarta (puede haberse quedado
// atascado decodificando una imagen enorme) y la foto se hace en el hilo principal.
export const ESPERA_WORKER_MS = 20000;

// undefined: sin crear todavía; null: no hay worker (o se cayó) y no se reintenta
let worker;
let siguienteId = 0;
const enCurso = new Map();

const fallarTodas = (error) => {
  for (const { reject } of enCurso.values()) reject(error);
  enCurso.clear();
};

// La foto sigue adelante en el hilo principal: sin esto, Sentry no vería que el worker falla
// (los console.* no se envían). Mensajes fijos y solo el tipo del error, nunca su texto
// Una vez por motivo y tipo en cada sesión: una ráfaga con el mismo fallo no gasta la cuota.
// El tipo solo si parece un nombre de error (RangeError…): lo pone quien lanza
const avisados = new Set();
function avisar(motivo, error) {
  const tipo = /^[A-Za-z]{1,40}$/.test(error?.name ?? "") ? error.name : undefined;
  const clave = `${motivo}|${tipo ?? ""}`;
  if (avisados.has(clave)) return;
  avisados.add(clave);
  avisarFallo(`Worker de fotos: ${motivo}`, tipo ? { tipo } : {});
}

function descartarWorker(w, motivo, detalle) {
  console.warn(`El worker de las fotos ${motivo}; se sigue en el hilo principal`, detalle);
  avisar(motivo);
  w.onmessage = null;
  w.onerror = null;
  w.onmessageerror = null;
  w.terminate();
  if (worker === w) worker = null;
  fallarTodas(new Error(`worker: ${motivo}`));
}

function obtenerWorker() {
  if (worker !== undefined) return worker;
  worker = null;
  if (typeof Worker === "undefined" || typeof OffscreenCanvas === "undefined") return worker;
  try {
    const w = new Worker(new URL("../workers/foto.worker.js", import.meta.url), { type: "module" });
    w.onmessage = ({ data }) => {
      const tarea = enCurso.get(data.id);
      if (!tarea) return;
      enCurso.delete(data.id);
      if (data.error) {
        avisar("no pudo con una foto", { name: data.tipo });
        tarea.reject(new Error(data.error));
      }
      else tarea.resolve({ hash: data.hash, miniatura: data.miniatura ?? null });
    };
    // Un worker caído no se recupera: lo pendiente pasa al hilo principal
    w.onerror = (evento) => descartarWorker(w, "falló", evento);
    w.onmessageerror = (evento) => descartarWorker(w, "envió un mensaje ilegible", evento);
    worker = w;
  } catch (e) {
    console.warn("No se pudo crear el worker de las fotos", e);
    avisar("no se pudo crear", e);
  }
  return worker;
}

const enWorker = (w, foto) =>
  new Promise((resolve, reject) => {
    const id = ++siguienteId;
    const plazo = setTimeout(() => descartarWorker(w, "no contestó a tiempo"), ESPERA_WORKER_MS);
    const terminar = (fn) => (valor) => {
      clearTimeout(plazo);
      fn(valor);
    };
    enCurso.set(id, { resolve: terminar(resolve), reject: terminar(reject) });
    try {
      w.postMessage({ id, foto });
    } catch (e) {
      // p. ej. DataCloneError: no se pudo pasar el archivo al worker
      avisar("no se pudo enviar la foto", e);
      enCurso.delete(id);
      clearTimeout(plazo);
      reject(e);
    }
  });

async function enHiloPrincipal(foto) {
  const hash = await calculateSHA256(foto);
  let miniatura = null;
  try {
    miniatura = await crearMiniatura(foto);
  } catch (e) {
    console.warn("No se pudo crear la miniatura de la foto", e);
  }
  return { hash, miniatura };
}

// Una foto cada vez: en una ráfaga, varias fotos de 8 MB decodificadas a la vez pueden
// agotar la memoria del móvil. Un fallo no para las siguientes.
let cola = Promise.resolve();

export function procesarFoto(foto) {
  const turno = cola.then(() => procesarAhora(foto));
  cola = turno.catch(() => {});
  return turno;
}

async function procesarAhora(foto) {
  const w = obtenerWorker();
  if (w) {
    try {
      return await enWorker(w, foto);
    } catch (e) {
      console.warn("El worker no pudo con la foto; se hace en el hilo principal", e);
    }
  }
  return enHiloPrincipal(foto);
}

export function _reiniciarParaTests() {
  worker?.terminate?.();
  worker = undefined;
  enCurso.clear();
  avisados.clear();
  cola = Promise.resolve();
}
