// El panel va en un archivo aparte: login, operario y verificación no lo esperan. La PWA lo
// precarga igualmente, así que sigue ahí sin red o si un despliegue borra el archivo antiguo.
// En su propio módulo para que los tests controlen la descarga
export const cargarAdmin = () => import("./admin").then((modulo) => modulo.default);
