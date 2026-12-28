// Entrada y salida (ADR-008). Las reglas copian las del servidor (check_in_out.py), que es quien decide
export const CHECK_IN = "CHECK_IN";
export const CHECK_OUT = "CHECK_OUT";

const LABELS = { [CHECK_IN]: "Entrada", [CHECK_OUT]: "Salida" };

// null si no está especificado, o si es un tipo que esta versión no conoce
export const kindLabel = (kind) => (Object.hasOwn(LABELS, kind ?? "") ? LABELS[kind] : null);

// Las inspecciones con las que se puede comparar una salida, de la más reciente a la más antigua:
// completadas, de la misma propiedad y anteriores. Sin `inspectionId`, para una que aún no existe
export const baselineCandidates = (inspections, propiedadId, inspectionId = Infinity) =>
  inspections
    .filter((i) => i.propiedad === propiedadId && i.estado === "COMPLETADA" && i.id < inspectionId)
    .sort((a, b) => b.id - a.id);
