import { useState, useEffect, useRef } from "react";
import Button from "../components/Button";
import Icon from "../components/Icon";
import InspectionForm from "../components/inspectionForm";
import SyncStatusBar from "../components/SyncStatusBar";
import { useTituloPagina } from "../hooks/useTituloPagina";
import api, { salir } from "../services/api";
import {
  getRejectedEvidences,
  keepOnlyChecklists,
  reintentarEvidencia,
  removeOfflineEvidence,
  syncPendingEvidences,
  syncPendingMarcas,
  EVENTO_BD_BLOQUEADA,
} from "../services/offline";
import { marcarPunto } from "../services/checklists";
import {
  DESCRIPCION_MAX,
  formularioEvidencia,
  limpiarDescripcion,
  motivoDescripcionNoValida,
  plazoSubida,
} from "../services/formularioEvidencia";
import KindBadge from "../components/KindBadge";
import { horaDeArchivo } from "../utils/hora";
import { withJitter } from "../utils/jitter";

// Diccionarios para mostrar estado con etiqueta legible y estilo visual consistente.
const ESTADO_BADGE = {
  PENDIENTE: "bg-slate-200 text-slate-700",
  EN_PROGRESO: "bg-amber-100 text-amber-900",
  COMPLETADA: "bg-emerald-100 text-emerald-900",
};
const ESTADO_LABEL = {
  PENDIENTE: "Pendiente",
  EN_PROGRESO: "En curso",
  COMPLETADA: "Completada",
};

// Sube una foto guardada en el móvil con el mismo multipart que una subida normal.
// capturedAt null = archivo elegido, sin hora fiable; las guardadas antes del #29 no
// tienen la clave y el archivo conserva su lastModified.
const subirGuardada = (evidence) =>
  api.post(
    `/inspecciones/${evidence.inspectionId}/evidencias/`,
    formularioEvidencia({
      file: evidence.file,
      room: evidence.room,
      description: evidence.description,
      hash: evidence.hash,
      punto: evidence.punto,
      capturedAt:
        "capturedAt" in evidence
          ? evidence.capturedAt
          : horaDeArchivo(evidence.file),
    }),
    // Una subida colgada no puede bloquear la cola (se sube de una en una)
    { timeout: plazoSubida(evidence.file?.size) },
  );

// Si quedan fotos sin subir (servidor caído, red que va y viene), otro intento al rato
const REINTENTO_MS = 30000;
const FOCUS_RING = "focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-brand-600";
// Aviso al quitar la última rechazada (descartada, reintentada o corregida)
const NO_QUEDAN_RECHAZADAS = "No quedan fotos rechazadas en este móvil.";

// Inspecciones en las que el operario puede seguir trabajando
const isActive = (i) => i.estado === "PENDIENTE" || i.estado === "EN_PROGRESO";

// Los checklists guardados son para trabajar sin red: si no se pueden borrar, no estorba
const pruneChecklists = (ids) =>
  keepOnlyChecklists(ids).catch((e) =>
    console.warn("No se pudieron borrar los checklists guardados en el móvil", e),
  );

// Salir navega a /login y cortaría el borrado: se le espera, pero no más de un segundo
// (otra pestaña puede tener bloqueada la base de datos)
const LOGOUT_WAIT_MS = 1000;
const logOut = () =>
  Promise.race([pruneChecklists([]), new Promise((r) => setTimeout(r, LOGOUT_WAIT_MS))]).then(salir);

