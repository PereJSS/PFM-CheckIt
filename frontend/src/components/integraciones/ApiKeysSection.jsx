import { useRef, useState } from "react";
import api from "../../services/api";
import ScrollArea from "../ScrollArea";
import { useErroresFormulario } from "../../hooks/useErroresFormulario";
import { erroresDelServidor, validarApiKey } from "../../services/validacionFormularios";
import { CampoFormulario, ErrorGeneral } from "../CampoFormulario";
import SecretoUnaVez from "./SecretoUnaVez";
import useListado from "./useListado";
import {
  ALERT_ERROR,
  BADGE,
  BTN_PRIMARY,
  BTN_SUBMIT,
  CARD,
  COLOR,
  FORM_CARD,
  LINK_PELIGRO,
  TD,
  TH,
  VACIO,
  formatFecha,
  mensajeError,
} from "./estilos";

// Gestión de API keys (GET/POST /integraciones/api-keys/, DELETE .../<id>/ para
// revocar y DELETE .../<id>/eliminar/ para borrar una ya revocada).
// Las revocadas se ocultan por defecto (?revocadas=0).
export default function ApiKeysSection() {
  const [mostrarRevocadas, setMostrarRevocadas] = useState(false);
  const {
    datos: claves,
    cargando,
    error,
    recargar,
  } = useListado(
    "/integraciones/api-keys/",
    mostrarRevocadas ? "" : "revocadas=0",
    "No se pudieron cargar las API keys.",
  );

  const [showForm, setShowForm] = useState(false);
  const [nombre, setNombre] = useState("");
  const { errores: formErrors, formRef, mostrarErrores, quitarError, limpiarErrores } = useErroresFormulario();
  const [saving, setSaving] = useState(false);
  const [revocando, setRevocando] = useState(null);
  const [eliminando, setEliminando] = useState(null);
  const [accionError, setAccionError] = useState(null);
  const botonNuevaRef = useRef(null);

  // Clave en claro recién creada. Solo en memoria: nunca en storage.
  const [claveNueva, setClaveNueva] = useState(null);

  const handleSubmit = async (e) => {
    e.preventDefault();
    const motivos = validarApiKey({ nombre });
    if (Object.keys(motivos).length) return mostrarErrores(motivos);
    limpiarErrores();
    setSaving(true);
    try {
      const { data } = await api.post("/integraciones/api-keys/", {
        nombre: nombre.trim(),
      });
      setClaveNueva({ nombre: data.nombre, clave: data.clave });
      setNombre("");
      setShowForm(false);
      recargar();
    } catch (err) {
      mostrarErrores(erroresDelServidor(err, ["nombre"]));
    } finally {
      setSaving(false);
    }
  };

  const handleRevocar = async (k) => {
    if (
      !window.confirm(
        `¿Revocar la API key "${k.nombre}"? Los sistemas que la usen dejarán de poder enviar eventos. Esta acción no se puede deshacer.`,
      )
    )
      return;
    setAccionError(null);
    setRevocando(k.id);
    try {
      await api.delete(`/integraciones/api-keys/${k.id}/`);
      recargar();
    } catch (err) {
      setAccionError(
        mensajeError(err, "No se pudo revocar la API key. Inténtalo de nuevo."),
      );
    } finally {
      setRevocando(null);
    }
  };

  const handleEliminar = async (k) => {
    if (
      !window.confirm(
        `¿Eliminar la API key revocada "${k.nombre}"? Desaparecerá del listado; los eventos que recibió se conservan.`,
      )
    )
      return;
    setAccionError(null);
    setEliminando(k.id);
    try {
      await api.delete(`/integraciones/api-keys/${k.id}/eliminar/`);
      recargar();
    } catch (err) {
      setAccionError(
        mensajeError(err, "No se pudo eliminar la API key. Inténtalo de nuevo."),
      );
    } finally {
      setEliminando(null);
    }
  };

  const cerrarAviso = () => {
    setClaveNueva(null);
    botonNuevaRef.current?.focus();
  };

  const mensajeAlerta = error || accionError;

  return (
    <section aria-labelledby="titulo-api-keys" className="mb-12">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2
            id="titulo-api-keys"
            className="text-lg font-semibold text-slate-900"
          >
            API keys
          </h2>
          <p className="mt-1 text-sm text-slate-500">
            Claves con las que tu PMS se autentica al enviar eventos a CheckIt.
          </p>
          <label className="mt-2 inline-flex items-center gap-2 text-xs text-slate-500">
            <input
              type="checkbox"
              checked={mostrarRevocadas}
              onChange={(e) => setMostrarRevocadas(e.target.checked)}
              className="size-6 shrink-0 rounded"
            />
            Mostrar revocadas
          </label>
        </div>
        <button
          ref={botonNuevaRef}
          type="button"
          aria-expanded={showForm}
          aria-controls="form-api-key"
          onClick={() => {
            setShowForm((v) => !v);
            limpiarErrores();
            setNombre("");
          }}
          className={BTN_PRIMARY}
        >
          {showForm ? "Cancelar" : "+ Nueva API key"}
        </button>
      </div>

      {/* Anuncio sin el valor del secreto; la región existe siempre para que se lea. */}
      <p role="status" className="sr-only">
        {claveNueva ? "API key creada" : ""}
      </p>

      {claveNueva && (
        <SecretoUnaVez
          key={claveNueva.clave}
          titulo={`API key "${claveNueva.nombre}" creada`}
          valor={claveNueva.clave}
          onCerrar={cerrarAviso}
        />
      )}

      {showForm && (
        <form
          id="form-api-key"
          ref={formRef}
          onSubmit={handleSubmit}
          noValidate
          className={FORM_CARD}
        >
          <h3 className="text-base font-semibold text-slate-800 mb-4">
            Crear API key
          </h3>
          <CampoFormulario
            id="api-key-nombre"
            etiqueta="Nombre descriptivo"
            obligatorio
            value={nombre}
            error={formErrors.nombre}
            onChange={(e) => {
              setNombre(e.target.value);
              quitarError("nombre");
            }}
            placeholder="Guesty producción"
          />
          <ErrorGeneral>{formErrors.general}</ErrorGeneral>
          <div className="mt-4 flex justify-end">
            <button type="submit" disabled={saving} className={BTN_SUBMIT}>
              {saving ? "Creando…" : "Crear API key"}
            </button>
          </div>
        </form>
      )}

      {mensajeAlerta && (
        <div role="alert" className={ALERT_ERROR}>
          {mensajeAlerta}
        </div>
      )}

      <div className={CARD} aria-busy={cargando}>
        {cargando && claves.length === 0 ? (
          <p className={VACIO}>Cargando API keys…</p>
        ) : claves.length === 0 ? (
          !error && (
            <p className={VACIO}>
              {mostrarRevocadas
                ? "Aún no tienes API keys. Crea una para conectar tu PMS."
                : "No tienes API keys activas. Crea una para conectar tu PMS."}
            </p>
          )
        ) : (
          <ScrollArea label="Tabla de claves de API">
            <table role="table" className="card-table min-w-full text-sm">
              <thead role="rowgroup">
                <tr role="row" className="border-b border-slate-200 bg-slate-50">
                  <th role="columnheader" className={TH}>Nombre</th>
                  <th role="columnheader" className={TH}>Prefijo</th>
                  <th role="columnheader" className={TH}>Creada</th>
                  <th role="columnheader" className={TH}>Último uso</th>
                  <th role="columnheader" className={TH}>Estado</th>
                  <th role="columnheader" className={`${TH} w-28`}>Acciones</th>
                </tr>
              </thead>
              <tbody role="rowgroup" className="divide-y divide-slate-100">
                {claves.map((k) => (
                  <tr role="row" key={k.id} className="hover:bg-slate-50 transition">
                    <td role="cell" className={`${TD} font-medium text-slate-800`}>
                      {k.nombre}
                    </td>
                    <td role="cell" data-label="Prefijo" className={`${TD} font-mono text-xs text-slate-500`}>
                      ck_{k.prefijo}_…
                    </td>
                    <td role="cell" data-label="Creada" className={`${TD} text-slate-500`}>
                      {formatFecha(k.creada)}
                    </td>
                    <td role="cell" data-label="Último uso" className={`${TD} text-slate-500`}>
                      {k.ultimo_uso ? formatFecha(k.ultimo_uso) : "Nunca"}
                    </td>
                    <td role="cell" data-label="Estado" className={TD}>
                      <span
                        className={`${BADGE} ${k.revocada ? COLOR.rojo : COLOR.verde}`}
                      >
                        {k.revocada ? "Revocada" : "Activa"}
                      </span>
                    </td>
                    <td role="cell" data-label="Acciones" className={TD}>
                      {k.revocada ? (
                        <button
                          type="button"
                          onClick={() => handleEliminar(k)}
                          disabled={eliminando === k.id}
                          aria-label={`Eliminar la API key revocada ${k.nombre}`}
                          className={LINK_PELIGRO}
                        >
                          {eliminando === k.id ? "Eliminando…" : "Eliminar"}
                        </button>
                      ) : (
                        <button
                          type="button"
                          onClick={() => handleRevocar(k)}
                          disabled={revocando === k.id}
                          aria-label={`Revocar la API key ${k.nombre}`}
                          className={LINK_PELIGRO}
                        >
                          {revocando === k.id ? "Revocando…" : "Revocar"}
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </ScrollArea>
        )}
      </div>
    </section>
  );
}
