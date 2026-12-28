import { CHECK_IN, kindLabel } from "../utils/inspectionKind";

// Etiqueta «Entrada» o «Salida». Sin tipo no pinta nada
export default function KindBadge({ kind, className = "" }) {
  const label = kindLabel(kind);
  if (!label) return null;
  const color = kind === CHECK_IN ? "bg-sky-50 text-sky-800 ring-sky-200" : "bg-violet-50 text-violet-800 ring-violet-200";
  return (
    <span className={`relative inline-flex shrink-0 items-center rounded-md px-2 py-0.5 text-xs font-semibold ring-1 ${color} ${className}`}>
      <span className="sr-only">Tipo: </span>
      {label}
    </span>
  );
}
