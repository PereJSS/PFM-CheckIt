import { useEffect, useRef, useState } from "react";
import api from "../services/api";
import { erroresDelServidor } from "../services/validacionFormularios";
import { useErroresFormulario } from "../hooks/useErroresFormulario";
import { CHECK_IN, CHECK_OUT, baselineCandidates, kindLabel } from "../utils/inspectionKind";
import { CampoFormulario, ErrorGeneral } from "./CampoFormulario";

const describeInspection = (i) =>
  [`#${i.id}`, new Date(i.fecha_creacion).toLocaleDateString("es-ES"), kindLabel(i.kind)].filter(Boolean).join(" · ");

// Con getRandomValues y no randomUUID, que no existe si se abre por http desde otro equipo de la red
const newKey = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");

// Alta de una inspección o, con `inspection`, edición de una abierta: operario, tipo y referencia.
// `inspections` es null mientras no haya cargado el listado. Al cambiar de inspección, montar otro (key).
// - onSaved(respuesta, abierto): `abierto` es false si el formulario ya no estaba al llegar la respuesta;
//   `respuesta` es null si no había nada que guardar.
// - onRejected(motivo): `motivo`, solo si el formulario ya no está para enseñarlo.
export default function AssignInspectionForm({
  inspection = null,
  inspections,
  propiedades,
  operarios,
  onSaved,
  onRejected,
  onCancel,
}) {
  const [form, setForm] = useState({
    propiedad: inspection?.propiedad ?? "",
    operario: inspection?.operario ?? "",
    kind: inspection?.kind ?? "",
  });
  // Referencia: id, o "" para ninguna; `proposed` si la ha puesto el panel. Queda fija al enseñarla:
  // el listado se recarga solo y no puede cambiarla justo antes de guardar. null: aún sin calcular
  const initialBaseline =
    inspection?.kind === CHECK_OUT ? { id: inspection.baseline ?? "", proposed: false } : null;
  const [choice, setChoice] = useState(initialBaseline);
  // Lo elegido antes de cargar el listado (choice null) se propone con el primero que llegue. No se
  // guarda en `choice`: el reintento de un alta sin confirmar la vería cambiada y mandaría otros datos
  const [firstInspections, setFirstInspections] = useState(inspections);
  if (!firstInspections && inspections) setFirstInspections(inspections);
  const [saving, setSaving] = useState(false);
  const { errores, formRef, mostrarErrores, quitarError, limpiarErrores } = useErroresFormulario();

  // Al editar, el botón está en la tabla: el foco sube al formulario que acaba de aparecer
  const title = useRef(null);
  useEffect(() => {
    if (inspection) title.current?.focus();
  }, [inspection]);

  // La respuesta puede llegar con el formulario ya cerrado, o abierto para otra inspección
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  // Una por apertura: si la respuesta se pierde, reintentar devuelve la ya creada en vez de crear otra
  const [idempotencyKey, setIdempotencyKey] = useState(newKey);
  // Alta enviada que no se sabe si llegó: { form, choice, payload }
  const unconfirmed = useRef(null);

  const isCheckOut = form.kind === CHECK_OUT;
  const candidates = baselineCandidates(inspections ?? [], form.propiedad, inspection?.id);
  const latestOf = (list, propiedad) => ({
    id: baselineCandidates(list ?? [], propiedad, inspection?.id)[0]?.id ?? "",
    proposed: true,
  });
  const propose = (propiedad) => (inspections ? latestOf(inspections, propiedad) : null);
  const { id: baseline, proposed } = choice ?? latestOf(firstInspections, form.propiedad);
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
        const backToInitial = name === "kind" && initialBaseline && value === inspection.kind;
        setChoice(backToInitial ? initialBaseline : propose(name === "propiedad" ? value : form.propiedad));
        quitarError("baseline");
      }
    },
  });

  const needsOperario = !inspection || Boolean(inspection.operario);
  const validate = () => ({
    ...(form.propiedad === "" && { propiedad: "Selecciona una propiedad." }),
    // Las que crea el PMS nacen sin operario: se puede corregir su tipo sin asignarla aún
    ...(form.operario === "" && needsOperario && { operario: "Selecciona un operario." }),
  });

  const buildPayload = () => {
    const values = { ...form, operario: form.operario || null, kind: form.kind || null };
    // Se manda lo que se ve, también «ninguna». Sin el listado no se sabe cuál es la última: la pone el servidor
    if (!isCheckOut) values.baseline = null;
    else if (inspections) values.baseline = baseline || null;
    if (!inspection) return { ...values, estado: "PENDIENTE" };
    // Al editar, solo lo que cambia: no pisa lo que otro haya cambiado entretanto. El tipo y la
    // referencia van juntos: una entrada con la referencia que otro acaba de poner se rechazaría
    const changed = (name) => values[name] !== (inspection[name] ?? null);
    return Object.fromEntries(
      Object.entries(values).filter(([name]) => changed(name) || (name === "baseline" && changed("kind"))),
    );
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (saving) return;
    const problems = validate();
    if (Object.keys(problems).length) return mostrarErrores(problems);
    limpiarErrores();
    // Si el usuario no ha cambiado nada, el reintento manda lo mismo aunque el listado haya cargado
    // entretanto: con otros datos, la clave daría 409 en vez de la inspección ya creada
    const last = unconfirmed.current;
    const payload = last && last.form === form && last.choice === choice ? last.payload : buildPayload();
    if (Object.keys(payload).length === 0) return onSaved(null, true);
    setSaving(true);
    let res;
    try {
      res = inspection
        ? await api.patch(`/inspecciones/${inspection.id}/`, payload)
        : await api.post("/inspecciones/", payload, { headers: { "Idempotency-Key": idempotencyKey } });
    } catch (err) {
      if (!mounted.current) return onRejected(erroresDelServidor(err, []).general);
      setSaving(false);
      const status = err.response?.status;
      unconfirmed.current = !inspection && (!status || status >= 500) ? { form, choice, payload } : null;
      // La clave ya está gastada con otros datos: con ella, todo intento posterior daría 409
      if (status === 409) setIdempotencyKey(newKey());
      // Solo los campos a la vista: el motivo de uno oculto sale en el aviso general
      const visible = ["operario", "kind", !inspection && "propiedad", isCheckOut && "baseline"].filter(Boolean);
      mostrarErrores(erroresDelServidor(err, visible));
      // Puede que la hayan completado o reabierto entretanto: que la tabla lo enseñe
      return onRejected();
    }
    onSaved(res.data, mounted.current);
  };

  let baselineHelp = null;
  if (!inspections) baselineHelp = "Se elegirá la última inspección completada de la propiedad.";
  else if (form.propiedad === "") baselineHelp = "Selecciona antes la propiedad.";
  else if (candidates.length === 0) baselineHelp = "La propiedad no tiene inspecciones anteriores completadas.";
  else if (proposed && baseline !== "") baselineHelp = "Propuesta: la última inspección completada de la propiedad.";

  return (
    <form
      ref={formRef}
      noValidate
      onSubmit={handleSubmit}
      className="mb-8 bg-white border border-slate-200 rounded-xl p-4 sm:p-6 shadow-sm"
    >
      <h2 id="inspeccion-form-titulo" ref={title} tabIndex={-1} className="text-base font-semibold text-slate-800 mb-4 [overflow-wrap:anywhere] focus:outline-hidden">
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
        <CampoFormulario como="select" etiqueta="Operario" obligatorio={needsOperario} {...field("operario")}>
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
              setChoice({ id: e.target.value === "" ? "" : Number(e.target.value), proposed: false });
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
      <div className="mt-4 flex flex-wrap justify-end gap-3">
        <button
          type="button"
          onClick={onCancel}
          className="min-h-11 px-4 py-2 rounded-lg text-sm font-semibold text-slate-700 ring-1 ring-slate-300 hover:bg-slate-50 transition"
        >
          Cancelar
        </button>
        <button
          type="submit"
          // Sin `disabled`: el botón tiene el foco y se perdería. handleSubmit ignora el segundo envío
          aria-disabled={saving || undefined}
          className="min-h-11 px-5 py-2 rounded-lg bg-brand-700 text-white text-sm font-semibold hover:bg-brand-800 aria-disabled:opacity-50 transition"
        >
          {saving ? "Guardando…" : inspection ? "Guardar cambios" : "Crear inspección"}
        </button>
      </div>
    </form>
  );
}
