import { useCallback, useEffect, useRef, useState } from "react";
import { getFotosLocales, suscribirColaFotos } from "../services/offline";

// Avisos guardados de fotos que aún no están en la lista; tope para que no crezca sin fin
// (la suscripción es de toda la pestaña: llegan avisos de otras inspecciones)
const MAX_HUERFANOS = 100;
// Estados que solo conoce esta pestaña por los avisos: una lectura del móvil no los pisa
const DE_LOS_AVISOS = new Set(["subiendo", "subida"]);

// Fotos de una inspección hechas en este móvil, para la tira de miniaturas: las que
// siguen en la cola (se leen al abrir y tras cada sincronización, con `recarga`) y las
// subidas en esta visita (con el id que les dio el servidor). El estado de cada una lo
// dan los avisos de la cola. Cada miniatura es una URL de objeto: se suelta al quitar la
// foto o al cerrar.
export function useFotosLocales(inspectionId, recarga = 0) {
  const [fotos, setFotos] = useState([]);
  const [errorLectura, setErrorLectura] = useState(false);
  const actuales = useRef([]);
  const urls = useRef(new Map());
  const huerfanos = useRef(new Map());
  const montado = useRef(true);

  const poner = useCallback((siguientes) => {
    actuales.current = siguientes;
    setFotos(siguientes);
  }, []);

  const urlDe = useCallback((id, miniatura) => {
    if (!miniatura) return null;
    if (!urls.current.has(id)) {
      try {
        urls.current.set(id, URL.createObjectURL(miniatura));
      } catch (e) {
        console.warn("No se pudo mostrar la miniatura de la foto", e);
        return null;
      }
    }
    return urls.current.get(id);
  }, []);

  const soltar = useCallback((id) => {
    const url = urls.current.get(id);
    if (url) URL.revokeObjectURL(url);
    urls.current.delete(id);
  }, []);

  const anadir = useCallback(
    (registro) => {
      // La foto puede terminar de guardarse con el formulario ya cerrado
      if (!montado.current) return;
      if (actuales.current.some((f) => f.id === registro.id)) return;
      const aviso = huerfanos.current.get(registro.id);
      huerfanos.current.delete(registro.id);
      poner([
        ...actuales.current,
        {
          id: registro.id,
          punto: registro.punto ?? null,
          room: registro.room,
          url: urlDe(registro.id, registro.miniatura),
          estado: aviso?.estado || "pendiente",
          motivo: aviso?.motivo,
          servidorId: aviso?.servidorId,
        },
      ]);
    },
    [poner, urlDe],
  );

  useEffect(
    () =>
      suscribirColaFotos(({ id, estado, motivo, respuesta }) => {
        const cambio = { estado, motivo, ...(respuesta?.id != null && { servidorId: respuesta.id }) };
        const lista = actuales.current;
        if (!lista.some((f) => f.id === id)) {
          if (huerfanos.current.size >= MAX_HUERFANOS) {
            huerfanos.current.delete(huerfanos.current.keys().next().value);
          }
          huerfanos.current.set(id, cambio);
          return;
        }
        if (estado === "descartada") {
          soltar(id);
          poner(lista.filter((f) => f.id !== id));
          return;
        }
        poner(lista.map((f) => (f.id === id ? { ...f, ...cambio } : f)));
      }),
    [poner, soltar],
  );

  useEffect(() => {
    let vigente = true;
    // Lo que había al empezar a leer: lo que llegue mientras tanto (anadir, avisos) es más
    // nuevo que la lectura y no se pierde
    const antes = new Set(actuales.current.map((f) => f.id));
    getFotosLocales(inspectionId)
      .then((enMovil) => {
        if (!vigente) return;
        setErrorLectura(false);
        const lista = actuales.current;
        const porId = new Map(enMovil.map((f) => [f.id, f]));
        const ahora = new Map(lista.map((f) => [f.id, f]));
        // Ya no están en el móvil: se quedan las subidas y las añadidas durante la lectura
        const fuera = lista.filter((f) => !porId.has(f.id));
        const quedan = fuera.filter((f) => f.estado === "subida" || !antes.has(f.id));
        for (const f of fuera) if (!quedan.includes(f)) soltar(f.id);
        const guardadas = enMovil.map((f) => {
          const conocida = ahora.get(f.id);
          return {
            id: f.id,
            punto: f.punto ?? null,
            room: f.room,
            url: urlDe(f.id, f.miniatura),
            estado: f.rechazada
              ? "rechazada"
              : DE_LOS_AVISOS.has(conocida?.estado)
                ? conocida.estado
                : "pendiente",
            motivo: f.motivo,
            servidorId: conocida?.servidorId,
          };
        });
        poner([...quedan, ...guardadas].sort((a, b) => a.id - b.id));
      })
      .catch((e) => {
        console.warn("No se pudieron leer las fotos guardadas en el móvil", e);
        if (vigente) setErrorLectura(true);
      });
    return () => {
      vigente = false;
    };
  }, [inspectionId, recarga, poner, soltar, urlDe]);

  useEffect(() => {
    montado.current = true;
    const mapa = urls.current;
    return () => {
      montado.current = false;
      for (const url of mapa.values()) URL.revokeObjectURL(url);
      mapa.clear();
    };
  }, []);

  return { fotos, anadir, errorLectura };
}
