import { Component, useEffect, useRef } from "react";

// Si una pantalla falla al pintarse, React la desmonta entera y el operario se queda con la
// pantalla en blanco. Esto la sustituye por un aviso con salida.
// No envía nada a Sentry: React pasa el error a onCaughtError de createRoot (main.jsx), que ya
// lo envía (o, sin Sentry, lo saca en la consola). Sentry.ErrorBoundary lo enviaría dos veces.
const BOTON =
  "min-h-11 px-4 rounded-lg font-semibold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-600";

function PantallaDeError({ reintentar }) {
  const titulo = useRef(null);
  // Al aparecer: para que el lector de pantalla lo anuncie y el teclado parta de aquí
  useEffect(() => {
    titulo.current?.focus();
  }, []);
  return (
    <main className="min-h-screen bg-slate-50 flex flex-col items-center justify-center gap-4 p-4 text-center">
      {/* Además del foco: TalkBack no siempre lee el párrafo que sigue al título enfocado */}
      <div role="alert" className="flex flex-col items-center gap-4">
        <h1 ref={titulo} tabIndex={-1} className="text-lg font-semibold text-slate-900 focus:outline-hidden">
          Algo ha fallado en esta pantalla
        </h1>
        <p className="text-slate-700 max-w-md">
          Las fotos pendientes de subir se conservan en este dispositivo. Prueba otra vez; si sigue fallando,
          recarga la página (se pierde lo que no estuviera guardado).
        </p>
      </div>
      <div className="flex flex-wrap justify-center gap-3">
        <button type="button" onClick={reintentar} className={`${BOTON} bg-brand-700 text-white hover:bg-brand-800`}>
          Reintentar
        </button>
        <button
          type="button"
          onClick={() => window.location.reload()}
          className={`${BOTON} border border-slate-300 bg-white text-slate-800 hover:bg-slate-100`}
        >
          Recargar la página
        </button>
      </div>
    </main>
  );
}

export default class LimiteDeErrores extends Component {
  state = { fallo: false, recargar: false };

  static getDerivedStateFromError(error) {
    // recargar: no se descargó el archivo de una pantalla (App.jsx); pintar otra vez no basta
    return { fallo: true, recargar: Boolean(error?.recargar) };
  }

  // null: sin fallo no hay nada que actualizar (cada vuelta atrás llamaría aquí)
  volverAPintar = () => this.setState((estado) => (estado.fallo ? { fallo: false } : null));

  reintentar = () => (this.state.recargar ? window.location.reload() : this.volverAPintar());

  // Está fuera del router: si el operario vuelve atrás con el navegador, que vea esa pantalla
  componentDidMount() {
    window.addEventListener("popstate", this.volverAPintar);
  }

  componentWillUnmount() {
    window.removeEventListener("popstate", this.volverAPintar);
  }

  render() {
    if (!this.state.fallo) return this.props.children;
    return <PantallaDeError reintentar={this.reintentar} />;
  }
}
