import js from "@eslint/js";
import globals from "globals";
import reactHooks from "eslint-plugin-react-hooks";
import reactRefresh from "eslint-plugin-react-refresh";
import promise from "eslint-plugin-promise";
import { defineConfig, globalIgnores } from "eslint/config";

export default defineConfig([
  // Ignora artefactos de build generados por Vite.
  globalIgnores(["dist", "e2e/.dist", "e2e/.results"]),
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
  {
    // Las pruebas de extremo a extremo corren en Node
    files: ["e2e/**/*.js"],
    languageOptions: { globals: globals.node },
  },
  {
    files: ["src/**/*.{js,jsx}"],
    rules: {
      // `outline-none` quita el contorno también en alto contraste, donde `ring-*` no se pinta y
      // el foco deja de verse (WCAG 2.4.7). `outline-hidden` lo conserva en ese modo.
      "no-restricted-syntax": [
        "error",
        ...["Literal[value=/outline-none/]", "TemplateElement[value.raw=/outline-none/]"].map((selector) => ({
          selector,
          message: "Usa «outline-hidden»: con «outline-none» el foco no se ve en alto contraste.",
        })),
      ],
    },
  },
]);
