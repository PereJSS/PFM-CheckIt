import js from "@eslint/js";
import globals from "globals";
import reactHooks from "eslint-plugin-react-hooks";
import reactRefresh from "eslint-plugin-react-refresh";
import promise from "eslint-plugin-promise";
import { defineConfig, globalIgnores } from "eslint/config";

export default defineConfig([
  // Ignora artefactos de build generados por Vite.
  globalIgnores(["dist"]),
  {
    // Aplica esta configuración a JS/JSX del proyecto.
    files: ["**/*.{js,jsx}"],
    extends: [
      // Reglas base recomendadas de ESLint para JavaScript.
      js.configs.recommended,
      // Reglas para uso correcto de hooks de React.
      reactHooks.configs.flat.recommended,
      // Reglas compatibles con Fast Refresh en entorno Vite.
      reactRefresh.configs.vite,
    ],
    languageOptions: {
      // Variables globales del navegador (window, document, etc.).
      globals: globals.browser,
      // Habilita parsing de sintaxis JSX.
      parserOptions: { ecmaFeatures: { jsx: true } },
    },
    plugins: { promise },
    rules: {
      // Toda promesa se devuelve o acaba en .catch: un rechazo suelto llega a Sentry como
      // error (CHECKIT-FRONTEND-2). Valen .then(ok, fallo) y un .finally tras el .catch.
      "promise/catch-or-return": ["error", { allowThen: true, allowFinally: true }],
    },
  },
]);
