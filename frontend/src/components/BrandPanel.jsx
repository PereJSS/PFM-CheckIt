import { useCallback, useEffect, useRef, useState } from "react";
import api from "../services/api";
import { erroresDelServidor } from "../services/validacionFormularios";
import { useErroresFormulario } from "../hooks/useErroresFormulario";
import { CampoFormulario, ErrorGeneral } from "./CampoFormulario";

// Los mismos límites que users/branding.py: aquí solo ahorran un envío
const MAX_LOGO_BYTES = 2 * 1024 * 1024;
const LOGO_TYPES = ["image/png", "image/jpeg"];
const NAME_MAX = 120;

const BUTTON =
  "min-h-11 px-4 rounded-lg text-sm font-semibold transition aria-disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-600";

const logoProblem = (file) => {
  if (!LOGO_TYPES.includes(file.type)) return "Usa un archivo PNG o JPG.";
  if (file.size > MAX_LOGO_BYTES) return "El logotipo no puede pesar más de 2 MB.";
  return null;
};

// Nombre y logotipo del cliente en sus actas (#26)
export default function BrandPanel() {
  const [logo, setLogo] = useState(null);
  // Lo que ocupa del hueco del acta (5,2 × 1,7 cm), donde se ajusta sin deformarse
  const [logoShare, setLogoShare] = useState(1);
  const [name, setName] = useState("");
  const [savedName, setSavedName] = useState("");
  const [state, setState] = useState("loading"); // loading | failed | retrying | ready
  // name | logo | remove. Los botones llevan aria-disabled: con disabled perderían el foco
  const [busy, setBusy] = useState(null);
  const [done, setDone] = useState("");
  const { errores, formRef, mostrarErrores, quitarError, limpiarErrores } = useErroresFormulario();
  const logoInput = useRef(null);
  const focusForm = useRef(false);

  const load = useCallback(
    () =>
      api
        .get("/brand/")
        .then(({ data }) => {
          setName(data.display_name);
          setSavedName(data.display_name);
          setLogo(data.logo);
          setState("ready");
        })
        .catch(() => setState("failed")),
    [],
  );
  useEffect(() => {
    load();
  }, [load]);
  // Tras «Reintentar», el botón desaparece: el foco pasa al formulario
  useEffect(() => {
    if (state !== "ready" || !focusForm.current) return;
    focusForm.current = false;
    formRef.current?.querySelector("input")?.focus();
  }, [state, formRef]);

  // Una acción cada vez; el error va a su campo y lo hecho se anuncia
  const run = async (what, action, message) => {
    if (busy) return;
    limpiarErrores();
    setDone("");
    setBusy(what);
    try {
      await action();
      setDone(message);
    } catch (err) {
      mostrarErrores(erroresDelServidor(err, ["display_name", "logo"]));
    } finally {
      setBusy(null);
    }
  };

  const saveName = (e) => {
    e.preventDefault();
    run(
      "name",
      async () => {
        const saved = (await api.patch("/brand/", { display_name: name })).data.display_name;
        setSavedName(saved);
        // Si ha seguido escribiendo, no se pisa
        setName((current) => (current === name ? saved : current));
      },
      "Nombre guardado. Saldrá en las próximas actas.",
    );
  };

  const uploadLogo = async (e) => {
    const input = e.target;
    const file = input.files?.[0];
    if (!file) return;
    const problem = busy ? "Espera a que termine de guardar y vuelve a elegirlo." : logoProblem(file);
    if (problem) {
      setDone("");
      mostrarErrores({ logo: problem });
    } else {
      await run(
        "logo",
        async () => {
          const body = new FormData();
          body.append("logo", file);
          setLogo((await api.put("/brand/logo/", body)).data.logo);
        },
        "Logotipo guardado. Saldrá en las próximas actas.",
      );
    }
    // Vacío, para que elegir otra vez el mismo archivo vuelva a contar
    input.value = "";
  };

  const removeLogo = () => {
    if (busy) return;
    if (!window.confirm("¿Quitar el logotipo? Las actas ya emitidas no cambian.")) return;
    run(
      "remove",
      async () => {
        await api.delete("/brand/logo/");
        setLogo(null);
        // El botón desaparece: sin esto el foco caería en <body>
        logoInput.current?.querySelector("input")?.focus();
      },
      "Logotipo quitado.",
    );
  };

  const logoImage = logo && (
    <img
      src={logo}
      alt="Tu logotipo"
      className="h-auto shrink-0"
      style={{ width: `calc(min(45%, 10.4rem) * ${logoShare})` }}
      onLoad={({ target: { naturalWidth: w, naturalHeight: h } }) => h && setLogoShare(Math.min(1, ((w / h) * 1.7) / 5.2))}
    />
  );

  return (
    <>
      <div className="mb-6 sm:mb-8">
        <h1 className="text-2xl font-semibold text-slate-900">Marca</h1>
        <p className="mt-1 text-sm text-slate-600">
          Tu nombre y tu logotipo en las actas que se generen desde ahora. Las ya emitidas no cambian.
        </p>
      </div>

      {state === "loading" && <p className="text-sm text-slate-600">Cargando…</p>}
      {(state === "failed" || state === "retrying") && (
        <div role="alert" className="px-4 py-3 rounded-lg bg-red-50 border border-red-200 text-sm text-red-700">
          <p>No se pudo cargar tu marca.</p>
          <button
            type="button"
            className={`${BUTTON} mt-2 border border-slate-500 bg-white text-slate-900`}
            aria-disabled={state === "retrying"}
            onClick={() => {
              if (state === "retrying") return;
              focusForm.current = true;
              setState("retrying");
              load();
            }}
          >
            {state === "retrying" ? "Reintentando…" : "Reintentar"}
          </button>
        </div>
      )}

      {state === "ready" && (
        <div ref={formRef} className="grid gap-6 lg:grid-cols-2 items-start">
          <div className="bg-white border border-slate-200 rounded-xl p-4 sm:p-6 shadow-sm space-y-6">
            <form onSubmit={saveName} noValidate>
              <CampoFormulario
                id="brand-name"
                etiqueta="Nombre en el acta"
                value={name}
                maxLength={NAME_MAX}
                autoComplete="organization"
                error={errores.display_name}
                ayuda="Déjalo vacío para que no salga."
                onChange={(e) => {
                  setName(e.target.value);
                  quitarError("display_name");
                }}
              />
              <button
                type="submit"
                aria-disabled={busy !== null}
                className={`${BUTTON} mt-3 bg-brand-700 text-white hover:bg-brand-800`}
              >
                {busy === "name" ? "Guardando…" : "Guardar nombre"}
              </button>
            </form>

            <div ref={logoInput} className="border-t border-slate-200 pt-6">
              <CampoFormulario
                id="brand-logo"
                etiqueta="Logotipo"
                type="file"
                accept={LOGO_TYPES.join(",")}
                error={errores.logo}
                ayuda="PNG o JPG de hasta 2 MB. Mejor horizontal o cuadrado: uno alto queda muy pequeño. Se guarda al elegirlo."
                onChange={uploadLogo}
              />
              {logo && (
                <button
                  type="button"
                  aria-disabled={busy !== null}
                  onClick={removeLogo}
                  className={`${BUTTON} mt-3 border border-slate-500 bg-white text-red-700 hover:bg-red-50`}
                >
                  Quitar logotipo
                </button>
              )}
            </div>

            <ErrorGeneral>{errores.general}</ErrorGeneral>
            {/* Al volver del selector de archivos el foco ya está en el campo y su error no se lee */}
            <p role="alert" className="sr-only">
              {errores.logo}
            </p>
          </div>

          <section aria-labelledby="brand-preview" className="bg-white border border-slate-200 rounded-xl p-4 sm:p-6 shadow-sm">
            <h2 id="brand-preview" className="text-sm font-semibold text-slate-800 mb-4">
              Así queda en el acta
            </h2>
            {logo || name.trim() ? (
              <div
                className={`flex gap-x-4 gap-y-1 border-b border-slate-300 pb-3 ${name.trim() ? "items-center" : "flex-col items-start"}`}
              >
                {name.trim() && logoImage}
                <p className="min-w-0 text-sm text-slate-900">
                  <span className="block text-xs text-slate-600">Inspección encargada por</span>
                  {name.trim() && <strong className="font-semibold wrap-anywhere">{name}</strong>}
                </p>
                {!name.trim() && logoImage}
              </div>
            ) : (
              <p className="border-b border-slate-300 pb-3 text-sm text-slate-600">El acta sale sin marca.</p>
            )}
            {name.trim() !== savedName && (
              <p className="mt-2 text-xs font-medium text-amber-800">
                Nombre sin guardar: hasta que lo guardes, el acta no lo usa.
              </p>
            )}
            <p aria-hidden="true" className="mt-3 text-xl font-semibold text-slate-900">
              Acta de inspección
            </p>
            <p className="mt-4 text-xs text-slate-600">
              La firma y los sellos de tiempo los sigue gestionando CheckIt, y el acta lo dice.
            </p>
          </section>
        </div>
      )}

      {/* Siempre montada: una región viva que nace con texto no se anuncia */}
      <p role="status" className="mt-4 min-h-5 text-sm font-medium text-emerald-700">
        {{ logo: "Guardando el logotipo…", remove: "Quitando el logotipo…" }[busy] ?? done}
      </p>
    </>
  );
}
