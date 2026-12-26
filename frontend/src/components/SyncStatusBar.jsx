import { useEffect, useState } from "react";
import { useSyncStatus } from "../hooks/useSyncStatus";
import Icon from "./Icon";

const TONES = {
  ok: { icon: "check", className: "bg-emerald-50 text-emerald-900 border-emerald-200" },
  pending: { icon: "up", className: "bg-brand-50 text-brand-800 border-brand-200" },
  offline: { icon: "offline", className: "bg-amber-50 text-amber-900 border-amber-300" },
  problem: { icon: "alert", className: "bg-red-50 text-red-800 border-red-200" },
  checking: { icon: null, className: "bg-slate-100 text-slate-700 border-slate-200" },
};

const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

function describe({ counts, failed, online, busy }) {
  if (failed) return ["problem", "No se pudo comprobar lo guardado en el móvil"];
  if (!counts) return ["checking", "Comprobando lo guardado en el móvil…"];
  const { photos, marks, rejected } = counts;
  const queued = [photos > 0 && plural(photos, "foto", "fotos"), marks > 0 && plural(marks, "marca", "marcas")]
    .filter(Boolean)
    .join(" y ");
  // Siempre la última: la franja es entonces un botón, y dice para qué
  const review = rejected === 1 ? ": revísala" : ": revísalas";
  const rejectedShort = rejected > 0 && plural(rejected, "rechazada", "rechazadas") + review;
  if (!online) {
    const parts = [queued && `${queued} en el móvil`, busy && "guardando…", rejectedShort].filter(Boolean);
    return ["offline", ["Sin conexión", ...(parts.length ? parts : ["nada pendiente de subir"])].join(" · ")];
  }
  if (queued) return ["pending", [`${queued} por subir`, rejectedShort].filter(Boolean).join(" · ")];
  if (busy) return ["pending", ["Guardando…", rejectedShort].filter(Boolean).join(" · ")];
  if (rejected > 0) return ["problem", plural(rejected, "foto rechazada", "fotos rechazadas") + review];
  return ["ok", "Todo subido"];
}

// Franja bajo la cabecera del operario: siempre dice si su trabajo ya está en el servidor.
// Con fotos rechazadas es un botón: `onReviewRejected` lleva a ellas.
export default function SyncStatusBar({ refreshKey, onReviewRejected }) {
  const status = useSyncStatus(refreshKey);
  const [tone, text] = describe(status);
  // Al lector de pantalla se le anuncia la red y el fallo de lectura: cada foto y cada marca
  // ya tienen su propio aviso
  const [announcement, setAnnouncement] = useState("");
  useEffect(() => {
    const lost = () => setAnnouncement("Sin conexión.");
    const back = () => setAnnouncement("Conexión recuperada.");
    window.addEventListener("offline", lost);
    window.addEventListener("online", back);
    return () => {
      window.removeEventListener("offline", lost);
      window.removeEventListener("online", back);
    };
  }, []);
  const { icon, className } = TONES[tone];
  const hasRejected = !status.failed && status.counts?.rejected > 0;
  const content = (
    <>
      {icon && <Icon name={icon} />}
      {/* En su propio elemento: el texto cambia sin arrastrar el icono */}
      <span>{text}</span>
    </>
  );

  return (
    <div className={`border-y px-4 py-2 text-sm font-semibold ${className}`}>
      {hasRejected ? (
        <button
          type="button"
          onClick={onReviewRejected}
          className="mx-auto -my-2 flex w-full max-w-lg items-center gap-2 rounded-lg py-2 text-left underline underline-offset-4 focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-current"
        >
          {content}
        </button>
      ) : (
        <p className="mx-auto flex max-w-lg items-center gap-2">{content}</p>
      )}
      <p role="status" className="sr-only">
        {status.failed ? text : announcement}
      </p>
    </div>
  );
}
