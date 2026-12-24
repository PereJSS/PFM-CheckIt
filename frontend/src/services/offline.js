// Capa de persistencia offline para evidencias usando IndexedDB.
// Se usa como respaldo cuando falla la subida al backend y para reintentar más tarde.

import { openDB } from "idb";
import { getUsuarioIdGuardado } from "./authStorage";
import { esRechazoDefinitivo, motivoDelRechazo } from "./erroresSubida";

// Inicializa/abre la base local y crea el almacén en la primera ejecución.
// v2 (#19): marcas del checklist sin conexión y caché del último checklist leído.
// Una sola conexión por pestaña: abrir una por llamada dejaba conexiones colgadas que
// bloquean la subida de versión de otra pestaña.
let conexion = null;

export function initDB() {
  if (!conexion) {
    conexion = openDB("checkit_db", 2, {
      upgrade(db, oldVersion) {
        if (oldVersion < 1 && !db.objectStoreNames.contains("evidences")) {
          // Store principal de evidencias pendientes (id autoincremental).
          db.createObjectStore("evidences", {
            keyPath: "id",
            autoIncrement: true,
          });
        }
        if (oldVersion < 2) {
          // Una marca por punto: la más reciente del móvil gana
          db.createObjectStore("marcas", { keyPath: ["inspectionId", "puntoId"] });
          db.createObjectStore("checklists", { keyPath: "inspectionId" });
        }
      },
      // Otra pestaña con la versión anterior abierta bloquea la subida de versión
      blocked() {
        console.warn("CheckIt está abierto en otra pestaña con una versión anterior.");
        window.dispatchEvent(new CustomEvent(EVENTO_BD_BLOQUEADA));
      },
      // Esta pestaña bloquea a otra más nueva: se cierra para dejarla actualizar
      blocking(_actual, _nueva, evento) {
        evento?.target?.close();
        conexion = null;
      },
      terminated() {
        conexion = null;
      },
    }).catch((e) => {
      conexion = null;
      throw e;
    });
  }
  return conexion;
}

export const EVENTO_BD_BLOQUEADA = "checkit-bd-bloqueada";

// ── Dueño de cada elemento de la cola (ADR-004, paso 3) ─────────────────────
// Cada foto y marca guarda el id del usuario de la sesión (usuarioId). Solo se sube y se
// muestra con la sesión de ese usuario; las de otro se quedan en el móvil, sin subirse ni
// borrarse, hasta que vuelva a entrar. Las guardadas antes de este cambio no tienen
// dueño: las sube quien tenga la sesión, como antes (el servidor comprueba los permisos).
const esDelUsuario = (item, usuarioId) => item.usuarioId == null || item.usuarioId === usuarioId;
const esDeOtro = (item, usuarioId) => item.usuarioId != null && item.usuarioId !== usuarioId;

// Error al guardar una marca en un punto con otra pendiente de otro usuario
export class MarcaDeOtroUsuarioError extends Error {}

// ── Avisos del estado de cada foto de la cola (PWA, sesión 3) ───────────────
// La tira de fotos de la interfaz sigue cada foto: pendiente → subiendo → subida, o
// rechazada (con motivo), o descartada. Solo en esta pestaña.
const oyentesCola = new Set();

export function suscribirColaFotos(oyente) {
  oyentesCola.add(oyente);
  return () => oyentesCola.delete(oyente);
}

function avisarCola(evento) {
  for (const oyente of oyentesCola) {
    try {
      oyente(evento);
    } catch (e) {
      // Un fallo de la interfaz no puede cortar la subida de las fotos
      console.error("Falló un oyente de la cola de fotos", e);
    }
  }
}

// Guarda una foto en la cola local; la sube después el subidor (syncPendingEvidences).
// evidenceData suele incluir: inspectionId, room, description, punto, hash, file,
// capturedAt, miniatura (Blob para la interfaz; no se sube) y timestamp. Devuelve el id.
export async function saveEvidenceOffline(evidenceData) {
  const db = await initDB();
  const id = await db.add("evidences", { ...evidenceData, usuarioId: getUsuarioIdGuardado() });
  avisarCola({ id, estado: "pendiente" });
  return id;
}

// Devuelve solo las evidencias todavía no sincronizadas, de cualquier usuario: el aviso
// de actualización protege la cola entera.
export async function getAllPendingEvidences() {
  const db = await initDB();
  const all = await db.getAll("evidences");
  // `synced` se conserva por compatibilidad; por defecto los pendientes no lo tienen en true.
  // Las rechazadas por el servidor no se reintentan ni bloquean finalizar la inspección.
  return all.filter((item) => item.synced !== true && item.rechazada !== true);
}

