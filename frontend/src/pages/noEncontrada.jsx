import { Link } from "react-router-dom";
import { useTituloPagina } from "../hooks/useTituloPagina";
import { getAccessToken } from "../services/authStorage";

const CLASE_ENLACE =
  "inline-flex items-center justify-center min-h-11 px-4 rounded-lg font-semibold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-600";

// Dirección desconocida. En la web, Vercel la sirve además con un 404 de verdad (404.html)
export default function NoEncontrada() {
  useTituloPagina("Página no encontrada");
  const conSesion = Boolean(getAccessToken());

  return (
    <main className="min-h-screen bg-slate-50 flex flex-col items-center justify-center gap-4 p-4 text-center">
      <p className="text-3xl font-bold tracking-tight text-slate-900">CheckIt</p>
      <h1 className="text-xl font-semibold text-slate-800">Esta página no existe</h1>
      <p className="max-w-md text-slate-600">
        Puede que la dirección esté mal escrita o que el enlace sea antiguo.
      </p>
      <div className="flex flex-wrap justify-center gap-3">
        {/* «/» lleva a cada rol a su pantalla */}
        <Link to={conSesion ? "/" : "/login"} className={`${CLASE_ENLACE} bg-brand-700 text-white hover:bg-brand-800`}>
          {conSesion ? "Volver a CheckIt" : "Iniciar sesión"}
        </Link>
        <Link to="/verificar" className={`${CLASE_ENLACE} border border-slate-500 text-slate-800 hover:bg-slate-100`}>
          Verificar una foto
        </Link>
      </div>
    </main>
  );
}
