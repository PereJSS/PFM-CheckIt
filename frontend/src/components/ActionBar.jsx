// Barra de acciones al alcance del pulgar: pegada al borde inferior de la pantalla. Tiene
// que ser hija directa de un <main> en columna que ocupe el alto. En pantallas muy bajas (móvil
// apaisado, zoom del 400 %) no se pega: taparía el contenido.
export default function ActionBar({ children }) {
  return (
    <div data-action-bar className="-mx-4 mt-auto flex flex-col gap-2 border-t border-slate-300 bg-white px-4 pt-3 pb-5 [@media(min-height:30rem)]:sticky [@media(min-height:30rem)]:bottom-0">
      {children}
    </div>
  );
}
