// Espera con una variación al azar del ±20 %: sin ella, los navegadores que se cortan a la vez
// (un despliegue, una caída de red) volverían a preguntar todos en el mismo instante
export const withJitter = (ms) => Math.round(ms * (0.8 + Math.random() * 0.4));
