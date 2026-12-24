// Botones de la app del operario: se pulsan con el pulgar, a veces al sol o con guantes.
// `lg` (56 px) para la acción principal de la pantalla; `md` (48 px) para el resto.
const VARIANTS = {
  primary: "border-brand-700 bg-brand-700 text-white hover:bg-brand-800 hover:border-brand-800",
  secondary: "border-brand-700 bg-white text-brand-700 hover:bg-brand-50",
  neutral: "border-slate-500 bg-white text-slate-900 hover:bg-slate-50",
  danger: "border-slate-500 bg-white text-red-800 hover:bg-red-50",
};
const SIZES = { lg: "min-h-14 text-[17px]", md: "min-h-12 text-[15px]" };

export default function Button({ variant = "primary", size = "md", className = "", type = "button", ...props }) {
  return (
    <button
      type={type}
      className={`inline-flex items-center justify-center gap-2 rounded-xl border-2 px-4 py-2 font-semibold leading-tight transition focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-brand-600 focus-visible:ring-offset-2 disabled:cursor-not-allowed disabled:border-slate-300 disabled:bg-slate-200 disabled:text-slate-600 ${VARIANTS[variant]} ${SIZES[size]} ${className}`}
      {...props}
    />
  );
}
