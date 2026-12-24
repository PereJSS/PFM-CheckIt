// Campo con su etiqueta, su ayuda y su error unidos para el lector de pantalla. `como`: input,
// textarea o select. Los formularios van con noValidate: el aviso del navegador sale en su
// idioma, de uno en uno, y desaparece solo
const BASE =
  "w-full rounded-lg border border-slate-500 px-3 py-2 text-sm text-slate-800 bg-white placeholder:text-slate-500 focus:outline-hidden focus:ring-2 focus:ring-brand-600 aria-invalid:border-red-600 disabled:opacity-50";

export function CampoFormulario({
  id,
  etiqueta,
  error,
  ayuda,
  obligatorio = false,
  como: Control = "input",
  antes,
  className = "",
  ...props
}) {
  const descritoPor = [ayuda && `${id}-ayuda`, error && `${id}-error`].filter(Boolean).join(" ");
  return (
    <div className={className}>
      <label htmlFor={id} className="block text-xs font-medium text-slate-600 mb-1">
        {etiqueta}
        {obligatorio && (
          <span aria-hidden="true" className="text-red-600">
            {" "}
            *
          </span>
        )}
      </label>
      {antes}
      <Control
        id={id}
        {...props}
        aria-required={obligatorio || undefined}
        aria-invalid={error ? "true" : undefined}
        aria-describedby={descritoPor || undefined}
        className={BASE}
      />
      {ayuda && (
        <p id={`${id}-ayuda`} className="mt-1 text-xs text-slate-600">
          {ayuda}
        </p>
      )}
      {error && <ErrorCampo id={`${id}-error`}>{error}</ErrorCampo>}
    </div>
  );
}

// El aviso de un campo, también para grupos que no caben en CampoFormulario (casillas)
export function ErrorCampo({ id, children }) {
  return (
    <p id={id} className="mt-1 text-sm text-red-700">
      <span aria-hidden="true">⚠ </span>
      {children}
    </p>
  );
}

// Lo que no es de un campo (sin conexión, fallo del servidor…). Recibe el foco si no hay ninguno
export function ErrorGeneral({ children, className = "mt-3" }) {
  if (!children) return null;
  return (
    <p role="alert" tabIndex={-1} data-error-general className={`text-sm text-red-700 focus:outline-hidden ${className}`}>
      <span aria-hidden="true">⚠ </span>
      {children}
    </p>
  );
}
