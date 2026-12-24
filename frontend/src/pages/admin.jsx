import { useCallback, useEffect, useRef, useState } from "react";
import api, { salir } from "../services/api";
import IntegracionesPanel from "../components/integraciones/IntegracionesPanel";
import BrandPanel from "../components/BrandPanel";
import PlantillasPanel from "../components/checklists/PlantillasPanel";
import { aplicarChecklist, listarPlantillas } from "../services/checklists";
import { motivoDelRechazo } from "../services/erroresSubida";
import { CampoFormulario, ErrorGeneral } from "../components/CampoFormulario";
import EmptyValue from "../components/EmptyValue";
import ScrollArea from "../components/ScrollArea";
import { useErroresFormulario } from "../hooks/useErroresFormulario";
import { erroresDelServidor, validarOperario, validarPropiedad } from "../services/validacionFormularios";
import { useTituloPagina } from "../hooks/useTituloPagina";

// Texto para un rechazo de la API: el motivo si es un 4xx; si no (5xx, sin red), genérico
const errorDeAccion = (prefijo, err) => {
  const status = err?.response?.status;
  return status && status < 500
    ? `${prefijo}: ${motivoDelRechazo(err, "la acción")}`
    : `${prefijo}. Inténtalo de nuevo.`;
};

// Catálogo de estilos/etiquetas para pintar el estado de cada inspección en tabla.
const ESTADO = {
  COMPLETADA: {
    label: "Completada",
    cls: "bg-emerald-50 text-emerald-700 ring-emerald-200",
  },
  EN_PROGRESO: {
    label: "En curso",
    cls: "bg-amber-50  text-amber-700  ring-amber-200",
  },
  PENDIENTE: {
    label: "Pendiente",
    cls: "bg-slate-100 text-slate-600  ring-slate-200",
  },
};

// Descargas de una inspección completada: endpoint, nombre por defecto y texto del error.
const DESCARGAS = {
  pdf: {
    ruta: "claim-report",
    nombre: (id) => `Reclamacion_CheckIt_${id}.pdf`,
    error: "el informe",
  },
  paquete: {
    ruta: "paquete-probatorio",
    nombre: (id) => `CheckIt_Expediente_${id}.zip`,
    error: "el paquete probatorio",
  },
};

// Espera a que el PDF que se está generando esté listo (claim-report-status).
// Devuelve "LISTO", "ERROR" o null si se agota el tiempo. Si se aborta `signal`
// (se sale del panel), lanza y corta la petición en curso.
const ESPERA_PDF_INTERVALO_MS = 3000;
const ESPERA_PDF_INTENTOS = 20;
const ESPERA_PDF_FALLOS_SEGUIDOS = 2;

function pausa(ms, signal) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(resolve, ms);
    signal.addEventListener(
      "abort",
      () => {
        clearTimeout(timer);
        reject(signal.reason);
      },
      { once: true },
    );
  });
}

async function esperarPdf(id, signal) {
  let fallos = 0;
  for (let i = 0; i < ESPERA_PDF_INTENTOS; i++) {
    await pausa(ESPERA_PDF_INTERVALO_MS, signal);
    try {
      const { data } = await api.get(`/inspecciones/${id}/claim-report-status/`, { signal });
      fallos = 0;
      if (data.pdf_listo) return "LISTO";
      if (data.estado === "ERROR") return "ERROR";
    } catch (err) {
      // Un fallo de red suelto no corta la espera; varios seguidos, sí
      if (signal.aborted || ++fallos > ESPERA_PDF_FALLOS_SEGUIDOS) throw err;
    }
  }
  return null;
}

// Valores iniciales para resetear formularios sin repetir objetos literales.
const FORM_EMPTY = { propiedad: "", operario: "" };
const PROP_EMPTY = {
  nombre: "",
  direccion: "",
  descripcion: "",
  external_id: "",
  // "" = la plantilla por defecto del cliente (se manda null)
  plantilla_checklist: "",
};
const OP_EMPTY = {
  username: "",
  email: "",
  first_name: "",
  last_name: "",
  password: "",
};

// Módulos del panel: la pestaña de navegación y el título de la página
const PESTANAS = [
  { id: "inspecciones", label: "Inspecciones" },
  { id: "propiedades", label: "Propiedades" },
  { id: "operarios", label: "Operarios" },
  { id: "checklists", label: "Checklists" },
  { id: "marca", label: "Marca" },
  { id: "integraciones", label: "Integraciones" },
];

