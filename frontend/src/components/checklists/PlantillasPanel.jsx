import { useCallback, useEffect, useRef, useState } from "react";
import {
  borrarPlantilla,
  duplicarPlantilla,
  guardarPlantilla,
  listarPlantillas,
} from "../../services/checklists";
import { motivoDelRechazo } from "../../services/erroresSubida";
import EditorPlantilla from "./EditorPlantilla";
import { MODELOS, TITULO } from "./modelosPlantilla";

const BASE_ACCION =
  "min-h-9 px-2 rounded focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-brand-600";
const ACCION = `${BASE_ACCION} text-brand-700 hover:bg-brand-50`;
const BORRAR = `${BASE_ACCION} text-red-700 hover:bg-red-50`;
const plural = (n, uno, varios) => `${n} ${n === 1 ? uno : varios}`;
const totalPuntos = (p) => p.estructura.estancias.reduce((n, e) => n + e.puntos.length, 0);
const copia = (estructura) => JSON.parse(JSON.stringify(estructura));

// Plantillas de checklist del cliente (#19). Cada inspección guarda una copia al crearse:
// editar o borrar una plantilla no cambia las inspecciones ya creadas.
export default function PlantillasPanel({ onCambio }) {
  const [plantillas, setPlantillas] = useState([]);
  const [error, setError] = useState(null);
  const [eligiendoModelo, setEligiendoModelo] = useState(false);
  // null: listado; objeto: editor (con id si es una existente)
  const [editando, setEditando] = useState(null);
  // Aviso para el editor abierto (p. ej. no se pudo recargar) y confirmación de acciones
  const [avisoEditor, setAvisoEditor] = useState(null);
  const [hecho, setHecho] = useState(null);

  const cargar = useCallback(
    () =>
      listarPlantillas()
        .then(setPlantillas)
        .catch((e) => {
          console.error("No se pudieron cargar las plantillas", e);
          setError("No se pudieron cargar las plantillas.");
        }),
    [],
  );

  // Al cerrar el editor, el foco vuelve al botón que lo abrió («Editar …» o «Nueva
  // plantilla»); si ya no existe (una nueva guardada, una borrada por otra persona),
  // al encabezado. Sin esto caería en <body> (WCAG 2.4.3). El mensaje se pone con el
  // listado ya montado: en una región viva que nace con texto no se anuncia.
  const volverA = useRef(null);
  const [vueltas, setVueltas] = useState(0);
  const botonesEditar = useRef(new Map());
  const botonNueva = useRef(null);
  const tituloPanel = useRef(null);
  const volver = (destino) => {
    volverA.current = destino;
    setVueltas((n) => n + 1);
  };
  useEffect(() => {
    const v = volverA.current;
    if (!v || editando) return;
    volverA.current = null;
    if (v.hecho) setHecho(v.hecho);
    if (v.error) setError(v.error);
    // Si el usuario ya está en otro control (p. ej. mientras se recargaba), no se le mueve
    const activo = document.activeElement;
    if (activo && activo !== document.body) return;
    const boton = v.id != null ? botonesEditar.current.get(v.id) : v.nueva ? botonNueva.current : null;
    (boton ?? tituloPanel.current)?.focus();
  }, [editando, vueltas]);

  // Los mensajes de antes no deben reaparecer al volver del editor
  const abrirEditor = (plantilla) => {
    setHecho(null);
    setError(null);
    setEditando(plantilla);
  };
  const cerrarEditor = () => {
    setEditando(null);
    setAvisoEditor(null);
  };

  useEffect(() => {
    cargar();
  }, [cargar]);

  const tras = () => {
    cargar();
    onCambio?.();
  };

  const ejecutar = (accion, mensaje) => {
    setError(null);
    setHecho(null);
    accion()
      .then(() => {
        setHecho(mensaje);
        tras();
      })
      .catch((e) => {
        console.error("Falló la acción sobre la plantilla", e);
        const status = e?.response?.status;
        setError(
          status && status < 500
            ? motivoDelRechazo(e, "la acción")
            : "No se pudo completar la acción. Inténtalo de nuevo.",
        );
      });
  };

  const borrar = (p) => {
    const uso = p.propiedades_count
      ? ` La usan ${plural(p.propiedades_count, "propiedad", "propiedades")}, que pasarán a usar la plantilla por defecto.`
      : "";
    if (!window.confirm(`¿Borrar la plantilla «${p.nombre}»?${uso} Las inspecciones ya creadas conservan su checklist.`)) return;
    ejecutar(() => borrarPlantilla(p.id), `Plantilla «${p.nombre}» borrada.`);
  };

  const recargarYEditar = (id) =>
    listarPlantillas()
      .then((lista) => {
        setPlantillas(lista);
        const fresca = lista.find((p) => p.id === id);
        setAvisoEditor(null);
        if (fresca) {
          setEditando({ ...fresca });
        } else {
          cerrarEditor();
          volver({ error: "La plantilla ya no existe: la ha borrado otra persona." });
        }
      })
      .catch((e) => {
        console.error("No se pudo recargar la plantilla", e);
        setAvisoEditor("No se pudo recargar la plantilla. Inténtalo de nuevo.");
      });

  if (editando) {
    return (
      <EditorPlantilla
        key={`${editando.id ?? "nueva"}-${editando.version ?? 0}`}
        plantilla={editando}
        onGuardada={() => {
          const { id } = editando;
          cerrarEditor();
          // El foco y el aviso esperan a la lista nueva (esta recarga, no otra en curso)
          cargar()
            .then(() => volver({ id, hecho: "Plantilla guardada." }))
            .catch((e) => console.error("No se pudo volver al listado de plantillas", e));
          onCambio?.();
        }}
        onCancelar={() => {
          const { id } = editando;
          cerrarEditor();
          volver({ id, nueva: id == null });
        }}
        onRecargar={recargarYEditar}
        avisoExterno={avisoEditor}
      />
    );
  }

  return (
    <div className="flex flex-col gap-5">
      {/* Como los demás módulos del panel: el h1 es el destino de la navegación por encabezados */}
      <h1 ref={tituloPanel} tabIndex={-1} className={TITULO}>
        Checklists
      </h1>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-sm text-slate-500 max-w-2xl">
          Cada inspección copia la plantilla de su propiedad (o la de por defecto) al crearse. El operario no puede
          finalizar sin marcar todos los puntos, y un daño necesita foto.
        </p>
        <button
          ref={botonNueva}
          type="button"
          aria-expanded={eligiendoModelo}
          aria-controls="modelos-plantilla"
          onClick={() => setEligiendoModelo((v) => !v)}
          className="px-4 py-2 rounded-lg bg-brand-700 text-white text-sm font-semibold hover:bg-brand-800"
        >
          Nueva plantilla
        </button>
      </div>

      {eligiendoModelo && (
        <div id="modelos-plantilla" className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {MODELOS.map((m) => (
            <button
              key={m.id}
              type="button"
              onClick={() => {
                setEligiendoModelo(false);
                abrirEditor({
                  nombre: m.id === "vacia" ? "" : m.nombre,
                  descripcion: "",
                  // Nunca por defecto sin pedirlo: activaría el checklist en todas las propiedades
                  por_defecto: false,
                  estructura: copia(m.estructura),
                });
              }}
              className="text-left p-4 rounded-lg border border-slate-200 hover:border-brand-600 hover:bg-brand-50"
            >
              <span className="block text-sm font-semibold text-slate-800">{m.nombre}</span>
              <span className="block text-xs text-slate-500 mt-1">{m.descripcion}</span>
            </button>
          ))}
        </div>
      )}

      <div role="alert">{error && <p className="text-sm text-red-700">{error}</p>}</div>
      <div role="status" aria-live="polite">{hecho && <p className="text-sm text-emerald-800">{hecho}</p>}</div>

      {plantillas.length === 0 && !error ? (
        <p className="text-sm text-slate-500">Aún no hay plantillas: las inspecciones se hacen sin checklist.</p>
      ) : (
        <ul className="flex flex-col divide-y divide-slate-100 bg-white rounded-xl border border-slate-200">
          {plantillas.map((p) => (
            <li key={p.id} className="flex flex-wrap items-center justify-between gap-3 px-5 py-4">
              <div>
                <p className="text-sm font-semibold text-slate-800 flex items-center gap-2">
                  <span>{p.nombre}</span>
                  {p.por_defecto && (
                    <span className="text-xs font-medium text-brand-700 bg-brand-50 rounded px-2 py-0.5">Por defecto</span>
                  )}
                </p>
                <p className="text-xs text-slate-500">
                  {plural(totalPuntos(p), "punto", "puntos")} · {plural(p.propiedades_count, "propiedad", "propiedades")}
                </p>
              </div>
              <div className="flex flex-wrap gap-1 text-sm font-medium">
                <button type="button" aria-label={`Editar ${p.nombre}`}
                  ref={(el) => {
                    if (el) botonesEditar.current.set(p.id, el);
                    else botonesEditar.current.delete(p.id);
                  }}
                  onClick={() => abrirEditor({ ...p })} className={ACCION}>
                  Editar
                </button>
                <button type="button" aria-label={`Duplicar ${p.nombre}`}
                  onClick={() => ejecutar(() => duplicarPlantilla(p.id), `Plantilla «${p.nombre}» duplicada.`)}
                  className={ACCION}>
                  Duplicar
                </button>
                {!p.por_defecto && (
                  <button type="button" aria-label={`Marcar por defecto ${p.nombre}`}
                    onClick={() =>
                      ejecutar(
                        () => guardarPlantilla(p.id, { por_defecto: true, version: p.version }),
                        `«${p.nombre}» es ahora la plantilla por defecto.`,
                      )
                    }
                    className={ACCION}>
                    Marcar por defecto
                  </button>
                )}
                <button type="button" aria-label={`Borrar ${p.nombre}`} onClick={() => borrar(p)}
                  className={BORRAR}>
                  Borrar
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
