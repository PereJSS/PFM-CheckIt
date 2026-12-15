import { useEffect } from "react";

// Título de la pestaña por pantalla: es lo primero que lee un lector de pantalla al llegar
// y lo que distingue las entradas del historial (WCAG 2.4.2). Al salir deja el anterior.
export function useTituloPagina(titulo) {
  useEffect(() => {
    const anterior = document.title;
    document.title = `${titulo} · CheckIt`;
    return () => {
      document.title = anterior;
    };
  }, [titulo]);
}
