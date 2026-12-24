// Marcas que esperan respuesta y fotos que se están preparando: todavía no están ni en el
// servidor ni en la cola del móvil. Mientras quede alguna no se puede decir «Todo subido».
// Es de la pestaña y no del formulario: se puede salir de él con el trabajo a medias.
let inProgress = 0;
const listeners = new Set();

const change = (delta) => {
  inProgress += delta;
  for (const listener of listeners) listener();
};

export const getWorkInProgress = () => inProgress;

export function subscribeToWork(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

// Cuenta la promesa hasta que termina, bien o mal, y la devuelve tal cual
export function trackWork(promise) {
  change(1);
  const done = () => change(-1);
  promise.then(done, done);
  return promise;
}
