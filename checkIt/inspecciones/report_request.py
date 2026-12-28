"""Qué hace el worker cuando corta un acta. En un módulo aparte: la web no carga el código del worker."""
import logging

from celery.worker.request import Request

logger = logging.getLogger(__name__)


class ReportRequest(Request):
    """El corte duro mata el proceso de la tarea, que no puede anotar su propio fallo: sin esto, el
    acta seguiría «generando» hasta caducar. Corre en el proceso principal del worker, y por eso
    encola: una conexión a la BD abierta aquí la heredarían los procesos siguientes."""

    def on_timeout(self, soft, timeout):
        super().on_timeout(soft, timeout)
        if soft:
            return
        from .tasks import mark_timed_out_report
        try:
            mark_timed_out_report.apply_async(args=self.args, retry=False)
        except Exception as exc:
            logger.warning('No se pudo anotar que el acta se cortó por tiempo (%s)', type(exc).__name__)
