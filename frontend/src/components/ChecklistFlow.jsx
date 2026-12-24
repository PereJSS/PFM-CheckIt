import { useEffect, useMemo, useRef, useState } from "react";
import { limpiarDescripcion, motivoDescripcionNoValida } from "../services/formularioEvidencia";
import { RESULTADOS, progreso } from "../services/checklists";
import Button from "./Button";
import Icon from "./Icon";
import TiraFotos from "./TiraFotos";

// Marcado: color y ✓ (el color no es la única señal); tonos 700 para el contraste del texto
const MARCADO = {
  OK: "bg-emerald-700 text-white border-emerald-700",
  DANO: "bg-red-700 text-white border-red-700",
  NO_APLICA: "bg-slate-700 text-white border-slate-700",
};
const FOCO = "focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2";

function Punto({ punto, estancia, fotosPendientes, fotosLocales = [], onMarcar, onFoto, deshabilitado }) {
  const guardada = punto.nota || "";
  const [nota, setNota] = useState(guardada);
  // Si cambia la nota guardada, el campo la sigue: tras deshacer una marca no queda texto que
  // no se guardó. No se hace con una `key`: volver a crear el punto al salir del campo
  // borraba el botón que se estaba tocando, y el toque y el foco se perdían
  const [ultimaGuardada, setUltimaGuardada] = useState(guardada);
  if (guardada !== ultimaGuardada) {
    setUltimaGuardada(guardada);
    setNota(guardada);
  }
  // Misma regla que el servidor: los invisibles se quitan (avisando) y el tope se mira al salir
  const [notaLimpiada, setNotaLimpiada] = useState(false);
  const [errorNota, setErrorNota] = useState(null);
  const fotos = (punto.evidencias?.length || 0) + (fotosPendientes[punto.id] || 0);
  const tituloId = `punto-${punto.id}`;
  const fotosId = `punto-${punto.id}-fotos`;
  const notaId = `nota-${punto.id}`;
  const faltaFoto = fotos === 0 && punto.resultado === "DANO";

  return (
    <li>
      <div role="group" aria-labelledby={tituloId} aria-describedby={fotosId}
        className="flex flex-col gap-3 rounded-xl border border-slate-300 bg-white p-4">
        <div className="flex items-start justify-between gap-2">
          <h3 id={tituloId} className="text-[17px] leading-snug font-semibold text-slate-900">
            {punto.texto}
          </h3>
          {punto.requiere_foto && (
            <span className="shrink-0 rounded-md bg-amber-100 px-2 py-1 text-[13px] font-semibold text-amber-900">
              Foto obligatoria
            </span>
          )}
        </div>

        <div className="grid grid-cols-3 gap-2">
          {RESULTADOS.map((r) => {
            const activo = punto.resultado === r.valor;
            return (
              <button
                key={r.valor}
                type="button"
                aria-pressed={activo}
                disabled={deshabilitado}
                onClick={() => onMarcar(punto, { resultado: r.valor })}
                className={`min-h-13 px-1 py-2 rounded-xl border-2 text-[15px] leading-tight font-semibold disabled:opacity-40 ${FOCO} ${
                  activo ? MARCADO[r.valor] : "bg-white text-slate-800 border-slate-500 hover:bg-slate-50"
                }`}
              >
                {activo && <span aria-hidden="true">✓ </span>}
                {r.etiqueta}{" "}
                <span className="sr-only">— {punto.texto}</span>
              </button>
            );
          })}
        </div>

        <div>
          <label htmlFor={notaId} className="mb-1 block text-[15px] font-semibold text-slate-900">
            Nota (opcional)
          </label>
          {/* Sin maxLength: cuenta un emoji como dos; el tope lo mira motivoDescripcionNoValida */}
          <textarea
            id={notaId}
            value={nota}
            disabled={deshabilitado}
            aria-invalid={errorNota ? "true" : undefined}
            aria-describedby={
              [errorNota && `${notaId}-error`, notaLimpiada && `${notaId}-limpiada`].filter(Boolean).join(" ") ||
              undefined
            }
            onChange={(e) => {
              const texto = limpiarDescripcion(e.target.value);
              if (texto !== e.target.value) setNotaLimpiada(true);
              setNota(texto);
              // El error sigue al texto: corregido, se va sin esperar a salir del campo
              if (errorNota) setErrorNota(motivoDescripcionNoValida(texto));
            }}
            onBlur={() => {
              // El error se recalcula siempre: también se va si se deshace hasta lo guardado
              const motivo = motivoDescripcionNoValida(nota);
              setErrorNota(motivo);
              if (!motivo && nota !== (punto.nota || "")) onMarcar(punto, { nota });
            }}
            className={`block min-h-16 w-full rounded-xl border border-slate-500 px-3 py-2 text-base text-slate-900 ${FOCO}`}
          />
          {/* Región cortés siempre montada: se anuncia sin cortar al control siguiente al tabular */}
          <div role="status">
            {errorNota && (
              <p id={`${notaId}-error`} className="mt-1 text-sm font-medium text-red-700">
                La nota no se ha guardado: {errorNota}
              </p>
            )}
            {notaLimpiada && (
              <p id={`${notaId}-limpiada`} className="mt-1 text-sm text-slate-700">
                Se han quitado caracteres invisibles que el servidor no acepta.
              </p>
            )}
          </div>
        </div>

        <div className="flex items-center justify-between gap-2">
          <p id={fotosId} aria-live="polite"
            className={`text-[15px] ${faltaFoto ? "text-red-700 font-semibold" : "text-slate-600"}`}>
            {faltaFoto ? "Falta una foto del daño." : fotos === 1 ? "1 foto" : `${fotos} fotos`}
          </p>
          <Button variant="secondary" disabled={deshabilitado} onClick={() => onFoto(punto, estancia.nombre)}>
            <Icon name="camera" />
            <span>
              Añadir foto <span className="sr-only">a {punto.texto}</span>
            </span>
          </Button>
        </div>
        <TiraFotos etiqueta={`Fotos de ${punto.texto} hechas en este móvil`} fotos={fotosLocales} />
      </div>
    </li>
  );
}

