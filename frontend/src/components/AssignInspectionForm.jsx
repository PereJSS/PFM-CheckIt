import { useEffect, useRef, useState } from "react";
import api from "../services/api";
import { erroresDelServidor } from "../services/validacionFormularios";
import { useErroresFormulario } from "../hooks/useErroresFormulario";
import { CHECK_IN, CHECK_OUT, baselineCandidates, kindLabel } from "../utils/inspectionKind";
import { CampoFormulario, ErrorGeneral } from "./CampoFormulario";

const FIELDS = ["propiedad", "operario", "kind", "baseline"];

const describeInspection = (i) =>
  [`#${i.id}`, new Date(i.fecha_creacion).toLocaleDateString("es-ES"), kindLabel(i.kind)].filter(Boolean).join(" · ");

// Alta de una inspección o, con `inspection`, edición de una abierta: operario, tipo y referencia.
// `inspections` es null mientras no haya cargado el listado. Al cambiar de inspección, montar otro (key)
export default function AssignInspectionForm({ inspection = null, inspections, propiedades, operarios, onSaved, onRejected }) {
  const [form, setForm] = useState({
    propiedad: inspection?.propiedad ?? "",
    operario: inspection?.operario ?? "",
    kind: inspection?.kind ?? "",
  });
  // La referencia elegida a mano (o la que ya tenía): id, o "" para ninguna. Con null, la propuesta
  const initialBaseline = inspection?.kind === CHECK_OUT ? (inspection.baseline ?? "") : null;
  const [chosenBaseline, setChosenBaseline] = useState(initialBaseline);
  const [saving, setSaving] = useState(false);
  const { errores, formRef, mostrarErrores, quitarError, limpiarErrores } = useErroresFormulario();

  // Al editar, el botón está en la tabla: el foco sube al formulario que acaba de aparecer
  const title = useRef(null);
  useEffect(() => {
    if (inspection) title.current?.focus();
  }, [inspection]);

  const isCheckOut = form.kind === CHECK_OUT;
  const candidates = baselineCandidates(inspections ?? [], form.propiedad, inspection?.id);
  const baseline = chosenBaseline ?? candidates[0]?.id ?? "";
  // La elegida puede dejar de valer con el formulario abierto (reabierta o borrada): sigue a la
  // vista, para no cambiarla por otra sin que se note. Si se envía, el servidor dice por qué no
  const missingBaseline = baseline !== "" && !candidates.some((i) => i.id === baseline);
  // El listado solo trae los operarios en activo
  const missingOperario = form.operario !== "" && !operarios.some((o) => o.id === form.operario);

  const field = (name) => ({
    id: `inspeccion-${name}`,
    value: form[name],
    error: errores[name],
    onChange: (e) => {
      const value = name === "kind" || e.target.value === "" ? e.target.value : Number(e.target.value);
      setForm((f) => ({ ...f, [name]: value }));
      quitarError(name);
      if (name === "kind" || name === "propiedad") {
        // Con otra propiedad u otro tipo, la referencia elegida ya no vale
        setChosenBaseline(value === inspection?.[name] ? initialBaseline : null);
        quitarError("baseline");
      }
    },
  });

  const validate = () => ({
    ...(form.propiedad === "" && { propiedad: "Selecciona una propiedad." }),
    // Las que crea el PMS nacen sin operario: se puede corregir su tipo sin asignarla aún
    ...(form.operario === "" && (!inspection || inspection.operario) && { operario: "Selecciona un operario." }),
  });

  const buildPayload = () => {
    const values = { ...form, operario: form.operario || null, kind: form.kind || null };
    // Se manda lo que se ve, también «ninguna». Sin el listado no se sabe cuál es la última: la pone el servidor
    if (!isCheckOut) values.baseline = null;
    else if (inspections) values.baseline = baseline || null;
    if (!inspection) return { ...values, estado: "PENDIENTE" };
    // Al editar, solo lo que cambia: no pisa lo que otro haya cambiado entretanto
    return Object.fromEntries(Object.entries(values).filter(([name, value]) => value !== (inspection[name] ?? null)));
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (saving) return;
    const problems = validate();
    if (Object.keys(problems).length) return mostrarErrores(problems);
    limpiarErrores();
    const payload = buildPayload();
    if (Object.keys(payload).length === 0) return onSaved();
    setSaving(true);
    try {
      if (inspection) await api.patch(`/inspecciones/${inspection.id}/`, payload);
      else await api.post("/inspecciones/", payload);
    } catch (err) {
      setSaving(false);
      mostrarErrores(erroresDelServidor(err, FIELDS));
      // Puede que la hayan completado o reabierto entretanto: que la tabla lo enseñe
      onRejected();
      return;
    }
    onSaved();
  };

  let baselineHelp = null;
  if (!inspections) baselineHelp = "Se elegirá la última inspección completada de la propiedad.";
  else if (form.propiedad === "") baselineHelp = "Selecciona antes la propiedad.";
  else if (candidates.length === 0) baselineHelp = "La propiedad no tiene inspecciones anteriores completadas.";
  else if (chosenBaseline === null) baselineHelp = "Propuesta: la última inspección completada de la propiedad.";

  return (
    <form
      ref={formRef}
      noValidate
      onSubmit={handleSubmit}
      className="mb-8 bg-white border border-slate-200 rounded-xl p-4 sm:p-6 shadow-sm"
    >
      <h2 ref={title} tabIndex={-1} className="text-base font-semibold text-slate-800 mb-4 [overflow-wrap:anywhere] focus:outline-hidden">
        {inspection ? `Editar la inspección #${inspection.id} · ${inspection.propiedad_nombre}` : "Asignar nueva inspección"}
      </h2>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
        {!inspection && (
          <CampoFormulario como="select" etiqueta="Propiedad" obligatorio {...field("propiedad")}>
            <option value="">Selecciona una propiedad…</option>
            {propiedades.map((p) => (
              <option key={p.id} value={p.id}>
                {p.nombre}
              </option>
            ))}
          </CampoFormulario>
        )}
        <CampoFormulario como="select" etiqueta="Operario" obligatorio={!inspection} {...field("operario")}>
          <option value="">{inspection && !inspection.operario ? "Sin asignar" : "Selecciona un operario…"}</option>
          {missingOperario && (
            <option value={form.operario}>{inspection?.operario_nombre || `Operario ${form.operario}`}</option>
          )}
          {operarios.map((o) => (
            <option key={o.id} value={o.id}>
              {o.nombre}
            </option>
          ))}
        </CampoFormulario>
        <CampoFormulario como="select" etiqueta="Tipo" {...field("kind")}>
          <option value="">Sin especificar</option>
          <option value={CHECK_IN}>Entrada</option>
          <option value={CHECK_OUT}>Salida</option>
        </CampoFormulario>
        {isCheckOut && (
          <CampoFormulario
            como="select"
            etiqueta="Comparar con"
            ayuda={baselineHelp}
            id="inspeccion-baseline"
            value={baseline}
            error={errores.baseline}
            disabled={!inspections}
            onChange={(e) => {
              setChosenBaseline(e.target.value === "" ? "" : Number(e.target.value));
              quitarError("baseline");
            }}
          >
            <option value="">{inspections ? "Ninguna" : "La última completada"}</option>
            {missingBaseline && <option value={baseline}>{`#${baseline} · ya no está disponible`}</option>}
            {candidates.map((i) => (
              <option key={i.id} value={i.id}>
                {describeInspection(i)}
              </option>
            ))}
          </CampoFormulario>
        )}
      </div>
      <ErrorGeneral>{errores.general}</ErrorGeneral>
      <div className="mt-4 flex justify-end">
        <button
          type="submit"
          disabled={saving}
          className="min-h-11 px-5 py-2 rounded-lg bg-brand-700 text-white text-sm font-semibold hover:bg-brand-800 disabled:opacity-50 transition"
        >
          {saving ? "Guardando…" : inspection ? "Guardar cambios" : "Crear inspección"}
        </button>
      </div>
    </form>
  );
}
