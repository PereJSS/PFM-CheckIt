import { useCallback, useEffect, useRef, useState } from "react";

// Errores por campo de un formulario ({ campo: mensaje, general: mensaje }). Tras un envío
// fallido, el foco va al primer campo con error o al aviso general (WCAG 3.3.1 y 2.4.3)
export function useErroresFormulario() {
  const [errores, setErrores] = useState({});
  const formRef = useRef(null);
  const enfocar = useRef(false);

  useEffect(() => {
    if (!enfocar.current) return;
    enfocar.current = false;
    formRef.current?.querySelector('[aria-invalid="true"], [data-error-general]')?.focus();
  }, [errores]);

  const mostrarErrores = useCallback((nuevos) => {
    enfocar.current = true;
    setErrores(nuevos);
  }, []);
  // Sin error que quitar, el mismo objeto: no repinta en cada tecla
  const quitarError = useCallback(
    (campo) => setErrores((previos) => (previos[campo] ? { ...previos, [campo]: undefined } : previos)),
    [],
  );
  const limpiarErrores = useCallback(() => setErrores({}), []);

  return { errores, formRef, mostrarErrores, quitarError, limpiarErrores };
}
