import { useEffect } from "react";
import { withJitter } from "../utils/jitter";

// Repite `refresh` (devuelve una promesa) mientras la pestaña está a la vista, y enseguida al
// volver a ella. Nunca hay dos en marcha: el plazo empieza al acabar la anterior, así que
// `refresh` tiene que terminar siempre (con un tiempo máximo). Los fallos no lo detienen.
export function useAutoRefresh(refresh, intervalMs) {
  useEffect(() => {
    let timer = null;
    let running = false;
    let stopped = false;
    // La pestaña se ocultó con una consulta en marcha: su respuesta puede ser ya antigua
    let hiddenMeanwhile = false;

    // Oculta no pregunta, aunque venza el plazo: al volver, el evento la pone en marcha
    const run = async () => {
      if (running || document.visibilityState !== "visible") return;
      clearTimeout(timer);
      running = true;
      hiddenMeanwhile = false;
      try {
        await refresh();
      } catch {
        // Lo que haya que contar lo decide `refresh`; aquí solo importa seguir
      }
      running = false;
      if (stopped) return;
      if (hiddenMeanwhile) run();
      else schedule();
    };
    const schedule = () => {
      timer = setTimeout(run, withJitter(intervalMs));
    };
    const onVisibilityChange = () => {
      if (document.visibilityState === "visible") run();
      else hiddenMeanwhile = true;
    };

    schedule();
    window.addEventListener("focus", run);
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      stopped = true;
      clearTimeout(timer);
      window.removeEventListener("focus", run);
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [refresh, intervalMs]);
}
