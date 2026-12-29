"""Qué hace el worker si muere el proceso que genera un acta. En un módulo aparte: la web no carga el
código del worker."""
import logging
from datetime import datetime, timezone

from billiard.exceptions import WorkerLostError
from celery.worker.request import Request

logger = logging.getLogger(__name__)


class ReportRequest(Request):
    """Un proceso muerto, por el corte duro o por falta de memoria, no puede anotar su propio fallo:
    sin esto, el acta seguiría «generando» hasta caducar. Corre en el proceso principal del worker, y
    por eso encola: una conexión a la BD abierta aquí la heredarían los procesos siguientes."""

    def on_timeout(self, soft, timeout):
        super().on_timeout(soft, timeout)
        if not soft:
            self._mark_interrupted()

    def on_failure(self, exc_info, *args, **kwargs):
        super().on_failure(exc_info, *args, **kwargs)
        # billiard entrega la excepción envuelta
        if isinstance(getattr(exc_info.exception, 'exc', exc_info.exception), WorkerLostError):
            self._mark_interrupted()

    def _mark_interrupted(self):
        from .tasks import mark_interrupted_report
        try:
            mark_interrupted_report.apply_async(args=[self.args[0], datetime.now(timezone.utc).isoformat()], retry=False)
        except Exception as exc:
            logger.warning('No se pudo anotar que el acta se interrumpió (%s)', type(exc).__name__)
