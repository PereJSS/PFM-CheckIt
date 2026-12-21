import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./index.css";
import App from "./App.jsx";
import LimiteDeErrores from "./components/LimiteDeErrores.jsx";
import { cargarTrazasTrasElArranque, iniciarSentry, manejadoresDeErrores } from "./observabilidad.js";

// Antes de montar la app, para ver también los errores del arranque. Sin DSN no hace nada
const conSentry = iniciarSentry({
  dsn: import.meta.env.VITE_SENTRY_DSN,
  entorno: import.meta.env.MODE,
  version: import.meta.env.VITE_VERCEL_GIT_COMMIT_SHA,
});

if (conSentry) cargarTrazasTrasElArranque();

// Punto de entrada del frontend: monta la app React en el contenedor #root.
// Con Sentry, los errores que React atrapa (o no) en los componentes también van allí
createRoot(document.getElementById("root"), manejadoresDeErrores(conSentry)).render(
  // StrictMode ayuda a detectar efectos secundarios y patrones inseguros en desarrollo.
  <StrictMode>
    {/* Si una pantalla falla al pintarse: aviso con Reintentar en vez de pantalla en blanco */}
    <LimiteDeErrores>
      <App />
    </LimiteDeErrores>
  </StrictMode>,
);