// Checklist de la inspección (#19): estancias con su progreso y, dentro, cada punto con
// OK / Daño / No aplica, nota y foto. Quien guarda (en línea o en el móvil) es el padre, que
// también lleva la estancia abierta (roomId): el botón de volver va en su barra de acciones.
export default function ChecklistFlow({
  checklist,
  fotosPendientes = {},
  fotosLocales = [],
  onMarcar,
  onFoto,
  roomId: estanciaId = null,
  onRoomChange: setEstanciaId,
  deshabilitado = false,
}) {
  // Al entrar o salir de una estancia el botón pulsado desaparece: el foco va al título
  // de la estancia, o de vuelta al botón de la estancia que se dejó
  const tituloEstancia = useRef(null);
  const botonesEstancia = useRef({});
  const ultimaEstancia = useRef(null);
  const estancia = checklist.estancias.find((e) => e.id === estanciaId);
  // Fotos del móvil agrupadas por punto una sola vez por render
  const fotosPorPunto = useMemo(() => {
    const mapa = new Map();
    for (const f of fotosLocales) {
      if (f.punto == null) continue;
      if (!mapa.has(f.punto)) mapa.set(f.punto, []);
      mapa.get(f.punto).push(f);
    }
    return mapa;
  }, [fotosLocales]);

  useEffect(() => {
    if (estanciaId != null) tituloEstancia.current?.focus();
    else if (ultimaEstancia.current != null) botonesEstancia.current[ultimaEstancia.current]?.focus();
  }, [estanciaId]);

  if (!estancia) {
    return (
      <section aria-labelledby="checklist-titulo" className="flex flex-col gap-2">
        <h2 id="checklist-titulo" className="text-lg font-bold text-slate-900">
          Checklist · {checklist.plantilla_nombre}
        </h2>
        <ul className="flex flex-col gap-2">
          {checklist.estancias.map((e) => {
            const { marcados, total } = progreso(e);
            return (
              <li key={e.id}>
                <button
                  ref={(el) => {
                    botonesEstancia.current[e.id] = el;
                  }}
                  type="button"
                  onClick={() => {
                    ultimaEstancia.current = e.id;
                    setEstanciaId(e.id);
                  }}
                  className={`flex min-h-16 w-full items-center gap-3 rounded-xl border border-slate-300 bg-white px-4 py-3 text-left transition hover:border-brand-600 ${FOCO}`}
                >
                  <span className="min-w-0 flex-1 text-[17px] font-semibold text-slate-900 [overflow-wrap:anywhere]">{e.nombre}</span>
                  <span aria-hidden="true"
                    className={`text-[15px] font-semibold ${marcados === total ? "text-emerald-800" : "text-slate-600"}`}>
                    {marcados === total ? "✓ " : ""}{marcados}/{total}
                  </span>
                  <span className="sr-only">, {marcados} de {total} puntos marcados</span>
                  <Icon name="next" className="size-5 text-slate-500" />
                </button>
              </li>
            );
          })}
        </ul>
      </section>
    );
  }

  return (
    <section aria-labelledby="estancia-titulo" className="flex flex-col gap-3">
      <div className="flex items-baseline justify-between gap-3">
        <h2 id="estancia-titulo" ref={tituloEstancia} tabIndex={-1}
          className="min-w-0 text-2xl font-bold tracking-tight text-slate-900 [overflow-wrap:anywhere] focus:outline-hidden">
          {estancia.nombre}
        </h2>
        <p className="shrink-0 text-[15px] text-slate-600">
          {progreso(estancia).marcados} de {progreso(estancia).total} puntos
        </p>
      </div>
      <ul className="flex flex-col gap-3">
        {estancia.puntos.map((p) => (
          <Punto
            key={p.id}
            punto={p}
            estancia={estancia}
            fotosPendientes={fotosPendientes}
            fotosLocales={fotosPorPunto.get(p.id)}
            onMarcar={onMarcar}
            onFoto={onFoto}
            deshabilitado={deshabilitado}
          />
        ))}
      </ul>
    </section>
  );
}
