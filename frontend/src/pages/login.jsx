import { useState } from "react";
import api from "../services/api";
import { useTituloPagina } from "../hooks/useTituloPagina";
import { CampoFormulario, ErrorGeneral } from "../components/CampoFormulario";
import { useErroresFormulario } from "../hooks/useErroresFormulario";
import { falloGeneral, validarLogin } from "../services/validacionFormularios";
import { guardarRol, guardarUsuarioId, setAuthTokens } from "../services/authStorage";

// Acepta roles legacy para evitar fallos de redirección por variantes de nombre.
const isAdminRole = (role) => {
  const normalized = String(role || "")
    .trim()
    .toUpperCase();
  return normalized === "ADMINISTRADOR" || normalized === "ADMIN";
};

export default function Login() {
  useTituloPagina("Iniciar sesión");
  // Estado del formulario de acceso y flags de UX.
  const [credentials, setCredentials] = useState({
    username: "",
    password: "",
  });
  const { errores, formRef, mostrarErrores, quitarError, limpiarErrores } = useErroresFormulario();
  const [loading, setLoading] = useState(false);

  // Actualiza campo por nombre para reutilizar handler en ambos inputs.
  const handleChange = (e) => {
    setCredentials({ ...credentials, [e.target.name]: e.target.value });
    quitarError(e.target.name);
  };

  // Login en dos pasos: obtener tokens y luego consultar perfil para decidir ruta.
  const handleSubmit = async (e) => {
    e.preventDefault();
    const faltan = validarLogin(credentials);
    if (Object.keys(faltan).length) return mostrarErrores(faltan);
    setLoading(true);
    limpiarErrores();
    try {
      // 1) Solicita JWT al backend y persiste tokens para futuras llamadas.
      const response = await api.post("/auth/login/", credentials);
      setAuthTokens({
        accessToken: response.data.access,
        refreshToken: response.data.refresh,
      });

      // 2) Carga el usuario autenticado para enrutar según rol.
      const meResponse = await api.get("/auth/me/");
      const role = meResponse.data.role;
      // El de este usuario, no el de una sesión anterior en la misma pestaña (#15)
      guardarRol(String(role || "").trim().toUpperCase());
      // Dueño de lo que este usuario guarde en la cola local (ADR-004, paso 3)
      guardarUsuarioId(meResponse.data.id);
      window.location.href = isAdminRole(role) ? "/" : "/operario";
    } catch (err) {
      // Un rechazo no dice si falla el usuario o la contraseña: no revela qué cuentas existen
      mostrarErrores({ general: falloGeneral(err) ?? "Usuario o contraseña incorrectos. Inténtalo de nuevo." });
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="min-h-screen bg-slate-50 flex items-center justify-center px-4">
      <div className="w-full max-w-sm">
        {/* Logo / marca */}
        <div className="text-center mb-10">
          <span className="text-3xl font-bold tracking-tight text-slate-900">
            CheckIt
          </span>
          <p className="mt-1 text-sm text-slate-500">
            Inspecciones con pruebas verificables
          </p>
        </div>

        <div className="bg-white rounded-2xl shadow-sm border border-slate-200 p-8">
          <h1 className="text-lg font-semibold text-slate-800 mb-6">
            Iniciar sesión
          </h1>

          <form ref={formRef} onSubmit={handleSubmit} noValidate className="flex flex-col gap-4">
            <ErrorGeneral className="px-4 py-3 rounded-lg bg-red-50 border border-red-200">
              {errores.general}
            </ErrorGeneral>
            <CampoFormulario
              id="login-username"
              etiqueta="Usuario"
              name="username"
              autoComplete="username"
              autoCapitalize="none"
              placeholder="nombre de usuario"
              value={credentials.username}
              onChange={handleChange}
              error={errores.username}
              obligatorio
            />
            <CampoFormulario
              id="login-password"
              etiqueta="Contraseña"
              type="password"
              name="password"
              autoComplete="current-password"
              placeholder="••••••••"
              value={credentials.password}
              onChange={handleChange}
              error={errores.password}
              obligatorio
            />

            {/* Botón bloqueado mientras la petición de login está en curso. */}
            <button
              type="submit"
              disabled={loading}
              className="mt-2 w-full py-2.5 rounded-lg bg-blue-600 text-white text-sm font-semibold hover:bg-blue-700 active:bg-blue-800 disabled:opacity-50 transition"
            >
              {loading ? "Entrando..." : "Entrar"}
            </button>
          </form>
        </div>

      </div>
    </div>
  );
}
