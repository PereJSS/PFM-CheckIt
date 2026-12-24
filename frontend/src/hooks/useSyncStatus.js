import { useCallback, useEffect, useRef, useState } from "react";
import { getQueueCounts, suscribirColaFotos } from "../services/offline";
import { getWorkInProgress, subscribeToWork } from "../services/workInProgress";

// Lo que falta por subir desde este móvil y si hay red. `counts` es null hasta la primera
// lectura y `failed` dice que no se pudo leer: en ninguno de los dos casos se puede decir
// que está todo subido. `busy`: hay una marca o una foto en camino que aún no cuenta. `refreshKey` fuerza otra lectura (las marcas no avisan solas).
export function useSyncStatus(refreshKey = 0) {
  const [counts, setCounts] = useState(null);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(() => getWorkInProgress() > 0);
  const [online, setOnline] = useState(() => navigator.onLine);
  // Solo vale la última lectura pedida: una anterior puede acabar después
  const lastRead = useRef(0);

  const read = useCallback(() => {
    const mine = ++lastRead.current;
    getQueueCounts().then(
      (next) => {
        if (mine !== lastRead.current) return;
        setCounts(next);
        setFailed(false);
        // Solo deja de estar ocupado con la cuenta ya al día: si no, entre medias diría
        // «Todo subido» con una marca recién guardada en el móvil
        setBusy(getWorkInProgress() > 0);
      },
      (e) => {
        if (mine !== lastRead.current) return;
        console.warn("No se pudo contar lo pendiente de subir", e);
        setFailed(true);
        setBusy(getWorkInProgress() > 0);
      },
    );
  }, []);

  useEffect(() => {
    read();
  }, [read, refreshKey]);

  useEffect(() => {
    // «subiendo» no cambia ninguna cuenta: la foto sigue en el móvil hasta que acaba
    const unsubscribe = suscribirColaFotos(({ estado }) => {
      if (estado !== "subiendo") read();
    });
    const unsubscribeWork = subscribeToWork(() => {
      if (getWorkInProgress() > 0) setBusy(true);
      else read();
    });
    // Otra pestaña comparte la cola pero no los avisos: al volver a esta se lee otra vez
    const onVisible = () => {
      if (document.visibilityState === "visible") read();
    };
    document.addEventListener("visibilitychange", onVisible);
    const updateOnline = () => setOnline(navigator.onLine);
    window.addEventListener("online", updateOnline);
    window.addEventListener("offline", updateOnline);
    return () => {
      // Lo que llegue tras desmontar ya no cuenta
      lastRead.current += 1;
      unsubscribe();
      unsubscribeWork();
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("online", updateOnline);
      window.removeEventListener("offline", updateOnline);
    };
  }, [read]);

  return { counts, failed, online, busy };
}
