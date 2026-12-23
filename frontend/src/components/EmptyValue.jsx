// Valor que falta en una tabla: a la vista, un guion; para el lector de pantalla, palabras
// (el guion suelto no se lee o suena a «raya»). `relative`: sr-only es absolute y, sin un
// ancestro posicionado, el overflow de la tabla no lo recorta y ensancha la página en el móvil
export default function EmptyValue({ label = "Sin dato" }) {
  return (
    <span className="relative">
      <span aria-hidden="true">—</span>
      <span className="sr-only">{label}</span>
    </span>
  );
}
