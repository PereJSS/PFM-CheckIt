import Icon from "./Icon";

// Tira de miniaturas de las fotos hechas en este móvil, con el estado de cada una en la
// cola. El estado va en texto (nombre accesible y etiqueta), no solo en color.
const ESTADOS = {
  pendiente: { texto: "guardada en el móvil", etiqueta: "En el móvil", clase: "bg-slate-700 text-white" },
  subiendo: { texto: "subiendo", etiqueta: "Subiendo…", clase: "bg-brand-700 text-white" },
  subida: { texto: "subida", etiqueta: "✓ Subida", clase: "bg-emerald-700 text-white" },
  rechazada: { texto: "rechazada", etiqueta: "Rechazada", clase: "bg-red-700 text-white" },
};

export default function TiraFotos({ fotos, etiqueta }) {
  if (!fotos?.length) return null;
  return (
    // role=list explícito: sin estilos de lista, Safari/VoiceOver deja de anunciarla
    <ul role="list" aria-label={etiqueta} className="flex flex-wrap gap-2">
      {fotos.map((foto, i) => {
        const estado = ESTADOS[foto.estado] || ESTADOS.pendiente;
        const nombre = `Foto ${i + 1}: ${estado.texto}${foto.estado === "rechazada" && foto.motivo ? `. ${foto.motivo}` : ""}`;
        return (
          <li
            key={foto.id}
            title={foto.estado === "rechazada" ? foto.motivo : undefined}
            className="relative w-20 h-20 rounded-xl overflow-hidden border border-slate-500 bg-slate-100"
          >
            {foto.url ? (
              <img src={foto.url} alt={nombre} className="w-full h-full object-cover" />
            ) : (
              // Sin miniatura (navegador sin soporte): icono con el mismo nombre
              <span role="img" aria-label={nombre} className="flex size-full justify-center pt-3 text-slate-600">
                <Icon name="camera" className="size-7" />
              </span>
            )}
            <span
              aria-hidden="true"
              className={`absolute bottom-0 inset-x-0 px-1 py-0.5 text-xs leading-tight font-semibold text-center ${estado.clase}`}
            >
              {estado.etiqueta}
            </span>
          </li>
        );
      })}
    </ul>
  );
}