export default function InspectionPage() {
  // Estado principal de la pantalla del operario.
  const [inspecciones, setInspecciones] = useState([]);
  const [seleccionada, setSeleccionada] = useState(null);
  useTituloPagina(
    seleccionada
      ? `${seleccionada.propiedad_nombre || "Inspección"} · #${seleccionada.id}`
      : "Mis inspecciones",
  );
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [syncInfo, setSyncInfo] = useState(null);
  // Sube tras cada sincronización con cambios: el formulario abierto recarga su checklist
  const [recargas, setRecargas] = useState(0);
  // Sube cuando cambian las marcas guardadas en el móvil: la franja de estado las recuenta
  const [marksVersion, setMarksVersion] = useState(0);
  const refreshMarks = () => setMarksVersion((n) => n + 1);
  // Cambia con cada resumen de subida: el mismo texto dos veces se vuelve a anunciar
  const [syncInfoKey, setSyncInfoKey] = useState(0);
  // Última inspección finalizada: se dice en el listado hasta que se abre otra
  const [finished, setFinished] = useState(null);
  // Fotos guardadas en el móvil que el servidor rechazó (no se reintentan solas)
  const [rechazadas, setRechazadas] = useState([]);
  // Corregir la descripción de una rechazada (p. ej. por caracteres invisibles) y
  // reenviarla. Solo una a la vez: { id, texto, limpiada, error, fallo, enviando }
  const [corrigiendo, setCorrigiendo] = useState(null);
  // Fallos al leer o escribir las fotos guardadas en el móvil (IndexedDB)
  const [avisoLocal, setAvisoLocal] = useState(null);
  const montada = useRef(false);
  const reintento = useRef(null);
  // Solo vale la última lectura: una anterior podría traer una foto ya descartada
  const ultimaLectura = useRef(0);
  const tituloRechazadas = useRef(null);
  // h1 de la pantalla (listado o detalle): adonde va el foco si desaparece el aviso
  const tituloPagina = useRef(null);
  // Al abrir una inspección o volver al listado, el botón pulsado desaparece: el foco va al
  // título, o a la tarjeta de la que se deja
  const cards = useRef(new Map());
  const lastOpened = useRef(null);
  const selectedId = seleccionada?.id;
  useEffect(() => {
    if (selectedId !== undefined) {
      lastOpened.current = selectedId;
      tituloPagina.current?.focus();
    } else if (lastOpened.current !== null) {
      (cards.current.get(lastOpened.current) ?? tituloPagina.current)?.focus();
      lastOpened.current = null;
    }
  }, [selectedId]);

  const cargarRechazadas = () => {
    const lectura = ++ultimaLectura.current;
    return getRejectedEvidences()
      .then((lista) => {
        if (montada.current && lectura === ultimaLectura.current) {
          setRechazadas(lista);
          // Si vuelve a haber alguna, el «no quedan» de antes ya no es verdad; además,
          // así la próxima vez cambia el texto y se vuelve a anunciar
          if (lista.length > 0) setSyncInfo((s) => (s === NO_QUEDAN_RECHAZADAS ? null : s));
          // Si la que se corregía ya no está (descartada, reenviada…), se olvida: si
          // vuelve a la lista no debe reabrirse con el texto de entonces
          setCorrigiendo((c) => (c && lista.some((r) => r.id === c.id) ? c : null));
          return lista;
        }
        return null;
      })
      .catch((e) => {
        // Se deja la lista que había: vaciarla escondería fotos que siguen en el móvil
        console.error("No se pudieron leer las fotos guardadas", e);
        if (montada.current) {
          setAvisoLocal("No se pudieron comprobar las fotos guardadas en este móvil.");
        }
      });
  };

  // Carga el listado de inspecciones asignadas al operario autenticado.
  // Solo vale la última petición: una anterior puede traer una que ya se ha finalizado
  const lastLoad = useRef(0);
  const cargar = () => {
    const mine = ++lastLoad.current;
    return api
      .get("/inspecciones/")
      .then((res) => {
        if (mine !== lastLoad.current) return;
        setError(null);
        setInspecciones(res.data);
        // Las terminadas o reasignadas ya no necesitan su copia en el móvil
        pruneChecklists(res.data.filter(isActive).map((i) => i.id));
      })
      .catch(() => {
        if (mine === lastLoad.current) setError("No se pudieron cargar las inspecciones.");
      })
      .finally(() => {
        if (mine === lastLoad.current) setLoading(false);
      });
  };

  // El servidor ya la ha cerrado. Sin recargar la página: se perdería el aviso
  const handleCompleted = (done) => {
    setFinished(done);
    // Si ya se había vuelto al listado, su tarjeta desaparece con el foco puesto
    if (document.activeElement === cards.current.get(done.id)) tituloPagina.current?.focus();
    setInspecciones((list) => list.filter((i) => i.id !== done.id));
    // El operario pudo volver al listado y abrir otra mientras se cerraba esta
    setSeleccionada((current) => (current?.id === done.id ? null : current));
    cargar();
  };

  // Si hay conexión, sube las fotos guardadas en el móvil
  // Marcas del checklist hechas sin red; las que el servidor rechaza se avisan todas
  const sincronizarMarcas = () =>
    syncPendingMarcas((m) =>
      marcarPunto(m.inspectionId, m.puntoId, {
        resultado: m.resultado,
        nota: m.nota || "",
        marcado_en_dispositivo: m.marcadoEnDispositivo,
      }),
    )
      .then((r) => {
        if (!montada.current) return;
        refreshMarks();
        if (r.syncedCount > 0 || r.rejected.length > 0) setRecargas((n) => n + 1);
        if (r.rejected.length === 0) return;
        const n = r.rejected.length;
        const motivos = [...new Set(r.rejected.map((x) => x.motivo))].join(" / ");
        setAvisoLocal(
          `${n === 1 ? "1 marca del checklist no se aplicó" : `${n} marcas del checklist no se aplicaron`}: ${motivos}`,
        );
      })
      .catch((e) => {
        console.error("Falló la sincronización de las marcas del checklist", e);
        if (montada.current) {
          setAvisoLocal("No se pudieron sincronizar las marcas del checklist guardadas en este móvil; se volverá a intentar.");
        }
      });

  const sincronizar = () => {
    if (!navigator.onLine) return Promise.resolve();
    return Promise.all([sincronizarMarcas(), sincronizarFotos()]);
  };

  // Solo procesa el resultado quien arrancó la tanda (los que se suman reciben null)
  const sincronizarFotos = () =>
    syncPendingEvidences(subirGuardada)
      .then((result) => {
        if (!montada.current || !result) return;
        clearTimeout(reintento.current);
        if (result.error) {
          setAvisoLocal("No se pudieron subir todas las fotos guardadas en este móvil; se volverá a intentar.");
        }
        if (result.rejected.length > 0) cargarRechazadas();
        const partes = [];
        if (result.syncedCount > 0) {
          setRecargas((n) => n + 1);
          // Desde la sesión 3 de la PWA toda foto pasa por la cola: sale tras cada tanda
          partes.push(result.syncedCount === 1 ? "1 foto subida." : `${result.syncedCount} fotos subidas.`);
          cargar();
        }
        for (const a of result.avisos || []) {
          partes.push(`Aviso del servidor — ${a.room || "sin estancia"}: ${a.aviso}`);
        }
        if (result.failedCount > 0) {
          const n = result.failedCount;
          partes.push(`${n === 1 ? "1 foto pendiente de subir" : `${n} fotos pendientes de subir`}: se volverá a intentar.`);
          reintento.current = setTimeout(() => {
            if (navigator.onLine) sincronizarFotos();
          }, withJitter(REINTENTO_MS));
        }
        if (partes.length > 0) {
          setSyncInfo(partes.join(" "));
          setSyncInfoKey((n) => n + 1);
        }
      })
      .catch((e) => {
        console.error("Falló la sincronización de las fotos guardadas", e);
        if (montada.current) {
          setAvisoLocal(
            "No se pudieron sincronizar las fotos guardadas en este móvil; se volverá a intentar.",
          );
        }
      });

  // Tras quitar una rechazada, el botón pulsado desaparece: el foco va al aviso si sigue
  // en pantalla y, si era la última, al encabezado (si no, caería en <body>) avisando
  const enfocarTrasRechazada = (lista) => {
    if (lista?.length === 0) {
      setSyncInfo(NO_QUEDAN_RECHAZADAS);
      tituloPagina.current?.focus();
    } else {
      tituloRechazadas.current?.focus();
    }
  };

  // Desde la franja de estado. Si no se habían podido leer, se vuelven a leer
  const reviewPending = useRef(false);
  const showRejected = () => {
    reviewPending.current = false;
    tituloRechazadas.current.focus({ preventScroll: true });
    // `focus` solo acerca el título al borde: arriba del todo se ve también la foto
    tituloRechazadas.current.scrollIntoView?.({ block: "start" });
  };
  const reviewRejected = async () => {
    if (tituloRechazadas.current) {
      showRejected();
      return;
    }
    reviewPending.current = true;
    setAvisoLocal(null); // si vuelve a fallar, se anuncia otra vez
    const lista = await cargarRechazadas();
    // Sin nada que enseñar, el foco no debe saltar cuando aparezca una más tarde
    if (!lista?.length) reviewPending.current = false;
  };
  // El aviso no está pintado hasta después de leerlas
  useEffect(() => {
    if (reviewPending.current && tituloRechazadas.current) showRejected();
  }, [rechazadas]);

  const descartar = async (r) => {
    const confirmado = window.confirm(
      `¿Descartar la foto de ${r.room || "sin estancia"}? Se borrará de este móvil y no se podrá recuperar.`,
    );
    if (!confirmado) return;
    try {
      await removeOfflineEvidence(r.id);
    } catch (e) {
      console.error("No se pudo descartar la foto", e);
      setAvisoLocal("No se pudo descartar la foto. Inténtalo de nuevo.");
      return;
    }
    enfocarTrasRechazada(await cargarRechazadas());
  };

  // Para rechazos que ya no aplican (p. ej. un permiso que se arregló)
  const reintentar = async (r) => {
    try {
      await reintentarEvidencia(r.id);
    } catch (e) {
      console.error("No se pudo volver a poner en cola la foto", e);
      setAvisoLocal("No se pudo reintentar la foto. Inténtalo de nuevo.");
      return;
    }
    enfocarTrasRechazada(await cargarRechazadas());
    sincronizar();
  };

  const campoCorreccion = useRef(null);
  const botonesCorregir = useRef(new Map());

  const empezarCorreccion = (r) => {
    const original = r.description ?? "";
    const texto = limpiarDescripcion(original);
    setCorrigiendo({ id: r.id, texto, limpiada: texto !== original, error: null, fallo: null, enviando: false });
  };

  // Al cancelar, el campo desaparece: el foco vuelve al botón que lo abrió (tras pintarlo)
  const focoAlBoton = useRef(null);
  const cancelarCorreccion = () => {
    focoAlBoton.current = corrigiendo?.id;
    setCorrigiendo(null);
  };

  // Solo cambia la corrección de esa foto: el operario pudo abrir otra mientras se guardaba
  const actualizarCorreccion = (id, cambios) =>
    setCorrigiendo((c) => (c?.id === id ? (cambios && { ...c, ...cambios }) : c));

  const guardarCorreccion = async (e) => {
    e.preventDefault();
    if (!corrigiendo || corrigiendo.enviando) return;
    const { id } = corrigiendo;
    // Lo invisible pegado al editar tampoco lo puede ver ni borrar el operario
    const texto = limpiarDescripcion(corrigiendo.texto);
    const error = motivoDescripcionNoValida(texto);
    if (error) {
      actualizarCorreccion(id, { error });
      campoCorreccion.current?.focus();
      return;
    }
    // El fallo se vacía en cada intento: si se repite, cambia y se vuelve a anunciar
    actualizarCorreccion(id, { enviando: true, fallo: null });
    try {
      await reintentarEvidencia(id, { description: texto });
    } catch (err) {
      console.error("No se pudo guardar la descripción corregida", err);
      actualizarCorreccion(id, {
        enviando: false,
        fallo: "No se pudo reenviar la foto: no se pudo guardar en este móvil. Inténtalo de nuevo.",
      });
      return;
    }
    actualizarCorreccion(id, null);
    enfocarTrasRechazada(await cargarRechazadas());
    sincronizar();
  };

  // Al abrir el campo, el foco va a él; al cancelar, al botón «Corregir descripción»
  const idCorrigiendo = corrigiendo?.id;
  useEffect(() => {
    if (idCorrigiendo !== undefined) {
      campoCorreccion.current?.focus();
    } else if (focoAlBoton.current != null) {
      botonesCorregir.current.get(focoAlBoton.current)?.focus();
      focoAlBoton.current = null;
    }
  }, [idCorrigiendo]);

  useEffect(() => {
    montada.current = true;
    // Hidratación inicial de datos al entrar en la página.
    cargar();
    cargarRechazadas();
    // Reintenta sincronización al recuperar conectividad del dispositivo.
    sincronizar();
    window.addEventListener("online", sincronizar);
    // PWA (#15): al volver a la app (iOS no tiene Background Sync, y en segundo plano el
    // móvil puede haber recuperado la red sin que llegue «online»)
    const alVolver = () => {
      if (document.visibilityState === "visible") sincronizar();
    };
    document.addEventListener("visibilitychange", alVolver);
    const avisarBloqueo = () =>
      setAvisoLocal("CheckIt está abierto en otra pestaña con una versión anterior: ciérrala para guardar datos en este móvil.");
    window.addEventListener(EVENTO_BD_BLOQUEADA, avisarBloqueo);

    // Limpieza del listener al desmontar la página.
    return () => {
      montada.current = false;
      clearTimeout(reintento.current);
      window.removeEventListener("online", sincronizar);
      document.removeEventListener("visibilitychange", alVolver);
      window.removeEventListener(EVENTO_BD_BLOQUEADA, avisarBloqueo);
    };
    // Solo al montar: las funciones leen estado mediante refs y setters estables
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Solo se muestran inspecciones en curso o pendientes de completar.
  const activas = inspecciones.filter(isActive);

  return (
    <div data-operator-app className="flex min-h-dvh flex-col">
      {/* Pegada arriba para que el estado de la subida esté siempre a la vista; en pantallas
          muy bajas (apaisado, zoom del 400 %) no, porque taparía el contenido */}
      <header className="z-10 bg-white [@media(min-height:30rem)]:sticky [@media(min-height:30rem)]:top-0">
        <div className="mx-auto flex min-h-14 max-w-lg items-center gap-2 px-4">
          {seleccionada ? (
            <>
              <button
                type="button"
                onClick={() => {
                  // Al volver, recarga para ver cambios hechos dentro del formulario.
                  setSeleccionada(null);
                  cargar();
                }}
                className={`-ml-3 inline-flex min-h-12 shrink-0 items-center gap-1 rounded-lg px-2 text-[15px] font-semibold text-brand-700 hover:bg-brand-50 ${FOCUS_RING}`}
              >
                <Icon name="back" />
                Volver
              </button>
              <h1
                ref={tituloPagina}
                tabIndex={-1}
                className="min-w-0 py-1.5 text-[17px] leading-tight font-bold text-slate-900 focus:outline-hidden"
              >
                {/* Dos líneas como mucho mientras la cabecera va pegada (entero, en el listado) */}
                <span className="[@media(min-height:30rem)]:line-clamp-2 [overflow-wrap:anywhere]">
                  {seleccionada.propiedad_nombre || "Inspección"}
                </span>{" "}
                <span className="flex flex-wrap items-center gap-2 text-sm font-medium text-slate-600">
                  #{seleccionada.id} <KindBadge kind={seleccionada.kind} />
                </span>
              </h1>
            </>
          ) : (
            <>
              <img src="/favicon.svg" alt="" className="size-7" />
              <span className="flex-1 text-lg font-bold tracking-tight text-slate-900">CheckIt</span>
              <button
                type="button"
                // Borra los checklists del móvil, anula el refresh en el servidor y va a /login
                onClick={logOut}
                className={`-mr-2 min-h-12 rounded-lg px-2 text-[15px] font-semibold text-slate-700 hover:bg-slate-100 ${FOCUS_RING}`}
              >
                Cerrar sesión
              </button>
            </>
          )}
        </div>
        <SyncStatusBar refreshKey={marksVersion} onReviewRejected={reviewRejected} />
      </header>

      <main className="mx-auto flex w-full max-w-lg flex-1 flex-col px-4 pt-5">
        {/* Mensajes de sincronización y estado de carga/errores. */}
        {/* Siempre montada: un role=status recién insertado se anuncia mal */}
        <div role="status" aria-live="polite" aria-atomic="true">
          {syncInfo && <p key={syncInfoKey} className="mb-4 text-[15px] text-slate-700">{syncInfo}</p>}
        </div>
        {avisoLocal && (
          <p role="alert" className="mb-4 text-[15px] font-medium text-red-700">
            {avisoLocal}
          </p>
        )}
        {rechazadas.length > 0 && (
          <section
            aria-labelledby="titulo-rechazadas"
            className="mb-6 rounded-xl border border-l-[6px] border-red-300 border-l-red-700 bg-white p-4 text-[15px] text-slate-700"
          >
            {/* Solo el título es región viva: la lista y los botones no se releen */}
            <div role="alert">
              <h2
                id="titulo-rechazadas"
                ref={tituloRechazadas}
                tabIndex={-1}
                // Bajo la cabecera pegada
                className="scroll-mt-32 text-[17px] leading-snug font-bold text-red-800 focus:outline-hidden"
              >
                El servidor no aceptó{" "}
                {rechazadas.length === 1
                  ? "una foto guardada"
                  : `${rechazadas.length} fotos guardadas`}{" "}
                en este móvil
              </h2>
            </div>
            <p className="mt-1">
              No aparecerán en el acta. Puedes reintentarlas o descartarlas y
              volver a tomarlas.
            </p>
            <ul className="mt-3 flex flex-col divide-y divide-slate-200">
              {rechazadas.map((r, i) => {
                const cual = `la foto ${i + 1} de ${rechazadas.length} (${r.room || "sin estancia"})`;
                const enCorreccion = corrigiendo?.id === r.id ? corrigiendo : null;
                const ids = {
                  campo: `correccion-${r.id}`,
                  contador: `correccion-contador-${r.id}`,
                  limpiada: `correccion-limpiada-${r.id}`,
                  error: `correccion-error-${r.id}`,
                };
                return (
                  <li key={r.id} className="flex flex-col gap-3 py-3 first:pt-0 last:pb-0">
                    <div className="flex flex-col gap-3">
                      <span>
                        <span className="font-semibold text-slate-900">{r.room || "Sin estancia"}</span>
                        : {r.motivo}
                      </span>
                      <span className="grid grid-cols-2 gap-2">
                        {/* Las fotos de un punto del checklist se suben sin descripción */}
                        {!r.punto && !enCorreccion && (
                          <Button
                            ref={(el) => {
                              if (el) botonesCorregir.current.set(r.id, el);
                              else botonesCorregir.current.delete(r.id);
                            }}
                            onClick={() => empezarCorreccion(r)}
                            aria-label={`Corregir descripción de ${cual}`}
                            className="col-span-2"
                          >
                            Corregir descripción
                          </Button>
                        )}
                        <Button variant="neutral" onClick={() => reintentar(r)} aria-label={`Reintentar ${cual}`}>
                          Reintentar
                        </Button>
                        <Button variant="danger" onClick={() => descartar(r)} aria-label={`Descartar ${cual}`}>
                          Descartar
                        </Button>
                      </span>
                    </div>
                    {enCorreccion && (
                      <form onSubmit={guardarCorreccion} noValidate className="flex flex-col gap-1">
                        <label htmlFor={ids.campo} className="font-semibold text-slate-900">
                          Descripción de {cual}
                        </label>
                        <textarea
                          id={ids.campo}
                          ref={campoCorreccion}
                          value={enCorreccion.texto}
                          aria-invalid={enCorreccion.error ? "true" : undefined}
                          aria-describedby={[
                            enCorreccion.error && ids.error,
                            ids.contador,
                            enCorreccion.limpiada && ids.limpiada,
                          ]
                            .filter(Boolean)
                            .join(" ")}
                          onChange={(e) =>
                            setCorrigiendo((c) => ({ ...c, texto: e.target.value, error: null }))
                          }
                          className="h-28 w-full resize-none rounded-xl border border-slate-500 bg-white px-3 py-3 text-base text-slate-900 focus:outline-hidden focus:ring-2 focus:ring-brand-600"
                        />
                        <p id={ids.contador} className="text-right text-sm text-slate-600">
                          {/* Como el servidor: un emoji es un carácter (no dos) */}
                          {[...enCorreccion.texto].length} de {DESCRIPCION_MAX} caracteres
                        </p>
                        {enCorreccion.limpiada && (
                          <p id={ids.limpiada} className="text-sm text-slate-700">
                            Se han quitado caracteres invisibles que el servidor no acepta.
                          </p>
                        )}
                        {enCorreccion.error && (
                          <p id={ids.error} className="text-sm font-medium text-red-700">
                            {enCorreccion.error}
                          </p>
                        )}
                        {/* Siempre montado: un fallo que se repite se vuelve a anunciar */}
                        <div role="alert" className="text-sm font-medium text-red-700">
                          {enCorreccion.fallo && <p>{enCorreccion.fallo}</p>}
                        </div>
                        <span className="mt-1 flex flex-col gap-2">
                          <Button type="submit" disabled={enCorreccion.enviando} aria-label={`Guardar y reenviar ${cual}`}>
                            Guardar y reenviar
                          </Button>
                          <Button
                            variant="neutral"
                            onClick={cancelarCorreccion}
                            aria-label={`Cancelar la corrección de ${cual}`}
                          >
                            Cancelar
                          </Button>
                        </span>
                      </form>
                    )}
                  </li>
                );
              })}
            </ul>
          </section>
        )}
        {/* Encabezado del listado desde el principio, también mientras carga: es donde va
            el foco al entrar tras «Reintentar» (ProtectedRoute) */}
        {!seleccionada && (
          <div className="mb-4">
            <h1
              ref={tituloPagina}
              tabIndex={-1}
              className="scroll-mt-32 text-2xl font-bold tracking-tight text-slate-900 focus:outline-hidden"
            >
              Mis inspecciones
            </h1>
          </div>
        )}
        {/* Bajo el título, que recibe el foco: más arriba podría quedar fuera de la vista */}
        <div role="status" aria-live="polite" aria-atomic="true">
          {finished && (
            <p className="mb-4 flex items-start gap-2 rounded-xl border border-emerald-200 bg-emerald-50 px-3 py-3 text-[15px] font-semibold text-emerald-900 [overflow-wrap:anywhere]">
              <Icon name="check" className="mt-0.5 size-5" />
              <span>
                Inspección finalizada: {finished.propiedad_nombre || "sin nombre"} (#{finished.id}).
              </span>
            </p>
          )}
        </div>
        {loading && (
          <p role="status" className="text-[15px] text-slate-600">Cargando inspecciones…</p>
        )}
        {error && <p role="alert" className="text-[15px] font-medium text-red-700">{error}</p>}

        {/* Un refresco que falla no esconde lo que ya se había cargado */}
        {!loading && (!error || inspecciones.length > 0) && (
          <>
            {/* ── Vista detalle de una inspección ── */}
            {seleccionada ? (
              <>
                <InspectionForm
                  key={seleccionada.id}
                  inspectionId={seleccionada.id}
                  recarga={recargas}
                  onCompleted={() => handleCompleted(seleccionada)}
                  // Cada foto va a la cola: se sube en segundo plano, de una en una.
                  // Sin red espera al evento «online» o a volver a la app
                  onFotoGuardada={() => {
                    if (navigator.onLine) sincronizarFotos();
                  }}
                />
              </>
            ) : (
              /* ── Lista de inspecciones activas (el encabezado va arriba) ── */
              <>
                {activas.length === 0 ? (
                  <p className="text-[15px] text-slate-600">
                    No tienes inspecciones pendientes asignadas.
                  </p>
                ) : (
                  // Cada tarjeta abre el formulario de captura para esa inspección.
                  <ul className="space-y-3 pb-8">
                    {activas.map((insp) => (
                      <li key={insp.id}>
                        <button
                          type="button"
                          ref={(el) => {
                            if (el) cards.current.set(insp.id, el);
                            else cards.current.delete(insp.id);
                          }}
                          onClick={() => {
                            setFinished(null);
                            setSeleccionada(insp);
                          }}
                          className={`min-h-20 w-full rounded-xl border border-slate-300 bg-white p-4 text-left transition hover:border-brand-600 ${FOCUS_RING}`}
                        >
                          <div className="flex items-center gap-3">
                            <div className="min-w-0 flex-1">
                              <p className="text-[17px] leading-snug font-semibold text-slate-900 [overflow-wrap:anywhere]">
                                {insp.propiedad_nombre}
                              </p>
                              <p className="mt-0.5 text-[15px] text-slate-600">
                                #{insp.id} ·{" "}
                                {new Date(
                                  insp.fecha_creacion,
                                ).toLocaleDateString("es-ES", { day: "numeric", month: "short", year: "numeric" })}
                              </p>
                              <KindBadge kind={insp.kind} className="mt-1.5" />
                            </div>
                            <span
                              className={`shrink-0 rounded-md px-2.5 py-1 text-[13px] font-semibold ${ESTADO_BADGE[insp.estado]}`}
                            >
                              {ESTADO_LABEL[insp.estado]}
                            </span>
                            <Icon name="next" className="size-5 text-slate-500" />
                          </div>
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
              </>
            )}
          </>
        )}
      </main>
    </div>
  );
}