// Fotos que el servidor rechazó (p. ej. 400 o 409): siguen en el móvil para que el
// operario vea el motivo y decida descartarlas; reintentarlas no las arreglaría.
export async function getRejectedEvidences() {
  const db = await initDB();
  const all = await db.getAll("evidences");
  const usuarioId = getUsuarioIdGuardado();
  return all.filter((item) => item.rechazada === true && esDelUsuario(item, usuarioId));
}

// Devuelve false si el operario la descartó mientras se subía: no se resucita
async function marcarRechazada(id, motivo) {
  const db = await initDB();
  const actual = await db.get("evidences", id);
  if (!actual) return false;
  await db.put("evidences", { ...actual, rechazada: true, motivo });
  return true;
}

// El operario pide volver a intentarlo (p. ej. tras un 403 que ya se arregló), o la
// reenvía con la descripción corregida si el servidor la rechazó por ella
export async function reintentarEvidencia(id, { description } = {}) {
  const db = await initDB();
  const actual = await db.get("evidences", id);
  // Solo una rechazada del usuario de la sesión: no se pisa una foto de otro operario
  // del mismo móvil ni una que ya vuelve a estar en cola (p. ej. subiéndose)
  if (!actual || actual.rechazada !== true || !esDelUsuario(actual, getUsuarioIdGuardado())) return;
  // eslint-disable-next-line no-unused-vars
  const { rechazada, motivo, ...pendiente } = actual;
  if (description !== undefined) pendiente.description = description;
  await db.put("evidences", pendiente);
  avisarCola({ id, estado: "pendiente" });
}

// Cuántas fotos y marcas del usuario de la sesión faltan por subir y cuántas fotos rechazó el
// servidor, para la franja de estado
export async function getQueueCounts() {
  const db = await initDB();
  const userId = getUsuarioIdGuardado();
  const [evidences, marks] = await Promise.all([db.getAll("evidences"), db.getAll("marcas")]);
  const mine = evidences.filter((item) => item.synced !== true && esDelUsuario(item, userId));
  const rejected = mine.filter((item) => item.rechazada === true).length;
  return {
    photos: mine.length - rejected,
    marks: marks.filter((m) => esDelUsuario(m, userId)).length,
    rejected,
  };
}

async function borrarEvidencia(id) {
  const db = await initDB();
  await db.delete("evidences", id);
}

// El operario descarta una foto guardada (p. ej. una rechazada)
export async function removeOfflineEvidence(id) {
  await borrarEvidencia(id);
  avisarCola({ id, estado: "descartada" });
}

// Fotos de una inspección que siguen en el móvil (pendientes y rechazadas), del usuario
// de la sesión y con su miniatura: la tira de fotos las enseña también sin red.
export async function getFotosLocales(inspectionId) {
  const db = await initDB();
  const usuarioId = getUsuarioIdGuardado();
  const todas = await db.getAll("evidences");
  return (
    todas
      .filter(
        (item) =>
          item.synced !== true &&
          Number(item.inspectionId) === Number(inspectionId) &&
          esDelUsuario(item, usuarioId),
      )
      // Sin el original (hasta 8 MB): la tira solo necesita la miniatura
      // eslint-disable-next-line no-unused-vars
      .map(({ file, ...resto }) => resto)
  );
}

// Filtra pendientes de una inspección concreta (útil antes de permitir completarla).
// Solo las del usuario de la sesión: las de otro no puede subirlas ni le bloquean.
export async function getPendingEvidencesByInspection(inspectionId) {
  const all = await getAllPendingEvidences();
  const usuarioId = getUsuarioIdGuardado();
  return all.filter(
    (item) => Number(item.inspectionId) === Number(inspectionId) && esDelUsuario(item, usuarioId),
  );
}

// Sincroniza en lote: intenta subir cada evidencia y borra localmente las que suben bien.
// uploadFn es inyectado desde la UI para reutilizar esta lógica con distintos endpoints.
// La sincronización en curso: al montar la página y con cada evento «online» (y dos
// veces en StrictMode) se pedía a la vez y la misma foto se subía dos veces
// Desde la sesión 3 de la PWA toda foto pasa por la cola y quien la guarda pide subirla:
// si llega una petición mientras se sube, al acabar se da otra vuelta con lo nuevo (lo
// que ya falló en esta tanda espera a la siguiente). Se sube de una en una.
let sincronizacionEnCurso = null;
let otraVuelta = false;

