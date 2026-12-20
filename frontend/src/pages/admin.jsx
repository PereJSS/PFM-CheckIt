import { useCallback, useEffect, useRef, useState } from "react";
import api, { salir } from "../services/api";
import IntegracionesPanel from "../components/integraciones/IntegracionesPanel";
import PlantillasPanel from "../components/checklists/PlantillasPanel";
import { aplicarChecklist, listarPlantillas } from "../services/checklists";
import { motivoDelRechazo } from "../services/erroresSubida";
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
  const [propErrors, setPropErrors] = useState({});
  const [propSaving, setPropSaving] = useState(false);
  const [editingProp, setEditingProp] = useState(null); // id si estamos editando

  // ── Operarios ─────────────────────────────────────────────────────────────
  const [showOpForm, setShowOpForm] = useState(false);
  const [opForm, setOpForm] = useState(OP_EMPTY);
  const [opErrors, setOpErrors] = useState({});
  const [opSaving, setOpSaving] = useState(false);

  // Recargas de las listas. Siempre capturan el fallo: con la sesión caducada (401) el
  // interceptor ya lleva a /login, y un rechazo suelto acabaría en Sentry como error.
  const cargarPropiedades = useCallback(
    () =>
      api
        .get("/propiedades/")
        .then((res) => {
          setPropiedades(res.data);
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
    setPropErrors({});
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
    setPropErrors({});
    setShowPropForm(true);
  };

  // Alta/edición de propiedades según exista editingProp.
  const handlePropSubmit = async (e) => {
    e.preventDefault();
    setPropErrors({});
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
      const data = err.response?.data;
      setPropErrors(
        data && typeof data === "object"
          ? data
          : { non_field_errors: "Error al guardar." },
      );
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
    setOpErrors({});
    setOpSaving(true);
    try {
      await api.post("/usuarios/operarios/", opForm);
      setShowOpForm(false);
      setOpForm(OP_EMPTY);
      cargarOperarios();
    } catch (err) {
      setOpErrors(
        err.response?.data || {
          non_field_errors: "Error al crear el operario.",
        },
      );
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

  // Render helper para errores por campo en formularios.
  const fieldErr = (errs, field) =>
    errs[field] ? (
      <p className="mt-1 text-xs text-red-600">{errs[field]}</p>
    ) : null;

  // ── Render ─────────────────────────────────────────────────────────────────
  return (
    <div className="min-h-screen bg-slate-50">
      {/* Navbar */}
      <header className="bg-white border-b border-slate-200 px-6 py-4 flex items-center justify-between">
        <div className="flex items-center gap-3">
          <span className="text-xl font-bold tracking-tight text-slate-900">
            CheckIt
          </span>
          <span className="text-xs font-medium text-slate-600 bg-slate-100 px-2 py-0.5 rounded-full">
            Admin
          </span>
        </div>
        <button
          onClick={handleLogout}
          className="text-sm text-slate-500 hover:text-slate-800 transition font-medium"
        >
          Cerrar sesión
        </button>
      </header>

      <main className="max-w-6xl mx-auto px-6 py-10">
        {/* Pestañas (patrón WAI-ARIA): solo la activa está en el orden del Tab; las
            flechas, Inicio y Fin mueven el foco y la activan a la vez */}
        <div
          role="tablist"
          aria-label="Módulos del panel"
          // Al salir de la barra sin abrir otra, Tab vuelve a entrar por la activa
          onBlur={(e) => {
            if (!e.currentTarget.contains(e.relatedTarget)) setIndiceFoco(null);
          }}
          className="flex flex-wrap gap-1 mb-8 border-b border-slate-200"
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
              className={`px-4 py-2 text-sm font-medium transition border-b-2 -mb-px focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-600 ${
                tab === t.id
                  ? "border-blue-600 text-blue-600 forced-colors:border-[Highlight]"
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
          className="rounded-sm focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-blue-600"
        >

        {/* ── TAB: Inspecciones ────────────────────────────────────────────── */}
        {tab === "inspecciones" && (
          <>
            <div className="mb-8 flex items-center justify-between">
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
                className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-blue-600 text-white text-sm font-semibold hover:bg-blue-700 transition"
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
                    <label className="block text-xs font-medium text-slate-500 mb-1">
                      Propiedad
                    </label>
                    <select
                      value={form.propiedad}
                      onChange={(e) =>
                        setForm((f) => ({ ...f, propiedad: e.target.value }))
                      }
                      className="w-full rounded-lg border border-slate-500 px-3 py-2 text-sm text-slate-800 bg-white focus:outline-none focus:ring-2 focus:ring-blue-500"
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
                    <label className="block text-xs font-medium text-slate-500 mb-1">
                      Operario
                    </label>
                    <select
                      value={form.operario}
                      onChange={(e) =>
                        setForm((f) => ({ ...f, operario: e.target.value }))
                      }
                      className="w-full rounded-lg border border-slate-500 px-3 py-2 text-sm text-slate-800 bg-white focus:outline-none focus:ring-2 focus:ring-blue-500"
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
                  <p className="mt-3 text-xs text-red-600">{formError}</p>
                )}
                <div className="mt-4 flex justify-end">
                  <button
                    type="submit"
                    disabled={saving}
                    className="px-5 py-2 rounded-lg bg-blue-600 text-white text-sm font-semibold hover:bg-blue-700 disabled:opacity-50 transition"
                  >
                    {saving ? "Asignando…" : "Crear inspección"}
                  </button>
                </div>
              </form>
            )}

            {error && (
              <div className="mb-6 px-4 py-3 rounded-lg bg-red-50 border border-red-200 text-sm text-red-700">
                {error}
              </div>
            )}

            <div className="bg-white rounded-xl border border-slate-200 overflow-hidden shadow-sm">
              <table className="min-w-full text-sm">
                <thead>
                  <tr className="border-b border-slate-200 bg-slate-50">
                    <th className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide w-16">
                      ID
                    </th>
                    <th className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide">
                      Propiedad
                    </th>
                    <th className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide">
                      Operario
                    </th>
                    <th className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide">
                      Fecha
                    </th>
                    <th className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide">
                      Estado
                    </th>
                    <th className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide">
                      Informe
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {inspections.map((insp) => {
                    // Si llega un estado no contemplado, se usa badge genérico.
                    const badge = ESTADO[insp.estado] ?? {
                      label: insp.estado,
                      cls: "bg-slate-100 text-slate-600 ring-slate-200",
                    };
                    return (
                      <tr
                        key={insp.id}
                        className="hover:bg-slate-50 transition"
                      >
                        <td className="px-5 py-3.5 font-mono text-xs text-slate-600">
                          #{insp.id}
                        </td>
                        <td className="px-5 py-3.5 font-medium text-slate-800">
                          {insp.propiedad_nombre}
                        </td>
                        <td className="px-5 py-3.5 text-slate-600">
                          {insp.operario_nombre ?? "—"}
                        </td>
                        <td className="px-5 py-3.5 text-slate-600">
                          {new Date(insp.fecha_creacion).toLocaleDateString(
                            "es-ES",
                          )}
                        </td>
                        <td className="px-5 py-3.5">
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
                        <td className="px-5 py-3.5">
                          {insp.estado === "COMPLETADA" ? (
                            <div className="flex flex-wrap gap-2">
                              <button
                                onClick={() => handleDownload(insp.id, "pdf")}
                                disabled={downloading !== null}
                                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-blue-600 text-white text-xs font-semibold hover:bg-blue-700 disabled:opacity-50 transition"
                              >
                                {downloading === `pdf-${insp.id}`
                                  ? "Generando…"
                                  : "Descargar PDF"}
                              </button>
                              <button
                                onClick={() => handleDownload(insp.id, "paquete")}
                                disabled={downloading !== null}
                                title="ZIP con las fotos originales, los sellos de tiempo, el manifiesto y el PDF, verificable sin CheckIt"
                                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-white text-blue-700 text-xs font-semibold ring-1 ring-blue-200 hover:bg-blue-50 disabled:opacity-50 transition"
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
                                  className="min-h-8 px-2 rounded text-xs font-semibold text-blue-700 hover:bg-blue-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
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
            </div>
          </>
        )}

        {/* ── TAB: Propiedades ─────────────────────────────────────────────── */}
        {tab === "propiedades" && (
          <>
            <div className="mb-8 flex items-center justify-between">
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
                className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-blue-600 text-white text-sm font-semibold hover:bg-blue-700 transition"
              >
                + Nueva propiedad
              </button>
            </div>

            {showPropForm && (
              <form
                onSubmit={handlePropSubmit}
                className="mb-8 bg-white border border-slate-200 rounded-xl p-6 shadow-sm"
              >
                <h2 className="text-base font-semibold text-slate-800 mb-4">
                  {editingProp ? "Editar propiedad" : "Nueva propiedad"}
                </h2>
                <div className="space-y-4">
                  <div>
                    <label className="block text-xs font-medium text-slate-500 mb-1">
                      Nombre <span className="text-red-500">*</span>
                    </label>
                    <input
                      value={propForm.nombre}
                      onChange={(e) =>
                        setPropForm((f) => ({ ...f, nombre: e.target.value }))
                      }
                      required
                      placeholder="Piso Calle Mayor 3"
                      className="w-full rounded-lg border border-slate-500 px-3 py-2 text-sm text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-500"
                    />
                    {fieldErr(propErrors, "nombre")}
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-slate-500 mb-1">
                      Dirección <span className="text-red-500">*</span>
                    </label>
                    <input
                      value={propForm.direccion}
                      onChange={(e) =>
                        setPropForm((f) => ({
                          ...f,
                          direccion: e.target.value,
                        }))
                      }
                      required
                      placeholder="Calle Mayor 3, 2ºA, 28001 Madrid"
                      className="w-full rounded-lg border border-slate-500 px-3 py-2 text-sm text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-500"
                    />
                    {fieldErr(propErrors, "direccion")}
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-slate-500 mb-1">
                      Descripción
                    </label>
                    <textarea
                      value={propForm.descripcion}
                      onChange={(e) =>
                        setPropForm((f) => ({
                          ...f,
                          descripcion: e.target.value,
                        }))
                      }
                      rows={3}
                      placeholder="Notas adicionales sobre la propiedad…"
                      className="w-full rounded-lg border border-slate-500 px-3 py-2 text-sm text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-500 resize-none"
                    />
                  </div>
                  <div>
                    <label
                      htmlFor="prop-external-id"
                      className="block text-xs font-medium text-slate-500 mb-1"
                    >
                      ID externo (PMS)
                    </label>
                    <input
                      id="prop-external-id"
                      value={propForm.external_id}
                      onChange={(e) =>
                        setPropForm((f) => ({
                          ...f,
                          external_id: e.target.value,
                        }))
                      }
                      maxLength={100}
                      placeholder="LISTING-42"
                      aria-invalid={propErrors.external_id ? true : undefined}
                      aria-describedby={
                        propErrors.external_id
                          ? "prop-external-id-ayuda prop-external-id-error"
                          : "prop-external-id-ayuda"
                      }
                      className="w-full rounded-lg border border-slate-500 px-3 py-2 text-sm text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-500"
                    />
                    <p
                      id="prop-external-id-ayuda"
                      className="mt-1 text-xs text-slate-500"
                    >
                      Identificador de la propiedad en tu PMS. Los webhooks lo
                      envían como data.property_id (no distingue mayúsculas).
                    </p>
                    {propErrors.external_id && (
                      <p
                        id="prop-external-id-error"
                        className="mt-1 text-xs text-red-600"
                      >
                        {propErrors.external_id}
                      </p>
                    )}
                  </div>
                  <div>
                    <label
                      htmlFor="prop-plantilla"
                      className="block text-xs font-medium text-slate-500 mb-1"
                    >
                      Plantilla de checklist
                    </label>
                    {plantillasError && (
                      <p role="alert" className="mb-1 text-xs text-red-700">
                        No se pudieron cargar las plantillas.{" "}
                        <button type="button" onClick={cargarPlantillas} className="font-semibold underline">
                          Reintentar
                        </button>
                      </p>
                    )}
                    <select
                      id="prop-plantilla"
                      disabled={plantillasError}
                      aria-invalid={propErrors.plantilla_checklist ? true : undefined}
                      value={propForm.plantilla_checklist}
                      onChange={(e) =>
                        setPropForm((f) => ({ ...f, plantilla_checklist: e.target.value }))
                      }
                      className="w-full rounded-lg border border-slate-500 px-3 py-2 text-sm text-slate-800 bg-white focus:outline-none focus:ring-2 focus:ring-blue-500 disabled:opacity-50"
                    >
                      <option value="">
                        {`Por defecto del cliente (${plantillas.find((p) => p.por_defecto)?.nombre ?? "ninguna"})`}
                      </option>
                      {plantillas.map((p) => (
                        <option key={p.id} value={String(p.id)}>
                          {p.nombre}
                        </option>
                      ))}
                    </select>
                    {fieldErr(propErrors, "plantilla_checklist")}
                  </div>
                </div>
                {propErrors.non_field_errors && (
                  <p className="mt-2 text-xs text-red-600">
                    {propErrors.non_field_errors}
                  </p>
                )}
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
                    className="px-5 py-2 rounded-lg bg-blue-600 text-white text-sm font-semibold hover:bg-blue-700 disabled:opacity-50 transition"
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

            <div className="bg-white rounded-xl border border-slate-200 overflow-hidden shadow-sm">
              {propiedades.length === 0 ? (
                <p className="px-5 py-10 text-center text-slate-500 text-sm">
                  Aún no tienes propiedades. Crea la primera.
                </p>
              ) : (
                <table className="min-w-full text-sm">
                  <thead>
                    <tr className="border-b border-slate-200 bg-slate-50">
                      <th className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide">
                        Nombre
                      </th>
                      <th className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide">
                        Dirección
                      </th>
                      <th className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide">
                        Descripción
                      </th>
                      <th className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide">
                        ID externo
                      </th>
                      <th className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide w-28">
                        Acciones
                      </th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {propiedades.map((p) => (
                      <tr key={p.id} className="hover:bg-slate-50 transition">
                        <td className="px-5 py-3.5 font-medium text-slate-800">
                          {p.nombre}
                          <span className="block text-xs font-normal text-slate-600">
                            {p.plantilla_efectiva
                              ? `Checklist: ${p.plantilla_efectiva.nombre}${p.plantilla_efectiva.origen === "defecto" ? " (por defecto)" : ""}`
                              : "Sin checklist"}
                          </span>
                        </td>
                        <td className="px-5 py-3.5 text-slate-600">
                          {p.direccion}
                        </td>
                        <td className="px-5 py-3.5 text-slate-600 italic">
                          {p.descripcion || "—"}
                        </td>
                        <td className="px-5 py-3.5 font-mono text-xs text-slate-600">
                          {p.external_id || "—"}
                        </td>
                        <td className="px-5 py-3.5">
                          <div className="flex gap-2">
                            <button
                              onClick={() => openEditProp(p)}
                              className="text-xs text-blue-600 hover:underline font-medium"
                            >
                              Editar
                            </button>
                            <button
                              onClick={() => handleDeleteProp(p.id)}
                              className="text-xs text-red-500 hover:underline font-medium"
                            >
                              Eliminar
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          </>
        )}

        {/* ── TAB: Operarios ───────────────────────────────────────────────── */}
        {tab === "operarios" && (
          <>
            <div className="mb-8 flex items-center justify-between">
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
                  setOpErrors({});
                  setOpForm(OP_EMPTY);
                }}
                className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-blue-600 text-white text-sm font-semibold hover:bg-blue-700 transition"
              >
                {showOpForm ? "Cancelar" : "+ Nuevo operario"}
              </button>
            </div>

            {showOpForm && (
              <form
                onSubmit={handleOpSubmit}
                className="mb-8 bg-white border border-slate-200 rounded-xl p-6 shadow-sm"
              >
                <h2 className="text-base font-semibold text-slate-800 mb-4">
                  Crear cuenta de operario
                </h2>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                  <div>
                    <label className="block text-xs font-medium text-slate-500 mb-1">
                      Nombre
                    </label>
                    <input
                      value={opForm.first_name}
                      onChange={(e) =>
                        setOpForm((f) => ({ ...f, first_name: e.target.value }))
                      }
                      placeholder="Juan"
                      className="w-full rounded-lg border border-slate-500 px-3 py-2 text-sm text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-500"
                    />
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-slate-500 mb-1">
                      Apellidos
                    </label>
                    <input
                      value={opForm.last_name}
                      onChange={(e) =>
                        setOpForm((f) => ({ ...f, last_name: e.target.value }))
                      }
                      placeholder="Pérez"
                      className="w-full rounded-lg border border-slate-500 px-3 py-2 text-sm text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-500"
                    />
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-slate-500 mb-1">
                      Usuario <span className="text-red-500">*</span>
                    </label>
                    <input
                      value={opForm.username}
                      onChange={(e) =>
                        setOpForm((f) => ({ ...f, username: e.target.value }))
                      }
                      required
                      placeholder="juan_perez"
                      className="w-full rounded-lg border border-slate-500 px-3 py-2 text-sm text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-500"
                    />
                    {fieldErr(opErrors, "username")}
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-slate-500 mb-1">
                      Correo electrónico
                    </label>
                    <input
                      type="email"
                      value={opForm.email}
                      onChange={(e) =>
                        setOpForm((f) => ({ ...f, email: e.target.value }))
                      }
                      placeholder="juan@empresa.com"
                      className="w-full rounded-lg border border-slate-500 px-3 py-2 text-sm text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-500"
                    />
                    {fieldErr(opErrors, "email")}
                  </div>
                  <div className="sm:col-span-2">
                    <label className="block text-xs font-medium text-slate-500 mb-1">
                      Contraseña <span className="text-red-500">*</span>
                    </label>
                    <input
                      type="password"
                      value={opForm.password}
                      onChange={(e) =>
                        setOpForm((f) => ({ ...f, password: e.target.value }))
                      }
                      required
                      className="w-full rounded-lg border border-slate-500 px-3 py-2 text-sm text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-500"
                    />
                    {fieldErr(opErrors, "password")}
                  </div>
                </div>
                {opErrors.non_field_errors && (
                  <p className="mt-3 text-xs text-red-600">
                    {opErrors.non_field_errors}
                  </p>
                )}
                <div className="mt-4 flex justify-end">
                  <button
                    type="submit"
                    disabled={opSaving}
                    className="px-5 py-2 rounded-lg bg-blue-600 text-white text-sm font-semibold hover:bg-blue-700 disabled:opacity-50 transition"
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

            <div className="bg-white rounded-xl border border-slate-200 overflow-hidden shadow-sm">
              {operarios.length === 0 ? (
                <p className="px-5 py-10 text-center text-slate-500 text-sm">
                  Aún no hay operarios. Crea el primero.
                </p>
              ) : (
                <table className="min-w-full text-sm">
                  <thead>
                    <tr className="border-b border-slate-200 bg-slate-50">
                      <th className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide">
                        Nombre
                      </th>
                      <th className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide">
                        Usuario
                      </th>
                      <th className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide">
                        Correo
                      </th>
                      <th className="px-5 py-3 text-left text-xs font-semibold text-slate-600 uppercase tracking-wide w-24">
                        Acciones
                      </th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {operarios.map((o) => (
                      <tr key={o.id} className="hover:bg-slate-50 transition">
                        <td className="px-5 py-3.5 font-medium text-slate-800">
                          {o.nombre}
                        </td>
                        <td className="px-5 py-3.5 text-slate-600 font-mono text-xs">
                          {o.username}
                        </td>
                        <td className="px-5 py-3.5 text-slate-600">
                          {o.email || "—"}
                        </td>
                        <td className="px-5 py-3.5">
                          <button
                            onClick={() => handleDeleteOp(o.id)}
                            className="text-xs text-red-500 hover:underline font-medium"
                          >
                            Dar de baja
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          </>
        )}

        {/* ── TAB: Integraciones ───────────────────────────────────────────── */}
        {tab === "checklists" && <PlantillasPanel onCambio={cargarPlantillas} />}
        {tab === "integraciones" && <IntegracionesPanel />}
        </div>
      </main>
    </div>
  );
}
