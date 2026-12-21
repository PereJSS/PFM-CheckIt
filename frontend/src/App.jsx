import { useEffect, useMemo, useRef, useState } from "react";
import { BrowserRouter, Routes, Route, Navigate } from "react-router-dom";
import Login from "./pages/login";
import Register from "./pages/register";
import InspectionPage from "./pages/inspeccion";
import Verificar from "./pages/verificar";
import NoEncontrada from "./pages/noEncontrada";
import AvisoActualizacion from "./components/AvisoActualizacion";
import api from "./services/api";
import { clearAuthTokens, getAccessToken, getRolGuardado, guardarRol, guardarUsuarioId } from "./services/authStorage";

// El panel va en un archivo aparte: login, operario y verificación no lo esperan. La PWA lo
// precarga igualmente, así que sigue ahí sin red o si un despliegue borra el archivo antiguo.
// Sin React.lazy: con <Suspense> habría dos esperas seguidas y el foco no sabría cuándo entrar
const cargarAdmin = () => import("./pages/admin").then((modulo) => modulo.default);

const esAdmin = (rol) => rol === "ADMINISTRADOR" || rol === "ADMIN";

function Validando() {
  return (
    <div role="status" className="min-h-screen bg-slate-50 flex items-center justify-center text-sm text-slate-600">
      Validando sesión...
    </div>
  );
}

// Normaliza el rol para comparar sin depender de mayúsculas/espacios del backend.
function normalizeRole(role) {
  return String(role || "")
    .trim()
    .toUpperCase();
}

