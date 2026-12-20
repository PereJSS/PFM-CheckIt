// Copias de index.html con su propio título y descripción: quien genera la vista previa de un
// enlace no ejecuta JavaScript. 404.html es la que Vercel sirve, con un 404, en las direcciones
// que no están en los rewrites de vercel.json
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const SITIO = "https://pfm-check-it.vercel.app";

const PAGINAS = [
  {
    archivo: "404.html",
    titulo: "Página no encontrada · CheckIt",
    descripcion: "Esta página de CheckIt no existe.",
  },
  {
    archivo: "verificar.html",
    titulo: "Verificar una foto · CheckIt",
    descripcion:
      "Comprueba, con la clave que figura en el acta, que una foto está en un manifiesto sellado de CheckIt. Sin cuenta.",
    ruta: "/verificar",
  },
];

// Si index.html cambia y algo deja de encajar, que falle el build y no salga una página a medias
function sustituir(html, patron, texto) {
  if (!patron.test(html)) throw new Error(`index.html no tiene ${patron}`);
  return html.replace(patron, () => texto);
}

function derivar(html, { titulo, descripcion, ruta }) {
  let salida = sustituir(html, /<title>[^<]*<\/title>/, `<title>${titulo}</title>`);
  salida = sustituir(salida, /<meta name="description"[^>]*>/, `<meta name="description" content="${descripcion}" />`);
  salida = sustituir(salida, /<meta property="og:title"[^>]*>/, `<meta property="og:title" content="${titulo}" />`);
  salida = sustituir(
    salida,
    /<meta property="og:description"[^>]*>/,
    `<meta property="og:description" content="${descripcion}" />`,
  );
  if (!ruta) return salida;
  const direccion = `<link rel="canonical" href="${SITIO}${ruta}" />\n    <meta property="og:url" content="${SITIO}${ruta}" />`;
  return sustituir(salida, /<\/head>/, `  ${direccion}\n  </head>`);
}

export const paginasEstaticas = {
  name: "checkit-paginas-estaticas",
  apply: "build",
  // Con index.html ya escrito, y antes de que la PWA recorra la carpeta (closeBundle)
  writeBundle({ dir }) {
    const html = readFileSync(join(dir, "index.html"), "utf8");
    for (const pagina of PAGINAS) writeFileSync(join(dir, pagina.archivo), derivar(html, pagina));
  },
};
