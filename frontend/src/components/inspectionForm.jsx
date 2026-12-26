import { useState, useRef, useEffect, useCallback, useMemo, useId } from "react";
import { horaDeArchivo } from "../utils/hora";
import { procesarFoto } from "../services/procesarFoto";
import { useFotosLocales } from "../hooks/useFotosLocales";
import TiraFotos from "./TiraFotos";
import {
  getMarcasPendientes,
  getPendingEvidencesByInspection,
  guardarChecklistCache,
  guardarMarcaOffline,
  MarcaDeOtroUsuarioError,
  leerChecklistCache,
  quitarMarcaOffline,
  saveEvidenceOffline,
} from "../services/offline";
import {
  faltasLocales,
  marcarPunto,
  obtenerChecklist,
  superponerMarcas,
  textoFaltas,
} from "../services/checklists";
import ActionBar from "./ActionBar";
import Button from "./Button";
import ChecklistFlow from "./ChecklistFlow";
import Icon from "./Icon";
import api from "../services/api";
import { trackWork } from "../services/workInProgress";
import {
  DESCRIPCION_MAX,
  limpiarDescripcion,
  longitudDescripcion,
  motivoDescripcionNoValida,
} from "../services/formularioEvidencia";
import { esRechazoDefinitivo, motivoDelRechazo } from "../services/erroresSubida";

const ROOMS = [
  "Salón",
  "Cocina",
  "Baño Principal",
  "Dormitorio 1",
  "Dormitorio 2",
  "Terraza",
];

// ── Visor de cámara en vivo ────────────────────────────────────────────────
// Modal responsable de abrir cámara, mostrar preview y devolver una foto capturada.
// Se queda abierta para hacer varias fotos seguidas (ráfaga); «Hecho» la cierra.
const ENFOCABLES = 'button:not([disabled]), input:not([disabled]), [tabindex]:not([tabindex="-1"])';

