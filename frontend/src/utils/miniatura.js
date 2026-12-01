// Miniatura de una foto para la interfaz (tira de fotos de cada punto). Solo se usa en
// el móvil: no se sube ni se sella. El original se sube tal cual y su huella es la
// del archivo original, así que la prueba no se debilita.
// Funciona en un Web Worker (OffscreenCanvas) y, si no, en el hilo principal (canvas).

export const MINIATURA_MAX = 320;
const CALIDAD = 0.7;

// Lado mayor = max sin agrandar, con la misma proporción y al menos 1 px
export function medidasMiniatura(ancho, alto, max = MINIATURA_MAX) {
  const escala = Math.min(1, max / Math.max(ancho, alto));
  return {
    ancho: Math.max(1, Math.round(ancho * escala)),
    alto: Math.max(1, Math.round(alto * escala)),
  };
}

const lienzo = (ancho, alto) => {
  if (typeof OffscreenCanvas !== "undefined") return new OffscreenCanvas(ancho, alto);
  const c = document.createElement("canvas");
  c.width = ancho;
  c.height = alto;
  return c;
};

const aJpeg = (c) =>
  typeof c.convertToBlob === "function"
    ? c.convertToBlob({ type: "image/jpeg", quality: CALIDAD })
    : new Promise((resolve, reject) =>
        c.toBlob((b) => (b ? resolve(b) : reject(new Error("toBlob sin resultado"))), "image/jpeg", CALIDAD),
      );

// createImageBitmap respeta la orientación EXIF por defecto (imageOrientation "from-image")
export async function crearMiniatura(foto, max = MINIATURA_MAX) {
  if (typeof createImageBitmap !== "function") throw new Error("createImageBitmap no disponible");
  const imagen = await createImageBitmap(foto);
  try {
    const { ancho, alto } = medidasMiniatura(imagen.width, imagen.height, max);
    const c = lienzo(ancho, alto);
    const ctx = c.getContext("2d");
    if (!ctx) throw new Error("Sin contexto 2D");
    ctx.drawImage(imagen, 0, 0, ancho, alto);
    return await aJpeg(c);
  } finally {
    // La imagen decodificada ocupa decenas de MB: se suelta en cuanto se dibuja
    imagen.close?.();
  }
}