// Protege rutas por JWT y por rol para evitar entrar a vistas no permitidas.
// La pantalla son los children o, si va en un archivo aparte, lo que devuelva cargarPantalla.
function ProtectedRoute({ children, allowedRoles, cargarPantalla }) {
  // Si no hay token, no hace falta esperar validación remota.
  const token = getAccessToken();
  // Mientras consulta /auth/me, evita parpadeos o redirecciones prematuras.
  const [isLoading, setIsLoading] = useState(Boolean(token));
  // Rol resuelto desde backend para autorización fina por ruta.
  const [role, setRole] = useState(null);

  // Pre-normaliza roles permitidos para comparar con include de forma consistente.
  const normalizedAllowed = useMemo(
    () => (allowedRoles || []).map((r) => normalizeRole(r)),
    [allowedRoles],
  );

  // Sin red y sin rol recordado: se avisa en vez de cerrar la sesión
  const [sinConexion, setSinConexion] = useState(false);
  const [intento, setIntento] = useState(0);

  useEffect(() => {
    // Sin token isLoading ya parte en false (ver useState), no hay nada que validar.
    if (!token) return;

    // Valida sesión vigente y obtiene rol real del usuario autenticado.
    let vigente = true;
    api
      .get("/auth/me/")
      .then((res) => {
        if (!vigente) return;
        const rol = normalizeRole(res.data?.role);
        guardarRol(rol);
        // Dueño de la cola local; también para pestañas abiertas antes de guardarlo
        guardarUsuarioId(res.data?.id);
        setRole(rol);
        setSinConexion(false);
      })
      .catch((error) => {
        if (!vigente) return;
        const estado = error.response?.status;
        // Solo un rechazo del servidor cierra la sesión (token inválido o usuario de baja)
        if (estado === 401 || estado === 403) {
          clearAuthTokens();
          setRole(null);
          return;
        }
        // Sin red, 5xx o 429 (#15): la sesión sigue. El rol recordado solo elige la
        // pantalla; cada petición a la API la autoriza el servidor.
        const recordado = getRolGuardado();
        if (recordado) setRole(normalizeRole(recordado));
        else setSinConexion(true);
      })
      .finally(() => {
        if (vigente) setIsLoading(false);
      });
    return () => {
      vigente = false;
    };
  }, [token, intento]);

  // Si el rol lleva a la otra área, se espera a su pantalla: la ruta reutiliza esta instancia
  const redirige = normalizedAllowed.length > 0 && !normalizedAllowed.includes(role);

  // El archivo de la pantalla se pide a la vez que se valida la sesión, no después. Con un rol
  // recordado de otra área no: lo normal es que redirija
  const [Pantalla, setPantalla] = useState(null);
  const [falloPantalla, setFalloPantalla] = useState(null);
  const recordado = getRolGuardado();
  const pedirPantalla =
    Boolean(token && cargarPantalla) &&
    (role ? !redirige : !recordado || normalizedAllowed.includes(normalizeRole(recordado)));
  useEffect(() => {
    if (!pedirPantalla || falloPantalla) return;
    let vigente = true;
    cargarPantalla()
      .then((componente) => {
        // Con función: useState llamaría al componente
        if (vigente) setPantalla(() => componente);
      })
      .catch((error) => {
        // El navegador guarda la descarga fallida y repetir el import() no la vuelve a pedir:
        // con esta marca, el «Reintentar» de LimiteDeErrores recarga la página
        if (vigente) setFalloPantalla(Object.assign(error, { recargar: true }));
      });
    return () => {
      vigente = false;
    };
  }, [pedirPantalla, cargarPantalla, falloPantalla]);
  const faltaPantalla = Boolean(cargarPantalla) && !Pantalla;

  // Tras «Reintentar» el botón desaparece y el foco caería en el <body> sin que un lector de
  // pantalla diga nada (WCAG 2.4.3). Si vuelve a fallar, va al nuevo «Reintentar»: el aviso
  // (role=alert) ya se anuncia al aparecer y enfocarlo lo leería dos veces. Si entra, va al
  // encabezado de la pantalla. Solo tras pulsar el botón, y una vez por pulsación.
  const focoPendiente = useRef(false);
  const botonReintentar = useRef(null);
  const contenido = useRef(null);
  useEffect(() => {
    if (!focoPendiente.current || isLoading || ((redirige || faltaPantalla) && !sinConexion)) return;
    focoPendiente.current = false;
    if (sinConexion) {
      botonReintentar.current?.focus();
      return;
    }
    // La pantalla puede no tener aún su <h1> (el operario lo pinta al cargar el listado)
    const destino = contenido.current?.querySelector("h1") ?? contenido.current;
    if (!destino) return;
    if (!destino.hasAttribute("tabindex")) destino.setAttribute("tabindex", "-1");
    destino.focus();
  }, [isLoading, sinConexion, redirige, faltaPantalla]);

  const reintentar = () => {
    focoPendiente.current = true;
    setSinConexion(false);
    setFalloPantalla(null);
    setIsLoading(true);
    setIntento((n) => n + 1);
  };

  // Sin JWT no se permite continuar: se fuerza login.
  if (!token) {
    return <Navigate to="/login" replace />;
  }

  // Estado intermedio mientras se confirma identidad/rol.
  if (isLoading) {
    return <Validando />;
  }

  if (sinConexion) {
    return (
      <div className="min-h-screen bg-slate-50 flex flex-col items-center justify-center gap-4 p-4 text-center">
        <p role="alert" className="text-slate-800">
          No se pudo comprobar la sesión: no hay conexión. Las fotos guardadas en este móvil se conservan.
        </p>
        <button
          ref={botonReintentar}
          type="button"
          onClick={reintentar}
          className="min-h-11 px-4 rounded-lg bg-blue-600 text-white font-semibold hover:bg-blue-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-600"
        >
          Reintentar
        </button>
      </div>
    );
  }

  // Si el rol autenticado no está autorizado para la ruta, redirige a su panel.
  if (redirige) {
    if (esAdmin(role)) {
      return <Navigate to="/" replace />;
    }
    return <Navigate to="/operario" replace />;
  }

  if (faltaPantalla) {
    // Lo recoge LimiteDeErrores, y React lo pasa a Sentry
    if (falloPantalla) throw falloPantalla;
    return <Validando />;
  }

  // Caso permitido: renderiza el contenido protegido.
  return <div ref={contenido}>{cargarPantalla ? <Pantalla /> : children}</div>;
}

export default function App() {
  // Router raíz: define rutas públicas y privadas de la SPA.
  return (
    <BrowserRouter>
      {/* PWA (#15): versión nueva o lista para usar sin conexión; arriba y en el flujo */}
      <AvisoActualizacion />
      <Routes>
        {/* Rutas públicas */}
        <Route path="/login" element={<Login />} />
        <Route path="/register" element={<Register />} />
        <Route path="/verificar" element={<Verificar />} />

        {/* Ruta protegida para el operario */}
        <Route
          path="/operario"
          element={
            <ProtectedRoute allowedRoles={["OPERARIO"]}>
              <InspectionPage />
            </ProtectedRoute>
          }
        />

        {/* Ruta principal protegida por JWT (Panel de Administrador) */}
        <Route
          path="/"
          element={
            <ProtectedRoute allowedRoles={["ADMINISTRADOR", "ADMIN"]} cargarPantalla={cargarAdmin} />
          }
        />

        {/* Una pantalla nueva necesita también su rewrite en vercel.json (rutas.test.js) */}
        <Route path="*" element={<NoEncontrada />} />
      </Routes>
    </BrowserRouter>
  );
}
