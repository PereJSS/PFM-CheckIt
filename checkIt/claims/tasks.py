import logging

from celery import shared_task
from django.core.files.storage import default_storage

from core.observabilidad import avisar

from .models import ClaimDocument, FileDeletion

logger = logging.getLogger(__name__)


@shared_task(name='claims.tasks.delete_dropped_files', ignore_result=True)
def delete_dropped_files():
    """Borra del almacén las facturas que ya no usa ninguna reclamación. Repetirla no hace daño:
    un nombre no se reutiliza y borrar lo que no está no es un error. Al primer fallo para: el
    almacén no responde y la próxima pasada sigue."""
    for pending in FileDeletion.objects.order_by('pk').iterator():
        if not ClaimDocument.objects.filter(file=pending.name).exists():
            try:
                default_storage.delete(pending.name)
            except Exception as e:
                logger.error('Factura sin borrar del almacén: %s (%s)', pending.name, type(e).__name__)
                avisar('Hay facturas borradas por el cliente que siguen en el almacén')
                return
        pending.delete()