// Quien se suma a una tanda en curso recibe null al acabar: solo quien la arrancó procesa
// el resumen (en una ráfaga de 40 fotos, el resto no repite recargas). Si una vuelta
// falla, se devuelve lo ya hecho con `error`.
export function syncPendingEvidences(uploadFn) {
  if (sincronizacionEnCurso) {
    otraVuelta = true;
    return sincronizacionEnCurso.then(
      () => null,
      () => null,
    );
  }
  sincronizacionEnCurso = (async () => {
    const intentadas = new Set();
    const resumen = { total: 0, syncedCount: 0, failedCount: 0, rejected: [], avisos: [] };
    try {
      do {
        otraVuelta = false;
        const r = await sincronizar(uploadFn, intentadas);
        resumen.total += r.total;
        resumen.syncedCount += r.syncedCount;
        resumen.failedCount += r.failedCount;
        resumen.rejected.push(...r.rejected);
        resumen.avisos.push(...r.avisos);
        // Con el límite de peticiones alcanzado, otra vuelta solo recibiría más 429
        if (r.limitada) break;
      } while (otraVuelta);
    } catch (e) {
      console.error("Falló una vuelta de la subida de fotos", e);
      resumen.error = e;
    } finally {
      // En el mismo paso que la última comprobación de otraVuelta: una petición que
      // llegue a partir de aquí arranca una tanda nueva y no se pierde
      sincronizacionEnCurso = null;
    }
    return resumen;
  })();
  return sincronizacionEnCurso;
}

async function sincronizar(uploadFn, intentadas = new Set()) {
  // Sin usuario en la sesión no se sube nada: no se sabría con qué cuenta
  const usuarioId = getUsuarioIdGuardado();
  const pending =
    usuarioId === null
      ? []
      : (await getAllPendingEvidences()).filter((e) => esDelUsuario(e, usuarioId) && !intentadas.has(e.id));
  let syncedCount = 0;
  let failedCount = 0;
  const rejected = [];
  const avisos = [];
  let limitada = false;

  for (const [i, evidence] of pending.entries()) {
    // Si la sesión cambia a mitad, lo que queda se subiría con la cuenta de otro
    if (getUsuarioIdGuardado() !== usuarioId) break;
    intentadas.add(evidence.id);
    avisarCola({ id: evidence.id, estado: "subiendo" });
    let respuesta;
    try {
      respuesta = await uploadFn(evidence);
    } catch (error) {
      if (!esRechazoDefinitivo(error)) {
        // Se mantiene en IndexedDB para reintentar en la siguiente sincronización.
        failedCount += 1;
        avisarCola({ id: evidence.id, estado: "pendiente" });
        if (error?.response?.status === 429) {
          // Las que quedan tampoco entrarían: esperan al siguiente intento de la página
          limitada = true;
          failedCount += pending.length - i - 1;
          break;
        }
        continue;
      }
      // Se aparta (sin borrar la foto) para no reintentarla en cada sincronización
      const motivo = motivoDelRechazo(error);
      try {
        if (await marcarRechazada(evidence.id, motivo)) {
          avisarCola({ id: evidence.id, estado: "rechazada", motivo });
          rejected.push({
            id: evidence.id,
            inspectionId: evidence.inspectionId,
            room: evidence.room,
            motivo,
          });
        }
      } catch (errorAlApartar) {
        // Sin poder apartarla (cuota llena…) sigue pendiente; no corta el resto
        console.error("No se pudo apartar la foto rechazada", errorAlApartar);
        failedCount += 1;
        avisarCola({ id: evidence.id, estado: "pendiente" });
      }
      continue;
    }
    // Ya está en el servidor: aunque no se pueda borrar del móvil, cuenta como subida y
    // se marca para no volver a subirla (saldría dos veces en el acta)
    syncedCount += 1;
    try {
      await borrarEvidencia(evidence.id);
    } catch (errorAlBorrar) {
      console.error("Foto subida que no se pudo borrar del móvil; se marca como subida", errorAlBorrar);
      try {
        const db = await initDB();
        const actual = await db.get("evidences", evidence.id);
        if (actual) await db.put("evidences", { ...actual, synced: true });
      } catch (errorAlMarcar) {
        console.error("Tampoco se pudo marcar como subida: podría volver a subirse", errorAlMarcar);
      }
    }
    if (respuesta?.data?.aviso) avisos.push({ id: evidence.id, room: evidence.room, aviso: respuesta.data.aviso });
    avisarCola({ id: evidence.id, estado: "subida", respuesta: respuesta?.data });
  }

  // Resumen para informar al usuario del resultado del proceso de sync.
  return {
    total: pending.length,
    syncedCount,
    failedCount,
    limitada,
    rejected,
    avisos,
  };
}

