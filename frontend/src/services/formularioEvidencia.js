// Multipart de una foto para POST /inspecciones/{id}/evidencias/. Lo usan la subida
// normal y la sincronización de la cola sin conexión, para que manden lo mismo.
// La estancia va en su propio campo: antes iba en la descripción, y solo si el
// operario no escribía nada, así que con descripción el acta no la decía.
// Mismo tope que DESCRIPCION_MAX en el backend (inspecciones/models.py)
export const DESCRIPCION_MAX = 1000;

// Lo que rechaza motivo_descripcion_no_valida (inspecciones/models.py): control,
// formato (dirección del texto, ancho cero…), sustitutos sueltos y separadores de
// línea, salvo los saltos y el tabulador, y ZWNJ/ZWJ (emojis compuestos)
const PROHIBIDO = /(?![\n\r\t\u200c\u200d])[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u;
const PROHIBIDOS = new RegExp(PROHIBIDO.source, "gu");

// Caracteres que cuenta el servidor: NFC, saltos \r\n como uno, sin espacios en los
// extremos y un emoji como uno (puntos de código, no unidades UTF-16)
export const longitudDescripcion = (texto) =>
  [...(texto ?? "").normalize("NFC").replace(/\r\n?/g, "\n").trim()].length;

// Por qué el servidor rechazaría la descripción, o null
export const motivoDescripcionNoValida = (texto) => {
  if (PROHIBIDO.test(texto)) {
    return "La descripción no puede contener caracteres invisibles, de control ni de dirección del texto.";
  }
  if (longitudDescripcion(texto) > DESCRIPCION_MAX) {
    return `La descripción no puede tener más de ${DESCRIPCION_MAX} caracteres.`;
  }
  return null;
};

// Quita lo que el servidor rechazaría: el operario no puede ver ni borrar esos caracteres
export const limpiarDescripcion = (texto) => (texto ?? "").replace(PROHIBIDOS, "");

export const formularioEvidencia = ({
  file,
  room,
  description,
  hash,
  capturedAt,
  punto,
}) => {
  const formData = new FormData();
  formData.append("foto", file, file?.name || `evidencia_${Date.now()}.jpg`);
  if (room) formData.append("estancia", room);
  if (description) formData.append("descripcion", description);
  if (hash) formData.append("hash_sha256", hash);
  if (capturedAt) formData.append("capturada_en", capturedAt);
  // Punto del checklist que documenta (#19); la estancia la pone el servidor desde él
  if (punto) formData.append("punto", String(punto));
  return formData;
};

// Tiempo límite de la subida de una foto (PWA, sesión 3): toda foto pasa por la cola y se
// sube de una en una, así que una petición colgada (red que se corta sin cerrar la
// conexión) bloquearía las demás. 60 s más 15 s por MB (≈0,5 Mbit/s, 3G mala).
// Agotado, cuenta como fallo pasajero y la foto se reintenta.
export const plazoSubida = (bytes = 0) => 60000 + Math.ceil(bytes / 1_000_000) * 15000;