function CameraModal({ onCapture, onClose }) {
  // Fotos guardadas desde que se abrió: confirma cada disparo sin cerrar la cámara
  const [hechas, setHechas] = useState(0);
  // Un fallo al guardar se dice aquí: el aviso del formulario queda detrás del diálogo
  const [falloGuardado, setFalloGuardado] = useState(false);
  const entregar = useCallback(
    (file, opciones) =>
      Promise.resolve()
        .then(() => onCapture(file, opciones))
        .then(
          (guardada) => {
            setFalloGuardado(!guardada);
            if (guardada) setHechas((n) => n + 1);
          },
          (e) => {
            console.error("No se pudo guardar la foto de la cámara", e);
            setFalloGuardado(true);
          },
        ),
    [onCapture],
  );
  // Diálogo modal: foco dentro al abrir, Escape cierra, Tab no sale, y al cerrar el foco
  // vuelve a quien lo abrió
  const dialogoRef = useRef(null);
  useEffect(() => {
    const previo = document.activeElement;
    const enfocables = dialogoRef.current?.querySelectorAll(ENFOCABLES);
    (enfocables?.[0] || dialogoRef.current)?.focus();
    return () => {
      if (previo && document.contains(previo)) previo.focus();
    };
  }, []);
  const teclado = (e) => {
    if (e.key === "Escape") {
      e.preventDefault();
      onClose();
      return;
    }
    if (e.key !== "Tab") return;
    const enfocables = [...dialogoRef.current.querySelectorAll(ENFOCABLES)];
    if (enfocables.length === 0) {
      e.preventDefault();
      return;
    }
    const primero = enfocables[0];
    const ultimo = enfocables[enfocables.length - 1];
    if (e.shiftKey && document.activeElement === primero) {
      e.preventDefault();
      ultimo.focus();
    } else if (!e.shiftKey && document.activeElement === ultimo) {
      e.preventDefault();
      primero.focus();
    }
  };
  // Referencias a elementos de DOM para flujo de captura en tiempo real.
  const videoRef = useRef(null);
  const canvasRef = useRef(null);
  const streamRef = useRef(null);
  // ready controla cuándo puede dispararse la foto; error muestra fallback de UI.
  const [ready, setReady] = useState(false);
  // El soporte de getUserMedia se conoce al montar: se deriva en el estado inicial.
  const [error, setError] = useState(() =>
    navigator.mediaDevices?.getUserMedia
      ? null
      : "Tu navegador no soporta acceso a la cámara.",
  );

  useEffect(() => {
    // mounted evita actualizar estado si el modal se desmonta durante tareas async.
    let mounted = true;
    // Copia del nodo <video> para usarla de forma estable en el cleanup.
    const videoNode = videoRef.current;

    if (!navigator.mediaDevices?.getUserMedia) return;

    // Espera a que el video reciba un frame real para evitar capturas negras.
    const waitForFirstFrame = (videoEl, timeout = 3000) => {
      return new Promise((resolve, reject) => {
        const start = Date.now();

        const done = () => {
          if (
            videoEl.readyState >= 2 &&
            videoEl.videoWidth > 0 &&
            videoEl.videoHeight > 0
          ) {
            resolve(true);
            return true;
          }
          return false;
        };

        const tick = () => {
          if (done()) return;
          if (Date.now() - start >= timeout) {
            reject(new Error("timeout"));
            return;
          }
          requestAnimationFrame(tick);
        };

        if (typeof videoEl.requestVideoFrameCallback === "function") {
          const id = videoEl.requestVideoFrameCallback(() => {
            if (!done()) {
              tick();
            }
          });

          setTimeout(() => {
            try {
              videoEl.cancelVideoFrameCallback?.(id);
            } catch {
              // Ignorar fallback de cancelación no soportado.
            }
          }, timeout);
        }

        tick();
      });
    };

    // Cierra el stream activo y limpia el video antes de reintentar.
    const stopCurrentStream = () => {
      if (streamRef.current) {
        streamRef.current.getTracks().forEach((t) => t.stop());
        streamRef.current = null;
      }
      if (videoRef.current) {
        videoRef.current.srcObject = null;
      }
    };

    // Intenta varias configuraciones de cámara para maximizar compatibilidad.
    const initCamera = async () => {
      const videoEl = videoRef.current;
      if (!videoEl) return;

      // Safari/iOS necesita esta combinación para no abrir fullscreen ni dejar negro.
      videoEl.setAttribute("playsinline", "true");
      videoEl.setAttribute("webkit-playsinline", "true");

      const cameraAttempts = [
        { video: { facingMode: { exact: "environment" } }, audio: false },
        {
          video: {
            facingMode: { ideal: "environment" },
            width: { ideal: 1280 },
            height: { ideal: 720 },
          },
          audio: false,
        },
        { video: true, audio: false },
        { video: { facingMode: "user" }, audio: false },
      ];

      let lastErr = null;

      // Se prueban constraints de más específicos a más genéricos.
      for (const constraints of cameraAttempts) {
        try {
          const stream = await navigator.mediaDevices.getUserMedia(constraints);

          if (!mounted) {
            stream.getTracks().forEach((t) => t.stop());
            return;
          }

          stopCurrentStream();
          streamRef.current = stream;
          videoEl.srcObject = stream;

          await videoEl.play();
          await waitForFirstFrame(videoEl);

          if (!mounted) {
            stopCurrentStream();
            return;
          }

          setError(null);
          setReady(true);
          return;
        } catch (err) {
          // Guarda último error para reportar un mensaje útil al usuario.
          lastErr = err;
          stopCurrentStream();
        }
      }

      if (
        lastErr?.name === "NotAllowedError" ||
        lastErr?.name === "PermissionDeniedError"
      ) {
        setError(
          "Permiso denegado. Permite el acceso a la cámara en la barra de dirección del navegador.",
        );
      } else if (
        lastErr?.name === "NotFoundError" ||
        lastErr?.name === "DevicesNotFoundError"
      ) {
        setError("No se encontró ninguna cámara en este dispositivo.");
      } else {
        setError(
          "No se pudo iniciar la vista previa de la cámara. Prueba a cerrar otras apps que usen la cámara e inténtalo de nuevo.",
        );
      }
    };

    initCamera();

    // Limpieza al cerrar modal: corta cámara y suelta recursos del navegador.
    return () => {
      mounted = false;
      setReady(false);

      if (videoNode) {
        videoNode.srcObject = null;
      }

      if (streamRef.current) {
        streamRef.current.getTracks().forEach((t) => t.stop());
      }
    };
  }, []);

  // Captura el frame actual del video, lo convierte a Blob y lo devuelve como File.
  const handleShoot = useCallback(() => {
    const video = videoRef.current;
    const canvas = canvasRef.current;
    if (!video || !canvas) return;
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    canvas.getContext("2d").drawImage(video, 0, 0);
    canvas.toBlob(
      (blob) => {
        const file = new File([blob], `evidencia_${Date.now()}.jpg`, {
          type: "image/jpeg",
          lastModified: Date.now(),
        });
        entregar(file);
      },
      "image/jpeg",
      0.92,
    );
  }, [entregar]);

  // Fallback de carga manual cuando la cámara no puede abrirse.
  const handleFileChange = (e) => {
    const file = e.target.files[0];
    // Archivo elegido (galería, disco): su lastModified no es la hora de la foto
    if (file) entregar(file, { desdeCamara: false });
    // Para poder elegir otro (o el mismo) archivo a continuación
    e.target.value = "";
  };

  return (
    <div className="fixed inset-0 z-50 flex overflow-y-auto bg-black/80 p-4">
      <div
        ref={dialogoRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="camara-titulo"
        tabIndex={-1}
        onKeyDown={teclado}
        className="m-auto w-full max-w-lg bg-black rounded-2xl overflow-hidden shadow-2xl focus:outline-hidden"
      >
        {/* Cabecera */}
        <div className="flex items-center justify-between px-4 py-3 bg-slate-900">
          <h2 id="camara-titulo" className="text-sm font-semibold text-white">Cámara</h2>
          <button
            type="button"
            onClick={onClose}
            aria-label="Cerrar cámara"
            className="min-w-11 min-h-11 -my-2 -mr-2 rounded-lg text-slate-300 hover:text-white transition text-lg leading-none focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-white"
          >
            ✕
          </button>
        </div>

        {/* Visor */}
        <div className="relative bg-slate-950 aspect-video flex items-center justify-center">
          {error ? (
            <div className="flex flex-col items-center gap-4 px-8 text-center">
              <svg
                aria-hidden="true"
                className="w-10 h-10 text-slate-500"
                fill="none"
                viewBox="0 0 24 24"
                stroke="currentColor"
              >
                <path
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  strokeWidth={1.5}
                  d="M18.364 18.364A9 9 0 005.636 5.636m12.728 12.728A9 9 0 015.636 5.636m12.728 12.728L5.636 5.636"
                />
              </svg>
              <p className="text-slate-300 text-sm">{error}</p>
            </div>
          ) : (
            <video
              ref={videoRef}
              aria-label="Vista previa de la cámara"
              autoPlay
              playsInline
              muted
              className="w-full h-full object-cover"
            />
          )}
          {ready && (
            <div className="absolute inset-0 flex items-center justify-center pointer-events-none">
              <div className="w-3/4 h-3/4 border-2 border-white/30 rounded-lg" />
            </div>
          )}
        </div>
        <canvas ref={canvasRef} className="hidden" />

        {/* Acciones */}
        <div className="flex items-center justify-center gap-3 px-6 py-5 bg-slate-900">
          {error ? (
            <>
              {/* sr-only y no hidden: el selector sigue siendo alcanzable con el teclado */}
              <label className="inline-flex items-center min-h-11 px-5 rounded-lg bg-brand-700 hover:bg-brand-800 text-white text-sm font-semibold cursor-pointer transition focus-within:ring-2 focus-within:ring-white focus-within:ring-offset-2 focus-within:ring-offset-slate-900">
                Seleccionar archivo
                <input
                  type="file"
                  accept="image/*"
                  className="sr-only"
                  onChange={handleFileChange}
                />
              </label>
              {hechas === 0 && (
                <button
                  type="button"
                  onClick={onClose}
                  className="min-h-11 px-5 rounded-lg bg-slate-700 hover:bg-slate-600 text-white text-sm font-semibold transition focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-white focus-visible:ring-offset-2 focus-visible:ring-offset-slate-900"
                >
                  Cancelar
                </button>
              )}
            </>
          ) : (
            <button
              type="button"
              onClick={handleShoot}
              disabled={!ready}
              aria-label={ready ? "Hacer foto" : "Hacer foto (preparando la cámara…)"}
              className="w-16 h-16 rounded-full bg-white border-4 border-slate-400 hover:border-brand-200 disabled:opacity-40 transition shadow-lg active:scale-95 focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-white focus-visible:ring-offset-2 focus-visible:ring-offset-slate-900"
            />
          )}
        </div>
        <div className="flex items-center justify-between gap-3 px-6 pb-5 bg-slate-900">
          <div className="flex flex-col gap-1">
            <p role="status" aria-live="polite" aria-atomic="true" className="text-sm text-slate-200">
              {hechas === 0 ? "" : hechas === 1 ? "1 foto hecha" : `${hechas} fotos hechas`}
            </p>
            <div role="alert" aria-atomic="true">
              {falloGuardado && (
                <p className="text-sm font-semibold text-red-300">
                  La última foto no se ha guardado. Inténtalo de nuevo.
                </p>
              )}
            </div>
          </div>
          {hechas > 0 && (
            <button
              type="button"
              onClick={onClose}
              className="min-h-11 px-5 rounded-lg bg-emerald-700 hover:bg-emerald-800 text-white text-sm font-semibold transition focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-white focus-visible:ring-offset-2 focus-visible:ring-offset-slate-900"
            >
              Hecho, cerrar la cámara
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

// Avisos del flujo: las regiones viven siempre montadas para que los lectores de
// pantalla anuncien cada cambio (un role=status recién insertado se anuncia mal)
function AvisoEstado({ status }) {
  const clase = (tipo) =>
    `rounded-xl px-3 py-2 text-sm font-medium ${
      tipo === "success"
        ? "bg-emerald-50 text-emerald-800 border border-emerald-200"
        : tipo === "error"
          ? "bg-red-50 text-red-800 border border-red-200"
          : "bg-brand-50 text-brand-800 border border-brand-200"
    }`;
  return (
    // Vacías no dejan hueco en la barra (el margen anula la separación entre botones)
    <div className="not-has-[p]:-mb-2">
      <div role="status" aria-live="polite" aria-atomic="true">
        {status && status.type !== "error" && <p key={status.number} className={clase(status.type)}>{status.text}</p>}
      </div>
      <div role="alert" aria-atomic="true">
        {status?.type === "error" && <p key={status.number} className={clase("error")}>{status.text}</p>}
      </div>
    </div>
  );
}

// ── Formulario principal ───────────────────────────────────────────────────
// onFotoGuardada: la página pide al subidor que suba la foto recién guardada en la cola
// onCompleted: el servidor ya ha cerrado la inspección
export default function InspectionForm({ inspectionId, recarga = 0, onFotoGuardada, onCompleted }) {
  // Estado del flujo en 2 pasos: elegir estancia y registrar evidencia.
  const [step, setStep] = useState(1);
  const [estanciaElegida, setRoom] = useState("");
  const [description, setDescription] = useState("");
  // Se quitaron invisibles al escribir o pegar: el operario no los ve, se le avisa
  const [descripcionLimpiada, setDescripcionLimpiada] = useState(false);
  // Por qué no se puede hacer la foto con esta descripción: va junto al campo
  const [errorDescripcion, setErrorDescripcion] = useState(null);
  const campoDescripcion = useRef(null);
  // Mismo recuento que el servidor
  const largoDescripcion = longitudDescripcion(description);
  const sobranDescripcion = largoDescripcion - DESCRIPCION_MAX;
  const [status, putStatus] = useState(null);
  // Cada aviso lleva su número: uno igual al anterior también se vuelve a anunciar
  const statusNumber = useRef(0);
  const setStatus = (next) => {
    statusNumber.current += 1;
    putStatus(next && { ...next, number: statusNumber.current });
  };
  const [cameraOpen, setCameraOpen] = useState(false);
  // La cámara abierta ya dice cómo ha ido cada foto: estos esperan a que se cierre
  const setPhotoStatus = (next) => setStatus({ ...next, fromPhoto: true });
  // Input oculto para abrir cámara nativa en móvil.
  const fileInputRef = useRef(null);
  // Checklist de la inspección (#19): null mientras carga; sin checklist, el flujo de siempre
  const [checklist, setChecklist] = useState(null);
  // Punto al que irá la próxima foto (la cámara se abre fuera de este render)
  const puntoFoto = useRef(null);
  // Destino de las fotos de la cámara del ordenador mientras está abierta
  const [destinoModal, setDestinoModal] = useState(null);
  // Fotos de este móvil con su estado en la cola, para las tiras de miniaturas
  const { fotos: fotosLocales, anadir: anadirFoto, errorLectura: errorFotos } = useFotosLocales(inspectionId, recarga);
  // Fotos del daño en curso de «Otras fotos» (ráfaga) y de toda la visita (avisos)
  const [fotosDelDano, setFotosDelDano] = useState(0);
  const guardadas = useRef(0);
  // Tras terminar un daño, el foco vuelve al selector de estancia (el botón desaparece)
  const selectorEstancia = useRef(null);
  const idEstancia = useId();
  const enfocarEstancia = useRef(false);
  // Al registrar un daño también desaparece el botón pulsado: el foco va al título
  const damageTitle = useRef(null);
  // Estancia del checklist abierta: mientras lo está, en pantalla solo va ella
  const [checklistRoomId, setChecklistRoomId] = useState(null);
  useEffect(() => {
    if (step === 2) damageTitle.current?.focus();
    if (step === 1 && enfocarEstancia.current) {
      enfocarEstancia.current = false;
      selectorEstancia.current?.focus();
    }
  }, [step]);

  // ok | movil (copia guardada en el móvil) | error (no se pudo leer)
  const [cargaChecklist, setCargaChecklist] = useState("cargando");
  const [reintentos, setReintentos] = useState(0);
  // Por punto, la última marca hecha: una respuesta o un rechazo tardío de una anterior no la pisa
  const secuencia = useRef({});
  // Por punto, lo enviado que aún no ha contestado el servidor: { count, changes, previous }
  const inFlight = useRef(new Map());

  useEffect(() => {
    let vigente = true;
    const conMarcasPendientes = (datos) =>
      getMarcasPendientes(inspectionId)
        .catch(() => [])
        .then((marcas) => superponerMarcas(datos, marcas));
    obtenerChecklist(inspectionId)
      .then((datos) => {
        guardarChecklistCache(inspectionId, datos).catch((e) =>
          console.warn("No se pudo guardar el checklist en el móvil", e),
        );
        return conMarcasPendientes(datos).then((d) => {
          if (!vigente) return;
          setChecklist(d);
          setCargaChecklist("ok");
        });
      })
      .catch((error) => {
        // Sin red o con el servidor caído: la copia de este móvil. Otro error (403, 404…) no
        const sinServidor = !error?.response || error.response.status >= 500;
        const guardado = sinServidor ? leerChecklistCache(inspectionId).catch(() => null) : Promise.resolve(null);
        return guardado
          .then((datos) => (datos ? conMarcasPendientes(datos) : null))
          .then((d) => {
            if (!vigente) return;
            if (d) {
              setChecklist(d);
              setCargaChecklist("movil");
            } else {
              console.error("No se pudo cargar el checklist de la inspección", error);
              setChecklist({ tiene_checklist: false });
              setCargaChecklist("error");
            }
          });
      });
    return () => {
      vigente = false;
    };
  }, [inspectionId, recarga, reintentos]);

  // Fotos de cada punto que aún no están en sus evidencias del servidor (cuentan para las
  // faltas): las de la cola menos las rechazadas, y las ya subidas hasta que el checklist
  // recargado las traiga. Se deriva de la tira: un solo origen, sin carreras.
  const fotosPendientes = useMemo(() => {
    const enServidor = new Map();
    for (const e of checklist?.estancias || []) {
      for (const p of e.puntos) enServidor.set(p.id, new Set(p.evidencias || []));
    }
    const porPunto = {};
    for (const f of fotosLocales) {
      if (f.punto == null || f.estado === "rechazada") continue;
      if (f.estado === "subida" && enServidor.get(f.punto)?.has(f.servidorId)) continue;
      porPunto[f.punto] = (porPunto[f.punto] || 0) + 1;
    }
    return porPunto;
  }, [fotosLocales, checklist]);

  const actualizarPunto = (puntoId, cambios) =>
    setChecklist((actual) =>
      actual && {
        ...actual,
        estancias: actual.estancias.map((e) => ({
          ...e,
          puntos: e.puntos.map((p) => (p.id === puntoId ? { ...p, ...cambios } : p)),
        })),
      },
    );

  // Marca optimista: se ve al momento; sin red queda en el móvil y se sube después
  const marcar = (punto, cambios) => trackWork(sendMark(punto, cambios));

  // El servidor descarta una marca si ya tiene otra posterior del mismo punto. Si dos se
  // cruzan por el camino (la nota y, al momento, el resultado) se perdería la primera: por
  // eso la siguiente lleva también lo que sigue en camino
  const sendMark = async (punto, own) => {
    const id = punto.id;
    const flight = inFlight.current.get(id) || { count: 0, changes: {}, previous: {} };
    const cambios = { ...flight.changes, ...own };
    const mia = (secuencia.current[id] || 0) + 1;
    secuencia.current[id] = mia;
    const esLaUltima = () => secuencia.current[id] === mia;
    // A qué volver si se rechaza: lo que ya iba en camino tampoco estaba guardado
    flight.previous = {
      ...Object.fromEntries(Object.keys(own).map((k) => [k, k === "nota" ? punto.nota || "" : (punto[k] ?? null)])),
      ...flight.previous,
    };
    flight.changes = cambios;
    flight.count += 1;
    inFlight.current.set(id, flight);
    const nuevo = { resultado: punto.resultado ?? null, nota: punto.nota || "", ...cambios };
    const ahora = new Date().toISOString();
    actualizarPunto(id, cambios);

    let respuesta;
    try {
      try {
        respuesta = await marcarPunto(inspectionId, id, { ...cambios, marcado_en_dispositivo: ahora });
        // Guardado: un rechazo posterior ya no lo deshace
        flight.previous = { ...flight.previous, ...cambios };
      } finally {
        flight.count -= 1;
        if (flight.count === 0) inFlight.current.delete(id);
      }
    } catch (error) {
      if (esRechazoDefinitivo(error)) {
        if (esLaUltima()) actualizarPunto(id, flight.previous);
        setStatus({ type: "error", text: `No se ha guardado la marca: ${motivoDelRechazo(error, "la marca")}` });
        return;
      }
      try {
        await guardarMarcaOffline({ inspectionId, puntoId: id, ...nuevo, marcadoEnDispositivo: ahora });
        setStatus({
          type: "info",
          text: error?.response
            ? "No se pudo contactar con el servidor: la marca se ha guardado en el móvil y se subirá después."
            : "Sin conexión: la marca se ha guardado en el móvil y se subirá después.",
        });
      } catch (e) {
        console.error("No se pudo guardar la marca en el móvil", e);
        if (esLaUltima()) actualizarPunto(id, flight.previous);
        setStatus({
          type: "error",
          // Reintentar no lo arregla: hay otra marca pendiente de otro usuario en el punto
          text:
            e instanceof MarcaDeOtroUsuarioError
              ? `No se ha guardado la marca: ${e.message} Se subirá cuando ese usuario vuelva a entrar.`
              : "No se ha podido guardar la marca. Inténtalo de nuevo.",
        });
      }
      return;
    }

    // Guardada en el servidor: una marca anterior del mismo punto pendiente en el móvil sobra
    trackWork(quitarMarcaOffline(inspectionId, id, ahora)).catch((e) =>
      console.warn("No se pudo quitar la marca pendiente del móvil", e),
    );
    if (respuesta?.punto && esLaUltima()) {
      const { resultado, nota, evidencias } = respuesta.punto;
      actualizarPunto(id, { resultado, nota, evidencias });
    }
    if (respuesta?.aplicado === false) {
      setStatus({ type: "info", text: "Este punto ya tenía una marca más reciente: se muestra la guardada." });
    }
  };

  // Detección heurística de móvil para elegir cámara nativa vs modal web.
  const isMobileDevice =
    typeof window !== "undefined" &&
    (navigator.userAgentData?.mobile ||
      /Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent) ||
      navigator.maxTouchPoints > 1);

  // Toda foto va a la cola del móvil (PWA, sesión 3): huella y miniatura (en un Web
  // Worker), guardar y pedir que se suba en segundo plano, de una en una. El operario no
  // espera a la red y puede hacer la siguiente al momento. Devuelve si se guardó.
  const processFile = (...args) => trackWork(savePhoto(...args));

  const savePhoto = async (file, destino = null, { desdeCamara = true } = {}) => {
    // Foto de un punto del checklist: su estancia manda
    const punto = destino;
    const room = punto ? punto.estancia : estanciaElegida;

    if (!room) {
      setStatus({
        type: "error",
        text: "Selecciona una estancia antes de adjuntar evidencia.",
      });
      return false;
    }
    // Lo mismo que rechazaría el servidor: mejor saberlo antes que con la foto en el móvil
    const motivo = punto ? null : motivoDescripcionNoValida(description);
    if (motivo) {
      setErrorDescripcion(motivo);
      setStatus(null);
      return false;
    }

    setPhotoStatus({ type: "loading", text: "Preparando la foto…" });
    // Solo esto decide si la foto está guardada: lo de después no puede decir lo
    // contrario (el operario la repetiría y saldría dos veces en el acta)
    let registro;
    let id;
    try {
      // Huella del original (lo que se sube y se sella) y miniatura solo para la interfaz
      const { hash, miniatura } = await procesarFoto(file);
      // Hora de la foto según el dispositivo (#29): lastModified la fija la cámara
      // al crear el archivo; el servidor la guarda como dato declarado, no certificado.
      const capturedAt = desdeCamara ? horaDeArchivo(file) : null;
      registro = {
        inspectionId,
        room,
        description: punto ? "" : description,
        punto: punto?.id ?? null,
        hash,
        file,
        capturedAt,
        miniatura,
        timestamp: new Date().toISOString(),
        synced: false,
      };
      id = await saveEvidenceOffline(registro);
    } catch (e) {
      console.error("No se pudo guardar la foto en el móvil", e);
      setPhotoStatus({
        type: "error",
        text: "No se ha podido guardar la foto en el móvil. Inténtalo de nuevo.",
      });
      return false;
    }

    guardadas.current += 1;
    if (!punto) setFotosDelDano((n) => n + 1);
    try {
      anadirFoto({ ...registro, id });
    } catch (e) {
      console.error("No se pudo añadir la foto a la tira", e);
    }
    setPhotoStatus({
      type: "info",
      text: navigator.onLine
        ? `Foto guardada (${guardadas.current} en esta visita): se sube en segundo plano. Aparecerá en el acta cuando se suba.`
        : `Foto guardada (${guardadas.current} en esta visita). Sin conexión: la foto queda en el móvil y se subirá cuando vuelva la red.`,
    });
    try {
      onFotoGuardada?.();
    } catch (e) {
      console.error("No se pudo pedir la subida de la foto", e);
    }
    return true;
  };

  // Fin del daño en curso de «Otras fotos»: vuelve a elegir estancia
  const terminarDano = () => {
    if (fotosDelDano === 0) setStatus(null);
    else {
      setStatus({
        type: "info",
        text: `Daño en ${estanciaElegida} terminado: ${fotosDelDano === 1 ? "1 foto" : `${fotosDelDano} fotos`}. Elige otra estancia.`,
      });
    }
    enfocarEstancia.current = true;
    setStep(1);
    setRoom("");
    setDescription("");
    setDescripcionLimpiada(false);
    setErrorDescripcion(null);
    setFotosDelDano(0);
  };

  // En móvil abre la captura nativa; en desktop abre modal con preview en vivo.
  const fotoDePunto = (punto, estancia) => abrirCaptura({ id: punto.id, estancia });

  // Desde «Otras fotos»: sin punto
  // La descripción se comprueba antes de abrir la cámara: así no se pierde una foto hecha
  const openCamera = () => {
    const motivo = motivoDescripcionNoValida(description);
    if (motivo) {
      // El foco al campo lee el error (aria-describedby), también si se repite el mismo
      setErrorDescripcion(motivo);
      setStatus(null);
      campoDescripcion.current?.focus();
      return;
    }
    abrirCaptura(null);
  };

  // El destino de la foto viaja hasta processFile (la cámara se abre fuera de este render)
  const abrirCaptura = (destino) => {
    puntoFoto.current = destino;
    if (isMobileDevice && fileInputRef.current) {
      fileInputRef.current.click();
      return;
    }

    setDestinoModal(destino);
    setCameraOpen(true);
  };

  // Recibe la imagen tomada por la cámara nativa y reinicia el input.
  const handleNativeCapture = (e) => {
    const file = e.target.files?.[0];
    if (file) {
      processFile(file, puntoFoto.current);
    }

    e.target.value = "";
  };

  // Solo permite finalizar si no quedan evidencias offline pendientes de sincronizar.
  const handleComplete = async () => {
    if (cargaChecklist === "error") {
      setStatus({ type: "error", text: "No se ha podido cargar el checklist: pulsa «Reintentar» antes de finalizar." });
      return;
    }
    // Una marca sin respuesta podría llegar con la inspección ya cerrada y perderse
    if (inFlight.current.size > 0) {
      setStatus({ type: "error", text: "Todavía se está guardando una marca del checklist. Espera un momento y vuelve a finalizar." });
      return;
    }
    let pending;
    let marcas;
    try {
      [pending, marcas] = await Promise.all([
        getPendingEvidencesByInspection(inspectionId),
        getMarcasPendientes(inspectionId),
      ]);
    } catch (e) {
      console.error("No se pudo leer lo guardado en el móvil", e);
      setStatus({ type: "error", text: "No se ha podido comprobar lo guardado en el móvil. Inténtalo de nuevo." });
      return;
    }
    if (pending.length > 0 || marcas.length > 0) {
      setStatus({
        type: "error",
        text: "Tienes fotos o marcas del checklist pendientes de sincronizar en este móvil. No finalices la inspección hasta que se suban para que aparezcan en el PDF.",
      });
      return;
    }

    // El servidor decide (409), pero así el operario lo sabe sin esperar a la red
    const faltas = faltasLocales(checklist, fotosPendientes);
    if (faltas.length > 0) {
      setStatus({ type: "error", text: `Faltan puntos del checklist: ${textoFaltas(faltas)}.` });
      return;
    }

    // «Finalizar» está donde un momento antes había otro botón: un doble toque no puede cerrarla
    if (!window.confirm("¿Finalizar la inspección? Después no podrás añadir más fotos ni cambiar el checklist.")) {
      setStatus(null);
      return;
    }

    setStatus({ type: "loading", text: "Finalizando inspección…" });
    try {
      await api.patch(`/inspecciones/${inspectionId}/`, {
        estado: "COMPLETADA",
      });
    } catch (error) {
      const faltasServidor = error?.response?.status === 409 ? error.response.data?.faltas : null;
      setStatus({
        type: "error",
        text: Array.isArray(faltasServidor)
          ? `Faltan puntos del checklist: ${textoFaltas(faltasServidor)}.`
          : esRechazoDefinitivo(error)
            ? `No se ha podido finalizar: ${motivoDelRechazo(error, "la petición")}`
            : "Error al finalizar la inspección. Inténtalo de nuevo.",
      });
      return;
    }
    onCompleted?.();
  };

  const hasChecklist = Boolean(checklist?.tiene_checklist);
  const inChecklistRoom =
    hasChecklist && step === 1 && checklist.estancias.some((e) => e.id === checklistRoomId);
  // El aviso era de lo que se deja: en la barra fija seguiría ocupando sitio
  const changeChecklistRoom = (id) => {
    setStatus(null);
    setChecklistRoomId(id);
  };
  const registerDamage = (
    <Button
      variant={hasChecklist ? "secondary" : "primary"}
      size={hasChecklist ? "md" : "lg"}
      key="register"
      onClick={() => {
        setStatus(null);
        setStep(2);
      }}
      disabled={!estanciaElegida}
    >
      Registrar daño en {estanciaElegida || "esta sala"}
    </Button>
  );

  return (
    <>
      {/* Input oculto usado para invocar la cámara nativa del dispositivo. */}
      <input
        ref={fileInputRef}
        type="file"
        accept="image/*"
        capture="environment"
        className="hidden"
        onChange={handleNativeCapture}
      />

      {/* Modal de cámara web (solo desktop/no-móvil). */}
      {cameraOpen && (
        <CameraModal
          onCapture={(file, opciones) => processFile(file, destinoModal, opciones)}
          onClose={() => {
            puntoFoto.current = null;
            setDestinoModal(null);
            setCameraOpen(false);
          }}
        />
      )}

      {cargaChecklist === "error" && (
        <div role="alert" className="mb-6 rounded-xl border border-red-200 bg-red-50 p-4 text-[15px] text-red-800">
          <p>
            No se ha podido cargar el checklist de esta inspección. Si tiene checklist, no podrás finalizarla hasta
            cargarlo.
          </p>
          <Button variant="danger" onClick={() => setReintentos((n) => n + 1)} className="mt-3">
            Reintentar
          </Button>
        </div>
      )}

      {errorFotos && (
        <p role="alert" className="mb-4 text-[15px] text-red-700">
          No se pudieron leer las fotos guardadas en este móvil: puede que la tira no las muestre todas.
        </p>
      )}

      {/* Una tarea cada vez: al registrar un daño, el checklist se aparta */}
      {hasChecklist && step === 1 && (
        <div className="mb-6">
          {cargaChecklist === "movil" && (
            <p className="mb-3 text-sm text-slate-600">Sin conexión: es el checklist guardado en este móvil.</p>
          )}
          <ChecklistFlow
            checklist={checklist}
            fotosPendientes={fotosPendientes}
            fotosLocales={fotosLocales}
            onMarcar={marcar}
            onFoto={fotoDePunto}
            roomId={checklistRoomId}
            onRoomChange={changeChecklistRoom}
          />
        </div>
      )}

      {!inChecklistRoom && (
        <section
          aria-labelledby={step === 2 ? "damage-title" : hasChecklist ? "otras-fotos-titulo" : undefined}
          className="mb-6 flex flex-col gap-4"
        >
          {/* Paso 1: elegir la estancia del daño. */}
          {step === 1 && (
            <>
              {hasChecklist && (
                <h2 id="otras-fotos-titulo" className="text-lg font-bold text-slate-900">
                  Otras fotos
                </h2>
              )}
              <div>
                <label htmlFor={idEstancia} className="mb-1.5 block text-[15px] font-semibold text-slate-900">
                  Estancia a inspeccionar
                </label>
                <select
                  ref={selectorEstancia}
                  id={idEstancia}
                  value={estanciaElegida}
                  onChange={(e) => setRoom(e.target.value)}
                  className="min-h-13 w-full rounded-xl border border-slate-500 bg-white px-3 text-base text-slate-900 focus:outline-hidden focus:ring-2 focus:ring-brand-600"
                >
                  <option value="">Selecciona una estancia…</option>
                  {ROOMS.map((r) => (
                    <option key={r} value={r}>
                      {r}
                    </option>
                  ))}
                </select>
              </div>
              {/* Con checklist, la acción principal es el checklist: esta va con su selector */}
              {hasChecklist && registerDamage}
            </>
          )}

          {/* Paso 2: describir el daño; la cámara está en la barra de acciones. */}
          {step === 2 && (
            <>
              <h2
                id="damage-title"
                ref={damageTitle}
                tabIndex={-1}
                className="text-2xl font-bold tracking-tight text-slate-900 focus:outline-hidden"
              >
                Daño en {estanciaElegida}
              </h2>
              <div>
                <label htmlFor="descripcion-dano" className="mb-1.5 block text-[15px] font-semibold text-slate-900">
                  Descripción del daño<span className="sr-only"> en {estanciaElegida}</span>
                </label>
                <textarea
                  id="descripcion-dano"
                  ref={campoDescripcion}
                  value={description}
                  aria-invalid={errorDescripcion || sobranDescripcion > 0 ? "true" : undefined}
                  aria-describedby={[
                    errorDescripcion && "descripcion-error",
                    "contador-descripcion",
                    descripcionLimpiada && "descripcion-limpiada",
                  ]
                    .filter(Boolean)
                    .join(" ")}
                  onChange={(e) => {
                    // Sin maxLength: cuenta un emoji como dos; el tope lo mira motivoDescripcionNoValida
                    const texto = limpiarDescripcion(e.target.value);
                    if (texto !== e.target.value) setDescripcionLimpiada(true);
                    setDescription(texto);
                    // El error sigue al texto: corregido, se va
                    if (errorDescripcion) setErrorDescripcion(motivoDescripcionNoValida(texto));
                  }}
                  placeholder="Ej: Arañazo profundo en la puerta del armario…"
                  className="block h-28 w-full resize-none rounded-xl border border-slate-500 bg-white px-3 py-3 text-base text-slate-900 placeholder:text-slate-500 focus:outline-hidden focus:ring-2 focus:ring-brand-600"
                />
                {/* Siempre montado: el error se anuncia al aparecer */}
                <p id="descripcion-error" role="alert" className="mt-1 text-sm font-medium text-red-700">
                  {errorDescripcion}
                </p>
                <p
                  id="contador-descripcion"
                  className={`mt-1 text-right text-sm ${sobranDescripcion > 0 ? "font-semibold text-red-700" : "text-slate-600"}`}
                >
                  {largoDescripcion} de {DESCRIPCION_MAX} caracteres
                  {sobranDescripcion > 0 &&
                    `: ${sobranDescripcion === 1 ? "sobra 1" : `sobran ${sobranDescripcion}`}`}
                </p>
                {/* Región de estado siempre montada: el aviso se anuncia al aparecer */}
                <div role="status">
                  {descripcionLimpiada && (
                    <p id="descripcion-limpiada" className="mt-1 text-sm text-slate-700">
                      Se han quitado caracteres invisibles que el servidor no acepta.
                    </p>
                  )}
                </div>
              </div>
            </>
          )}

          <TiraFotos
            etiqueta="Otras fotos hechas en este móvil"
            fotos={fotosLocales.filter((f) => f.punto == null)}
          />
        </section>
      )}

      <ActionBar>
        {/* Los avisos van en la barra: se ven aunque el checklist sea largo */}
        <AvisoEstado status={cameraOpen && status?.fromPhoto ? null : status} />
        {inChecklistRoom ? (
          <Button variant="secondary" size="lg" key="rooms" onClick={() => changeChecklistRoom(null)}>
            Volver a estancias
          </Button>
        ) : step === 2 ? (
          <>
            <Button key="camera" size="lg" onClick={openCamera}>
              <Icon name="camera" className="size-6" />
              {fotosDelDano > 0 ? "Hacer otra foto" : "Abrir cámara"}
            </Button>
            <Button key="end-damage" variant="neutral" onClick={terminarDano}>
              {fotosDelDano > 0
                ? `Hecho: terminar con este daño (${fotosDelDano === 1 ? "1 foto" : `${fotosDelDano} fotos`})`
                : "Elegir otra estancia"}
            </Button>
          </>
        ) : (
          <>
            {!hasChecklist && registerDamage}
            {/* Con `key` propias: React no convierte en este el botón que se acaba de pulsar */}
            <Button
              key="complete"
              variant="neutral"
              size={hasChecklist ? "lg" : "md"}
              onClick={handleComplete}
              disabled={cargaChecklist === "cargando"}
            >
              Finalizar inspección
            </Button>
          </>
        )}
      </ActionBar>
    </>
  );
}