export default function AdminPage() {
  // Tab activa del panel de administración.
  const [tab, setTab] = useState("inspecciones");
  useTituloPagina(PESTANAS.find((t) => t.id === tab).label);
  const botonesPestana = useRef([]);
  // Activación manual (WAI-ARIA): las flechas, Inicio y Fin solo mueven el foco; Intro o
  // Espacio (el clic del botón) abren. Abrir un módulo desmonta el anterior, y una flecha
  // pulsada sin querer perdería p. ej. el borrador de una plantilla.
  // null = el foco del Tab está en la pestaña activa
  const [indiceFoco, setIndiceFoco] = useState(null);
  const indiceActivo = PESTANAS.findIndex((t) => t.id === tab);
  const teclaEnPestana = (e, i) => {
    const n = PESTANAS.length;
    const destino = {
      ArrowRight: (i + 1) % n,
      ArrowLeft: (i - 1 + n) % n,
      Home: 0,
      End: n - 1,
    }[e.key];
    // Con modificadores son atajos del navegador (Alt+← = atrás, Ctrl+Fin…): no se tocan
    if (destino === undefined || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
    e.preventDefault();
    setIndiceFoco(destino);
    botonesPestana.current[destino]?.focus();
  };

  // ── Inspecciones ──────────────────────────────────────────────────────────
  const [inspections, setInspections] = useState([]);
  const [propiedades, setPropiedades] = useState([]);
  const [operarios, setOperarios] = useState([]);
  // Plantillas de checklist (#19): para elegir en la propiedad y aplicar a inspecciones
  const [plantillas, setPlantillas] = useState([]);
  // Sin plantillas cargadas, el selector de la propiedad mentiría («por defecto: ninguna»)
  const [plantillasError, setPlantillasError] = useState(false);
  const cargarPlantillas = useCallback(
    () =>
      listarPlantillas()
        .then((lista) => {
          setPlantillas(lista);
          setPlantillasError(false);
        })
        .catch((e) => {
          console.warn("No se pudieron cargar las plantillas de checklist", e);
          setPlantillasError(true);
        }),
    [],
  );
  const [error, setError] = useState(null);
  // Avisos de Propiedades y Operarios, aparte del de inspecciones (que decide su estado vacío)
  const [avisoProp, setAvisoProp] = useState(null);
  const [avisoOp, setAvisoOp] = useState(null);
  // Sin una respuesta no se sabe si hay o no: «Aún no tienes…» solo sale tras recibirla
  const [propLoaded, setPropLoaded] = useState(false);
  const [opLoaded, setOpLoaded] = useState(false);
  const [downloading, setDownloading] = useState(null);
  // Una descarga a la vez (el state llega tarde para frenar un doble clic) y su
  // AbortController, que corta la espera del PDF si se sale del panel
  const descargaEnCurso = useRef(null);
  useEffect(() => () => descargaEnCurso.current?.abort(), []);
  const [showForm, setShowForm] = useState(false);
  const [form, setForm] = useState(FORM_EMPTY);
  const [formError, setFormError] = useState(null);
  const [saving, setSaving] = useState(false);

  // ── Propiedades ───────────────────────────────────────────────────────────
  const [showPropForm, setShowPropForm] = useState(false);
  const [propForm, setPropForm] = useState(PROP_EMPTY);
  const {
    errores: propErrors,
    formRef: propFormRef,
    mostrarErrores: mostrarPropErrors,
    quitarError: quitarPropError,
    limpiarErrores: limpiarPropErrors,
  } = useErroresFormulario();
  const [propSaving, setPropSaving] = useState(false);
  const [editingProp, setEditingProp] = useState(null); // id si estamos editando

  // ── Operarios ─────────────────────────────────────────────────────────────
  const [showOpForm, setShowOpForm] = useState(false);
  const [opForm, setOpForm] = useState(OP_EMPTY);
  const {
    errores: opErrors,
    formRef: opFormRef,
    mostrarErrores: mostrarOpErrors,
    quitarError: quitarOpError,
    limpiarErrores: limpiarOpErrors,
  } = useErroresFormulario();
  const [opSaving, setOpSaving] = useState(false);

  // Recargas de las listas. Siempre capturan el fallo: con la sesión caducada (401) el
  // interceptor ya lleva a /login, y un rechazo suelto acabaría en Sentry como error.
  const cargarPropiedades = useCallback(
    () =>
      api
        .get("/propiedades/")
        .then((res) => {
          setPropiedades(res.data);
          setPropLoaded(true);
          setAvisoProp(null);
        })
        .catch(() => setAvisoProp("No se pudieron cargar las propiedades.")),
    [],
  );
  const cargarOperarios = useCallback(
    () =>
      api
        .get("/usuarios/operarios/")
        .then((res) => {
          setOperarios(res.data);
          setOpLoaded(true);
          setAvisoOp(null);
        })
        .catch(() => setAvisoOp("No se pudieron cargar los operarios.")),
    [],
  );

  // Carga inicial de todas las entidades necesarias para el dashboard.
  const loadAll = useCallback(() => {
    api
      .get("/inspecciones/")
      .then((res) => setInspections(res.data))
      .catch(() => setError("No se pudieron cargar las inspecciones."));
    cargarPropiedades();
    cargarOperarios();
    cargarPlantillas();
  }, [cargarPlantillas, cargarPropiedades, cargarOperarios]);

  const cargarInspecciones = () =>
    api
      .get("/inspecciones/")
      .then((res) => setInspections(res.data))
      .catch(() => setError("No se pudieron cargar las inspecciones."));

  // Copia la plantilla de su propiedad (o la por defecto) a una inspección abierta sin checklist
  const handleAplicarChecklist = async (id) => {
    setError(null);
    try {
      await aplicarChecklist(id);
      cargarInspecciones();
    } catch (err) {
      const status = err?.response?.status;
      setError(
        status && status < 500
          ? `No se pudo aplicar el checklist: ${motivoDelRechazo(err, "la acción")}`
          : "No se pudo aplicar el checklist. Inténtalo de nuevo.",
      );
    }
  };

  useEffect(() => {
    // Primera hidratación de datos al montar la pantalla.
    loadAll();
  }, [loadAll]);

  useEffect(() => {
    // Refresca automáticamente para ver estados/PDF nuevos sin recargar.
    const refreshInspections = () => {
      api
        .get("/inspecciones/")
        .then((res) => setInspections(res.data))
        .catch(() => {});
    };

    const intervalId = window.setInterval(refreshInspections, 15000);
    const onFocus = () => refreshInspections();
    const onVisibilityChange = () => {
      if (document.visibilityState === "visible") {
        refreshInspections();
      }
    };

    window.addEventListener("focus", onFocus);
    document.addEventListener("visibilitychange", onVisibilityChange);

    return () => {
      window.clearInterval(intervalId);
      window.removeEventListener("focus", onFocus);
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, []);

  // ── Handlers inspecciones ─────────────────────────────────────────────────
  // Extrae nombre de archivo desde Content-Disposition (incluyendo UTF-8).
  const getDownloadFilename = (headers, fallbackName) => {
    const contentDisposition =
      headers?.["content-disposition"] || headers?.["Content-Disposition"];

    if (!contentDisposition) return fallbackName;

    const utf8Match = contentDisposition.match(/filename\*=UTF-8''([^;]+)/i);
    if (utf8Match?.[1]) {
      try {
        return decodeURIComponent(utf8Match[1].replace(/"/g, "").trim());
      } catch {
        return utf8Match[1].replace(/"/g, "").trim();
      }
    }

    const basicMatch = contentDisposition.match(/filename="?([^";]+)"?/i);
    if (basicMatch?.[1]) {
      return basicMatch[1].trim();
    }

    return fallbackName;
  };

  // Solicita al backend el PDF firmado o el paquete probatorio y fuerza descarga en navegador.
  const handleDownload = async (id, tipo) => {
    if (descargaEnCurso.current) return;
    const control = new AbortController();
    descargaEnCurso.current = control;
    const descarga = DESCARGAS[tipo];
    setDownloading(`${tipo}-${id}`);
    try {
      const pedir = () =>
        api.get(`/inspecciones/${id}/${descarga.ruta}/`, {
          responseType: "blob",
          signal: control.signal,
        });
      let response = await pedir();
      // 202: el PDF aún se está generando y el cuerpo es JSON, no el fichero.
      // Esperamos a que esté listo y lo pedimos otra vez.
      if (response.status === 202) {
        const estado = await esperarPdf(id, control.signal);
        if (estado === "ERROR") {
          alert("No se pudo generar el PDF. Vuelve a intentarlo para reintentar la generación.");
          return;
        }
        if (estado === "LISTO") response = await pedir();
        if (estado !== "LISTO" || response.status === 202) {
          alert("El PDF sigue generándose. Vuelve a intentarlo en unos segundos.");
          return;
        }
      }
      const blob = response.data;
      const fallbackName = descarga.nombre(id);
      const filename = getDownloadFilename(response.headers, fallbackName);
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(url);
    } catch (err) {
      // Se salió del panel: nada que avisar
      if (control.signal.aborted) return;
      // Intenta leer el blob de error para mostrar mensaje útil del backend.
      let backendMessage = err.message;

      const blob = err.response?.data;
      if (blob instanceof Blob) {
        try {
          const text = await blob.text();
          const json = JSON.parse(text);
          backendMessage = json.error || json.detail || backendMessage;
        } catch {
          // Mantener mensaje por defecto si no es JSON.
        }
      }

      alert(`Error al descargar ${descarga.error}: ${backendMessage}`);
    } finally {
      descargaEnCurso.current = null;
      if (!control.signal.aborted) setDownloading(null);
    }
  };

  // Cierre de sesión: anula el refresh en el servidor, limpia tokens y va a /login.
  const handleLogout = salir;

  // Crea una inspección asignando propiedad + operario seleccionados.
  const handleSubmit = async (e) => {
    e.preventDefault();
    setFormError(null);
    if (!form.propiedad || !form.operario) {
      setFormError("Selecciona una propiedad y un operario.");
      // El foco va al primero que falta: si el error se repite, no se volvería a anunciar
      document.getElementById(form.propiedad ? "inspeccion-operario" : "inspeccion-propiedad")?.focus();
      return;
    }
    setSaving(true);
    try {
      await api.post("/inspecciones/", {
        propiedad: Number(form.propiedad),
        operario: Number(form.operario),
        estado: "PENDIENTE",
      });
      setForm(FORM_EMPTY);
      setShowForm(false);
      loadAll();
    } catch {
      setFormError("No se pudo crear la inspección. Inténtalo de nuevo.");
    } finally {
      setSaving(false);
    }
  };

  // ── Handlers propiedades ──────────────────────────────────────────────────
  // Abre formulario en modo alta y limpia estado previo.
  const openNewProp = () => {
    setEditingProp(null);
    setPropForm(PROP_EMPTY);
    limpiarPropErrors();
    setShowPropForm(true);
  };

  // Abre formulario en modo edición precargando datos de la propiedad.
  const openEditProp = (p) => {
    setEditingProp(p.id);
    setPropForm({
      nombre: p.nombre,
      direccion: p.direccion,
      descripcion: p.descripcion || "",
      external_id: p.external_id || "",
      plantilla_checklist: p.plantilla_checklist ?? "",
    });
    limpiarPropErrors();
    setShowPropForm(true);
  };

  // Alta/edición de propiedades según exista editingProp.
  const handlePropSubmit = async (e) => {
    e.preventDefault();
    const motivos = validarPropiedad(propForm);
    if (Object.keys(motivos).length) return mostrarPropErrors(motivos);
    limpiarPropErrors();
    setPropSaving(true);
    try {
      const datos = {
        ...propForm,
        plantilla_checklist: propForm.plantilla_checklist === "" ? null : Number(propForm.plantilla_checklist),
      };
      if (editingProp) {
        await api.put(`/propiedades/${editingProp}/`, datos);
      } else {
        await api.post("/propiedades/", datos);
      }
      setShowPropForm(false);
      setPropForm(PROP_EMPTY);
      setEditingProp(null);
      cargarPropiedades();
    } catch (err) {
      mostrarPropErrors(erroresDelServidor(err, Object.keys(PROP_EMPTY)));
    } finally {
      setPropSaving(false);
    }
  };

  // Elimina propiedad tras confirmación y recarga el listado.
  const handleDeleteProp = async (id) => {
    if (!window.confirm("¿Eliminar esta propiedad?")) return;
    setAvisoProp(null);
    try {
      await api.delete(`/propiedades/${id}/`);
    } catch (err) {
      setAvisoProp(errorDeAccion("No se pudo eliminar la propiedad", err));
      return;
    }
    cargarPropiedades();
  };

  // ── Handlers operarios ────────────────────────────────────────────────────
  // Crea un operario y refresca la tabla.
  const handleOpSubmit = async (e) => {
    e.preventDefault();
    const motivos = validarOperario(opForm);
    if (Object.keys(motivos).length) return mostrarOpErrors(motivos);
    limpiarOpErrors();
    setOpSaving(true);
    try {
      await api.post("/usuarios/operarios/", opForm);
      setShowOpForm(false);
      setOpForm(OP_EMPTY);
      cargarOperarios();
    } catch (err) {
      mostrarOpErrors(erroresDelServidor(err, Object.keys(OP_EMPTY)));
    } finally {
      setOpSaving(false);
    }
  };

  // Da de baja al operario tras confirmación (no se borra: su nombre sigue en sus inspecciones).
  const handleDeleteOp = async (id) => {
    if (
      !window.confirm(
        "¿Dar de baja a este operario? No podrá entrar, y su nombre se conserva en las inspecciones que hizo.",
      )
    )
      return;
    setAvisoOp(null);
    try {
      await api.delete(`/usuarios/operarios/${id}/`);
    } catch (err) {
      setAvisoOp(errorDeAccion("No se pudo dar de baja al operario", err));
      return;
    }
    cargarOperarios();
  };

  // Lo común de los campos de cada formulario: valor, cambio y error
  const campoProp = (nombre) => ({
    id: `prop-${nombre.replaceAll("_", "-")}`,
    value: propForm[nombre],
    error: propErrors[nombre],
    onChange: (e) => {
      setPropForm((f) => ({ ...f, [nombre]: e.target.value }));
      quitarPropError(nombre);
    },
  });
  const campoOp = (nombre) => ({
    id: `op-${nombre.replaceAll("_", "-")}`,
    value: opForm[nombre],
    error: opErrors[nombre],
    onChange: (e) => {
      setOpForm((f) => ({ ...f, [nombre]: e.target.value }));
      quitarOpError(nombre);
    },
  });

  // ── Render ─────────────────────────────────────────────────────────────────
  return (
    <div className="min-h-screen bg-slate-50">
      {/* Navbar */}
      <header className="bg-white border-b border-slate-200 px-4 sm:px-6 py-2 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <img src="/favicon.svg" alt="" className="size-7" />
          <span className="text-lg font-bold tracking-tight text-slate-900">
            CheckIt
          </span>
          <span className="text-xs font-medium text-slate-600 bg-slate-100 px-2 py-0.5 rounded-full">
            Admin
          </span>
        </div>
        <button
          onClick={handleLogout}
          className="min-h-11 px-2 rounded text-sm text-slate-600 hover:text-slate-900 transition font-medium"
        >
          Cerrar sesión
        </button>
      </header>

      <main className="max-w-6xl mx-auto px-4 sm:px-6 py-4 sm:py-8">
        {/* Pestañas (patrón WAI-ARIA): solo la activa está en el orden del Tab; las
            flechas, Inicio y Fin mueven el foco y la activan a la vez */}
        <div
          role="tablist"
          aria-label="Módulos del panel"
          // Al salir de la barra sin abrir otra, Tab vuelve a entrar por la activa
          onBlur={(e) => {
            if (!e.currentTarget.contains(e.relatedTarget)) setIndiceFoco(null);
          }}
          className="-mx-4 px-4 sm:mx-0 sm:px-0 flex gap-1 mb-6 sm:mb-8 overflow-x-auto border-b border-slate-200"
        >
          {PESTANAS.map((t, i) => (
            <button
              key={t.id}
              type="button"
              role="tab"
              id={`tab-${t.id}`}
              aria-selected={tab === t.id}
              aria-controls="panel-modulo"
              tabIndex={i === (indiceFoco ?? indiceActivo) ? 0 : -1}
              ref={(el) => {
                botonesPestana.current[i] = el;
              }}
              onClick={() => {
                setTab(t.id);
                setIndiceFoco(null);
              }}
              onKeyDown={(e) => teclaEnPestana(e, i)}
              className={`shrink-0 min-h-11 px-3 sm:px-4 text-sm font-medium transition border-b-2 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-brand-600 ${
                tab === t.id
                  ? "border-brand-700 text-brand-700 forced-colors:border-[Highlight]"
                  : "border-transparent text-slate-500 hover:text-slate-800 forced-colors:border-[Canvas]"
              }`}
            >
              {t.label}
            </button>
          ))}
        </div>

        {/* Un solo panel: los inactivos no están en el DOM y aria-controls no puede
            apuntar a algo que no existe */}
        <div
          role="tabpanel"
          id="panel-modulo"
          aria-labelledby={`tab-${tab}`}
          // Alcanzable con Tab aunque el módulo cargue o no tenga nada enfocable
          tabIndex={0}
          className="rounded-sm focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-brand-600"
        >

        {/* ── TAB: Inspecciones ────────────────────────────────────────────── */}
        {tab === "inspecciones" && (
          <>
            <div className="mb-6 sm:mb-8 flex flex-wrap items-center justify-between gap-3">
              <div>
                <h1 className="text-2xl font-semibold text-slate-900">
                  Inspecciones
                </h1>
                <p className="mt-1 text-sm text-slate-500">
                  Gestión de check-outs y pruebas periciales
                </p>
              </div>
              <button
                onClick={() => {
                  setShowForm((v) => !v);
                  setFormError(null);
                  setForm(FORM_EMPTY);
                }}
                className="inline-flex items-center gap-2 min-h-11 px-4 py-2 rounded-lg bg-brand-700 text-white text-sm font-semibold hover:bg-brand-800 transition"
              >
                {showForm ? "Cancelar" : "+ Nueva inspección"}
              </button>
            </div>

            {showForm && (
              <form
                onSubmit={handleSubmit}
                className="mb-8 bg-white border border-slate-200 rounded-xl p-6 shadow-sm"
              >
                <h2 className="text-base font-semibold text-slate-800 mb-4">
                  Asignar nueva inspección
                </h2>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                  <div>
                    <label htmlFor="inspeccion-propiedad" className="block text-xs font-medium text-slate-500 mb-1">
                      Propiedad
                    </label>
                    <select
                      id="inspeccion-propiedad"
                      aria-invalid={formError && !form.propiedad ? "true" : undefined}
                      aria-describedby={formError ? "inspeccion-error" : undefined}
                      value={form.propiedad}
                      onChange={(e) =>
                        setForm((f) => ({ ...f, propiedad: e.target.value }))
                      }
                      className="w-full rounded-lg border border-slate-500 px-3 py-2 text-sm text-slate-800 bg-white focus:outline-hidden focus:ring-2 focus:ring-brand-600"
                    >
                      <option value="">Selecciona una propiedad…</option>
                      {propiedades.map((p) => (
                        <option key={p.id} value={p.id}>
                          {p.nombre}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label htmlFor="inspeccion-operario" className="block text-xs font-medium text-slate-500 mb-1">
                      Operario
                    </label>
                    <select
                      id="inspeccion-operario"
                      aria-invalid={formError && !form.operario ? "true" : undefined}
                      aria-describedby={formError ? "inspeccion-error" : undefined}
                      value={form.operario}
                      onChange={(e) =>
                        setForm((f) => ({ ...f, operario: e.target.value }))
                      }
                      className="w-full rounded-lg border border-slate-500 px-3 py-2 text-sm text-slate-800 bg-white focus:outline-hidden focus:ring-2 focus:ring-brand-600"
                    >
                      <option value="">Selecciona un operario…</option>
                      {operarios.map((o) => (
                        <option key={o.id} value={o.id}>
                          {o.nombre}
                        </option>
                      ))}
                    </select>
                  </div>
                </div>
                {formError && (
                  <p id="inspeccion-error" role="alert" className="mt-3 text-xs text-red-700">{formError}</p>
                )}
                <div className="mt-4 flex justify-end">
                  <button
                    type="submit"
                    disabled={saving}
                    className="px-5 py-2 rounded-lg bg-brand-700 text-white text-sm font-semibold hover:bg-brand-800 disabled:opacity-50 transition"
                  >
                    {saving ? "Asignando…" : "Crear inspección"}
                  </button>
                </div>
              </form>
            )}

            {error && (
              <div role="alert" className="mb-6 px-4 py-3 rounded-lg bg-red-50 border border-red-200 text-sm text-red-700">
                {error}
              </div>
            )}

            {inspections.some((insp) => insp.estado === "COMPLETADA") && (
              <p id="paquete-ayuda" className="mb-3 text-xs text-slate-600">
                <span className="font-semibold">Paquete probatorio:</span> ZIP con las fotos originales, los sellos
                de tiempo, el manifiesto y el PDF, verificable sin CheckIt.
              </p>
            )}

            <div
              className="bg-white rounded-xl border border-slate-200 overflow-hidden shadow-sm"
              hidden={inspections.length === 0 && Boolean(error)}
            >
              <ScrollArea label="Tabla de inspecciones">
              <table role="table" className="card-table min-w-full text-sm">
                <thead role="rowgroup">
                  <tr role="row" className="border-b border-slate-200 bg-slate-50">
                    <th role="columnheader" className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide w-16">
                      ID
                    </th>
                    <th role="columnheader" className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide">
                      Propiedad
                    </th>
                    <th role="columnheader" className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide">
                      Operario
                    </th>
                    <th role="columnheader" className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide">
                      Fecha
                    </th>
                    <th role="columnheader" className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide">
                      Estado
                    </th>
                    <th role="columnheader" className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide">
                      Informe
                    </th>
                  </tr>
                </thead>
                <tbody role="rowgroup" className="divide-y divide-slate-100">
                  {inspections.map((insp) => {
                    // Si llega un estado no contemplado, se usa badge genérico.
                    const badge = ESTADO[insp.estado] ?? {
                      label: insp.estado,
                      cls: "bg-slate-100 text-slate-600 ring-slate-200",
                    };
                    return (
                      <tr
                        role="row"
                        key={insp.id}
                        className="hover:bg-slate-50 transition"
                      >
                        <td role="cell" data-label="ID" className="px-5 py-3.5 font-mono text-xs text-slate-600">
                          #{insp.id}
                        </td>
                        <td role="cell" className="px-5 py-3.5 font-medium text-slate-800">
                          {insp.propiedad_nombre}
                        </td>
                        <td role="cell" data-label="Operario" className="px-5 py-3.5 text-slate-600">
                          {insp.operario_nombre ?? <EmptyValue />}
                        </td>
                        <td role="cell" data-label="Fecha" className="px-5 py-3.5 text-slate-600">
                          {new Date(insp.fecha_creacion).toLocaleDateString(
                            "es-ES",
                          )}
                        </td>
                        <td role="cell" data-label="Estado" className="px-5 py-3.5">
                          <span
                            className={`inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-medium ring-1 ${badge.cls}`}
                          >
                            {badge.label}
                          </span>
                          {insp.checklist_resumen && (
                            <span className="block mt-1 text-xs text-slate-600">
                              {`${insp.checklist_resumen.puntos - insp.checklist_resumen.sin_marcar} de ${insp.checklist_resumen.puntos} puntos`}
                              {insp.checklist_resumen.danos > 0 &&
                                ` · ${insp.checklist_resumen.danos} ${insp.checklist_resumen.danos === 1 ? "daño" : "daños"}`}
                            </span>
                          )}
                        </td>
                        <td role="cell" data-label="Informe" className="px-5 py-3.5">
                          {insp.estado === "COMPLETADA" ? (
                            <div className="flex flex-wrap gap-2">
                              <button
                                onClick={() => handleDownload(insp.id, "pdf")}
                                disabled={downloading !== null}
                                aria-label={`${downloading === `pdf-${insp.id}` ? "Generando… PDF" : "Descargar PDF"} de la inspección ${insp.id}`}
                                className="inline-flex items-center gap-1.5 min-h-9 px-3 py-1.5 rounded-lg bg-brand-700 text-white text-xs font-semibold hover:bg-brand-800 disabled:opacity-50 transition"
                              >
                                {downloading === `pdf-${insp.id}`
                                  ? "Generando…"
                                  : "Descargar PDF"}
                              </button>
                              <button
                                onClick={() => handleDownload(insp.id, "paquete")}
                                disabled={downloading !== null}
                                aria-label={`${downloading === `paquete-${insp.id}` ? "Preparando… paquete" : "Paquete"} probatorio de la inspección ${insp.id}`}
                                aria-describedby="paquete-ayuda"
                                className="inline-flex items-center gap-1.5 min-h-9 px-3 py-1.5 rounded-lg bg-white text-brand-700 text-xs font-semibold ring-1 ring-brand-200 hover:bg-brand-50 disabled:opacity-50 transition"
                              >
                                {downloading === `paquete-${insp.id}`
                                  ? "Preparando…"
                                  : "Paquete probatorio"}
                              </button>
                            </div>
                          ) : (
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="text-slate-600 text-xs italic">
                                Pendiente de operario
                              </span>
                              {!insp.checklist_resumen && plantillas.length > 0 && (
                                <button
                                  type="button"
                                  aria-label={`Aplicar checklist a la inspección ${insp.id}`}
                                  onClick={() => handleAplicarChecklist(insp.id)}
                                  className="min-h-8 px-2 rounded text-xs font-semibold text-brand-700 hover:bg-brand-50 focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-brand-600"
                                >
                                  Aplicar checklist
                                </button>
                              )}
                            </div>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                  {inspections.length === 0 && !error && (
                    <tr>
                      <td
                        colSpan={6}
                        className="px-5 py-10 text-center text-slate-500 text-sm"
                      >
                        No hay inspecciones registradas.
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
              </ScrollArea>
            </div>
          </>
        )}

        {/* ── TAB: Propiedades ─────────────────────────────────────────────── */}
        {tab === "propiedades" && (
          <>
            <div className="mb-6 sm:mb-8 flex flex-wrap items-center justify-between gap-3">
              <div>
                <h1 className="text-2xl font-semibold text-slate-900">
                  Propiedades
                </h1>
                <p className="mt-1 text-sm text-slate-500">
                  Gestiona los inmuebles de tu cartera
                </p>
              </div>
              <button
                onClick={openNewProp}
                className="inline-flex items-center gap-2 min-h-11 px-4 py-2 rounded-lg bg-brand-700 text-white text-sm font-semibold hover:bg-brand-800 transition"
              >
                + Nueva propiedad
              </button>
            </div>

            {showPropForm && (
              <form
                ref={propFormRef}
                onSubmit={handlePropSubmit}
                noValidate
                className="mb-8 bg-white border border-slate-200 rounded-xl p-6 shadow-sm"
              >
                <h2 className="text-base font-semibold text-slate-800 mb-4">
                  {editingProp ? "Editar propiedad" : "Nueva propiedad"}
                </h2>
                <div className="space-y-4">
                  <CampoFormulario {...campoProp("nombre")} etiqueta="Nombre" obligatorio placeholder="Piso Calle Mayor 3" />
                  <CampoFormulario
                    {...campoProp("direccion")}
                    etiqueta="Dirección"
                    obligatorio
                    placeholder="Calle Mayor 3, 2ºA, 28001 Madrid"
                  />
                  <CampoFormulario
                    {...campoProp("descripcion")}
                    como="textarea"
                    etiqueta="Descripción"
                    rows={3}
                    placeholder="Notas adicionales sobre la propiedad…"
                  />
                  <CampoFormulario
                    {...campoProp("external_id")}
                    etiqueta="ID externo (PMS)"
                    placeholder="LISTING-42"
                    ayuda="Identificador de la propiedad en tu PMS. Los webhooks lo envían como data.property_id (no distingue mayúsculas)."
                  />
                  <CampoFormulario
                    {...campoProp("plantilla_checklist")}
                    id="prop-plantilla"
                    como="select"
                    etiqueta="Plantilla de checklist"
                    disabled={plantillasError}
                    antes={
                      plantillasError && (
                        <p role="alert" className="mb-1 text-xs text-red-700">
                          No se pudieron cargar las plantillas.{" "}
                          <button type="button" onClick={cargarPlantillas} className="font-semibold underline">
                            Reintentar
                          </button>
                        </p>
                      )
                    }
                  >
                    <option value="">
                      {`Por defecto del cliente (${plantillas.find((p) => p.por_defecto)?.nombre ?? "ninguna"})`}
                    </option>
                    {plantillas.map((p) => (
                      <option key={p.id} value={String(p.id)}>
                        {p.nombre}
                      </option>
                    ))}
                  </CampoFormulario>
                </div>
                <ErrorGeneral>{propErrors.general}</ErrorGeneral>
                <div className="mt-4 flex justify-end gap-3">
                  <button
                    type="button"
                    onClick={() => setShowPropForm(false)}
                    className="px-4 py-2 rounded-lg border border-slate-200 text-sm text-slate-600 hover:bg-slate-50 transition"
                  >
                    Cancelar
                  </button>
                  <button
                    type="submit"
                    disabled={propSaving}
                    className="px-5 py-2 rounded-lg bg-brand-700 text-white text-sm font-semibold hover:bg-brand-800 disabled:opacity-50 transition"
                  >
                    {propSaving
                      ? "Guardando…"
                      : editingProp
                        ? "Guardar cambios"
                        : "Crear propiedad"}
                  </button>
                </div>
              </form>
            )}

            {avisoProp && (
              <div role="alert" className="mb-6 px-4 py-3 rounded-lg bg-red-50 border border-red-200 text-sm text-red-700">
                {avisoProp}
              </div>
            )}

            <div
              className="bg-white rounded-xl border border-slate-200 overflow-hidden shadow-sm"
              hidden={propiedades.length === 0 && Boolean(avisoProp)}
            >
              {propiedades.length === 0 ? (
                <p className="px-5 py-10 text-center text-slate-500 text-sm">
                  {propLoaded ? "Aún no tienes propiedades. Crea la primera." : "Cargando…"}
                </p>
              ) : (
                <ScrollArea label="Tabla de propiedades">
                <table role="table" className="card-table min-w-full text-sm">
                  <thead role="rowgroup">
                    <tr role="row" className="border-b border-slate-200 bg-slate-50">
                      <th role="columnheader" className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide">
                        Nombre
                      </th>
                      <th role="columnheader" className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide">
                        Dirección
                      </th>
                      <th role="columnheader" className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide">
                        Descripción
                      </th>
                      <th role="columnheader" className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide">
                        ID externo
                      </th>
                      <th role="columnheader" className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide w-28">
                        Acciones
                      </th>
                    </tr>
                  </thead>
                  <tbody role="rowgroup" className="divide-y divide-slate-100">
                    {propiedades.map((p) => (
                      <tr role="row" key={p.id} className="hover:bg-slate-50 transition">
                        <td role="cell" className="px-5 py-3.5 font-medium text-slate-800">
                          {p.nombre}
                          <span className="block text-xs font-normal text-slate-600">
                            {p.plantilla_efectiva
                              ? `Checklist: ${p.plantilla_efectiva.nombre}${p.plantilla_efectiva.origen === "defecto" ? " (por defecto)" : ""}`
                              : "Sin checklist"}
                          </span>
                        </td>
                        <td role="cell" data-label="Dirección" className="px-5 py-3.5 text-slate-600">
                          {p.direccion}
                        </td>
                        <td role="cell" data-label="Descripción" className="px-5 py-3.5 text-slate-600 italic">
                          {p.descripcion || <EmptyValue />}
                        </td>
                        <td role="cell" data-label="ID externo" className="px-5 py-3.5 font-mono text-xs text-slate-600">
                          {p.external_id || <EmptyValue />}
                        </td>
                        <td role="cell" data-label="Acciones" className="px-5 py-3.5">
                          <div className="flex gap-2">
                            <button
                              onClick={() => openEditProp(p)}
                              aria-label={`Editar propiedad ${p.nombre}`}
                              className="min-h-9 pr-2 text-sm text-brand-700 hover:underline font-medium"
                            >
                              Editar
                            </button>
                            <button
                              onClick={() => handleDeleteProp(p.id)}
                              aria-label={`Eliminar propiedad ${p.nombre}`}
                              className="min-h-9 pr-2 text-sm text-red-700 hover:underline font-medium"
                            >
                              Eliminar
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                </ScrollArea>
              )}
            </div>
          </>
        )}

        {/* ── TAB: Operarios ───────────────────────────────────────────────── */}
        {tab === "operarios" && (
          <>
            <div className="mb-6 sm:mb-8 flex flex-wrap items-center justify-between gap-3">
              <div>
                <h1 className="text-2xl font-semibold text-slate-900">
                  Operarios
                </h1>
                <p className="mt-1 text-sm text-slate-500">
                  Usuarios asignables a inspecciones
                </p>
              </div>
              <button
                onClick={() => {
                  setShowOpForm((v) => !v);
                  limpiarOpErrors();
                  setOpForm(OP_EMPTY);
                }}
                className="inline-flex items-center gap-2 min-h-11 px-4 py-2 rounded-lg bg-brand-700 text-white text-sm font-semibold hover:bg-brand-800 transition"
              >
                {showOpForm ? "Cancelar" : "+ Nuevo operario"}
              </button>
            </div>

            {showOpForm && (
              <form
                ref={opFormRef}
                onSubmit={handleOpSubmit}
                noValidate
                className="mb-8 bg-white border border-slate-200 rounded-xl p-6 shadow-sm"
              >
                <h2 className="text-base font-semibold text-slate-800 mb-4">
                  Crear cuenta de operario
                </h2>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                  <CampoFormulario {...campoOp("first_name")} etiqueta="Nombre" autoComplete="off" placeholder="Juan" />
                  <CampoFormulario {...campoOp("last_name")} etiqueta="Apellidos" autoComplete="off" placeholder="Pérez" />
                  <CampoFormulario
                    {...campoOp("username")}
                    etiqueta="Usuario"
                    obligatorio
                    autoComplete="off"
                    autoCapitalize="none"
                    placeholder="juan_perez"
                  />
                  <CampoFormulario
                    {...campoOp("email")}
                    etiqueta="Correo electrónico"
                    type="email"
                    autoComplete="off"
                    placeholder="juan@empresa.com"
                  />
                  {/* new-password: que el navegador no rellene la del propio administrador */}
                  <CampoFormulario
                    {...campoOp("password")}
                    className="sm:col-span-2"
                    etiqueta="Contraseña"
                    obligatorio
                    type="password"
                    autoComplete="new-password"
                    ayuda="Al menos 8 caracteres, no solo números, ni habitual ni parecida al usuario."
                  />
                </div>
                <ErrorGeneral>{opErrors.general}</ErrorGeneral>
                <div className="mt-4 flex justify-end">
                  <button
                    type="submit"
                    disabled={opSaving}
                    className="px-5 py-2 rounded-lg bg-brand-700 text-white text-sm font-semibold hover:bg-brand-800 disabled:opacity-50 transition"
                  >
                    {opSaving ? "Creando…" : "Crear operario"}
                  </button>
                </div>
              </form>
            )}

            {avisoOp && (
              <div role="alert" className="mb-6 px-4 py-3 rounded-lg bg-red-50 border border-red-200 text-sm text-red-700">
                {avisoOp}
              </div>
            )}

            <div
              className="bg-white rounded-xl border border-slate-200 overflow-hidden shadow-sm"
              hidden={operarios.length === 0 && Boolean(avisoOp)}
            >
              {operarios.length === 0 ? (
                <p className="px-5 py-10 text-center text-slate-500 text-sm">
                  {opLoaded ? "Aún no hay operarios. Crea el primero." : "Cargando…"}
                </p>
              ) : (
                <ScrollArea label="Tabla de operarios">
                <table role="table" className="card-table min-w-full text-sm">
                  <thead role="rowgroup">
                    <tr role="row" className="border-b border-slate-200 bg-slate-50">
                      <th role="columnheader" className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide">
                        Nombre
                      </th>
                      <th role="columnheader" className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide">
                        Usuario
                      </th>
                      <th role="columnheader" className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide">
                        Correo
                      </th>
                      <th role="columnheader" className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide w-24">
                        Acciones
                      </th>
                    </tr>
                  </thead>
                  <tbody role="rowgroup" className="divide-y divide-slate-100">
                    {operarios.map((o) => (
                      <tr role="row" key={o.id} className="hover:bg-slate-50 transition">
                        <td role="cell" className="px-5 py-3.5 font-medium text-slate-800">
                          {o.nombre}
                        </td>
                        <td role="cell" data-label="Usuario" className="px-5 py-3.5 text-slate-600 font-mono text-xs">
                          {o.username}
                        </td>
                        <td role="cell" data-label="Correo" className="px-5 py-3.5 text-slate-600">
                          {o.email || <EmptyValue />}
                        </td>
                        <td role="cell" data-label="Acciones" className="px-5 py-3.5">
                          <button
                            onClick={() => handleDeleteOp(o.id)}
                            aria-label={`Dar de baja a ${o.nombre}`}
                            className="min-h-9 pr-2 text-sm text-red-700 hover:underline font-medium"
                          >
                            Dar de baja
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                </ScrollArea>
              )}
            </div>
          </>
        )}

        {/* ── TAB: Integraciones ───────────────────────────────────────────── */}
        {tab === "checklists" && <PlantillasPanel onCambio={cargarPlantillas} />}
        {tab === "marca" && <BrandPanel />}
        {tab === "integraciones" && <IntegracionesPanel />}
        </div>
      </main>
    </div>
  );
}