// ── Marcas del checklist sin conexión (#19) ─────────────────────────────────
// Solo si es más reciente que la guardada: dos marcas del mismo punto que fallan a la
// vez pueden terminar en cualquier orden
export async function guardarMarcaOffline(marca) {
  const db = await initDB();
  const fila = {
    ...marca,
    inspectionId: Number(marca.inspectionId),
    puntoId: Number(marca.puntoId),
    usuarioId: getUsuarioIdGuardado(),
  };
  const tx = db.transaction("marcas", "readwrite");
  const actual = await tx.store.get([fila.inspectionId, fila.puntoId]);
  // La clave es el punto: no se pisa la pendiente de otro usuario (se pierde si no)
  if (actual && esDeOtro(actual, fila.usuarioId)) {
    await tx.done;
    throw new MarcaDeOtroUsuarioError("Hay una marca pendiente de otro usuario en este punto.");
  }
  if (!actual || actual.marcadoEnDispositivo <= fila.marcadoEnDispositivo) {
    await tx.store.put(fila);
  }
  await tx.done;
}

// Una marca subida en línea deja obsoleta la pendiente del mismo punto (si es anterior)
export async function quitarMarcaOffline(inspectionId, puntoId, hasta) {
  const db = await initDB();
  const clave = [Number(inspectionId), Number(puntoId)];
  const tx = db.transaction("marcas", "readwrite");
  const actual = await tx.store.get(clave);
  if (actual && !esDeOtro(actual, getUsuarioIdGuardado()) && actual.marcadoEnDispositivo <= hasta) {
    await tx.store.delete(clave);
  }
  await tx.done;
}

// Sin inspectionId, todas las de cualquier usuario (aviso de actualización); con él,
// solo las del usuario de la sesión.
export async function getMarcasPendientes(inspectionId) {
  const db = await initDB();
  const todas = await db.getAll("marcas");
  if (inspectionId == null) return todas;
  const usuarioId = getUsuarioIdGuardado();
  return todas.filter((m) => m.inspectionId === Number(inspectionId) && esDelUsuario(m, usuarioId));
}

let marcasEnCurso = null;

// Sube las marcas pendientes. Un rechazo definitivo (p. ej. la inspección ya está
// completada) la quita: es un clic que el operario puede repetir, y se informa.
export function syncPendingMarcas(patchFn) {
  if (!marcasEnCurso) {
    marcasEnCurso = sincronizarMarcas(patchFn).finally(() => {
      marcasEnCurso = null;
    });
  }
  return marcasEnCurso;
}

async function sincronizarMarcas(patchFn) {
  const db = await initDB();
  const usuarioId = getUsuarioIdGuardado();
  const pendientes =
    usuarioId === null ? [] : (await db.getAll("marcas")).filter((m) => esDelUsuario(m, usuarioId));
  let syncedCount = 0;
  let failedCount = 0;
  const rejected = [];
  for (const marca of pendientes) {
    if (getUsuarioIdGuardado() !== usuarioId) break;
    const clave = [marca.inspectionId, marca.puntoId];
    try {
      await patchFn(marca);
      syncedCount += 1;
    } catch (error) {
      if (!esRechazoDefinitivo(error)) {
        failedCount += 1;
        continue;
      }
      rejected.push({ inspectionId: marca.inspectionId, puntoId: marca.puntoId, motivo: motivoDelRechazo(error) });
    }
    try {
      // Solo si no hay otra más nueva del mismo punto, hecha mientras se subía esta
      const actual = await db.get("marcas", clave);
      if (actual && actual.marcadoEnDispositivo === marca.marcadoEnDispositivo) {
        await db.delete("marcas", clave);
      }
    } catch (e) {
      console.error("No se pudo quitar la marca ya sincronizada", e);
    }
  }
  return { total: pendientes.length, syncedCount, failedCount, rejected };
}

// ── Caché del checklist (para cortes de red durante la inspección) ──────────
export async function guardarChecklistCache(inspectionId, checklist) {
  const db = await initDB();
  await db.put("checklists", { inspectionId: Number(inspectionId), checklist });
}

export async function leerChecklistCache(inspectionId) {
  const db = await initDB();
  const fila = await db.get("checklists", Number(inspectionId));
  return fila ? fila.checklist : null;
}

// Borra las copias de las inspecciones que no estén en `inspectionIds` (todas, si va vacío):
// llevan notas y resultados que no deben quedarse en el móvil (RGPD). No toca las marcas ni
// las fotos pendientes de subir.
export async function keepOnlyChecklists(inspectionIds) {
  const keep = new Set(inspectionIds.map(Number));
  const db = await initDB();
  const tx = db.transaction("checklists", "readwrite");
  for (const { inspectionId } of await tx.store.getAll()) {
    if (!keep.has(inspectionId)) await tx.store.delete(inspectionId);
  }
  await tx.done;
}
