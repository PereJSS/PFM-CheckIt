// Web Worker de las fotos: huella SHA-256 del original y miniatura para la interfaz,
// fuera del hilo principal para que una ráfaga no congele la app.
// Mensaje: { id, foto: File } → { id, hash, miniatura: Blob | null } o { id, error, tipo }
import { calculateSHA256 } from "../utils/hash";
import { crearMiniatura } from "../utils/miniatura";

self.onmessage = async ({ data }) => {
  const { id, foto } = data;
  try {
    const hash = await calculateSHA256(foto);
    // Sin miniatura la foto sigue adelante: la interfaz pone un icono
    const miniatura = await crearMiniatura(foto).catch((e) => {
      console.warn("No se pudo crear la miniatura de la foto", e);
      return null;
    });
    self.postMessage({ id, hash, miniatura });
  } catch (e) {
    // tipo (p. ej. RangeError) es lo único que va a Sentry: el texto puede llevar cualquier cosa
    self.postMessage({ id, error: String(e?.message || e), tipo: e?.name });
  }
};
