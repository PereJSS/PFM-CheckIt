import logging
from datetime import timedelta

from decouple import config
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models.functions import Coalesce
from django.utils import timezone

from inspecciones.models import Inspeccion
from inspecciones.services.check_in_out import locked_baseline_problem, suggested_baseline
from inspecciones.services.checklist import instanciar_checklist, plantilla_efectiva
from propiedades.models import Propiedad

from .models import WebhookEvent
from .salientes import _borrar_por_lotes

EVENTO_CHECKOUT = 'reservation.checkout'
# Días que se conservan los eventos que no crearon inspección (ERROR/IGNORADO)
EVENT_RETENTION_DAYS = config('WEBHOOK_EVENTOS_RETENCION_DIAS', default=90, cast=int)
# Un RECIBIDO más antiguo se da por perdido: la tarea agota antes sus reintentos y lo deja en ERROR
STUCK_AFTER = timedelta(minutes=10)
SWEEP_INTERVAL = 300  # segundos, como en CELERY_BEAT_SCHEDULE

logger = logging.getLogger(__name__)


def _procesar_checkout(evento):
    # Reserva finalizada -> inspección de salida pendiente (sin operario, el admin la asigna)
    external_id = (evento.payload.get('data') or {}).get('property_id')
    propiedad = Propiedad.objects.filter(owner=evento.owner, external_id__iexact=external_id).first()
    if propiedad is None:
        evento.estado = WebhookEvent.Estado.ERROR
        evento.error = f"No existe ninguna propiedad con external_id '{external_id}'."
        return
    # Es una salida y se compara con la última completada, igual que si la crea el admin (ADR-008)
    baseline = suggested_baseline(propiedad.pk)
    if locked_baseline_problem(Inspeccion.Kind.CHECK_OUT, baseline, propiedad.pk):
        baseline = None  # la acaban de borrar o reabrir: la salida se crea igual
    evento.inspeccion = Inspeccion.objects.create(
        propiedad=propiedad, operario=None, kind=Inspeccion.Kind.CHECK_OUT, baseline=baseline,
    )
    # La plantilla de la propiedad (o la por defecto del cliente); sin ninguna, como hasta ahora.
    # Una plantilla guardada sin validar no hace perder el check-out: la inspección se crea
    # sin checklist, se avisa en el evento y el admin la aplica tras corregirla
    try:
        with transaction.atomic():
            instanciar_checklist(evento.inspeccion)
    except ValidationError as e:
        plantilla = plantilla_efectiva(propiedad)
        nombre = plantilla.nombre if plantilla else '?'
        logger.error(
            "Checkout %s: inspección %s creada sin checklist, la plantilla %s no es válida: %s",
            evento.pk, evento.inspeccion.pk, getattr(plantilla, 'pk', None), e.messages,
        )
        evento.error = (
            f"Inspección creada sin checklist: la plantilla «{nombre}» no es válida "
            f"({'; '.join(e.messages)}). Corrígela y aplícala desde la inspección."
        )[:1000]
    evento.estado = WebhookEvent.Estado.PROCESADO


HANDLERS = {
    EVENTO_CHECKOUT: _procesar_checkout,
}


def procesar_evento(evento_id):
    """
    Procesa un WebhookEvent en estado RECIBIDO. Idempotente: el bloqueo de fila
    evita que dos workers creen dos inspecciones para el mismo evento.
    """
    with transaction.atomic():
        evento = WebhookEvent.objects.select_for_update().get(pk=evento_id)
        if evento.estado != WebhookEvent.Estado.RECIBIDO:
            return evento

        handler = HANDLERS.get(evento.tipo)
        if handler is None:
            evento.estado = WebhookEvent.Estado.IGNORADO
        else:
            handler(evento)

        evento.procesado = timezone.now()
        evento.save(update_fields=['estado', 'error', 'inspeccion', 'procesado'])
        return evento


def marcar_error(evento_id, mensaje):
    # Solo si sigue pendiente: no pisa un evento que otro worker ya completó
    WebhookEvent.objects.filter(pk=evento_id, estado=WebhookEvent.Estado.RECIBIDO).update(
        estado=WebhookEvent.Estado.ERROR,
        error=mensaje[:1000],
        procesado=timezone.now(),
    )


def reabrir_para_reproceso(evento):
    """
    Un reenvío del PMS de un evento en ERROR lo devuelve a RECIBIDO para que se
    reintente (p. ej. tras enlazar el external_id que faltaba). Devuelve True si
    el evento queda pendiente de procesar. Lanza WebhookEvent.DoesNotExist si la purga
    lo borró después de leerlo.
    """
    if evento.estado == WebhookEvent.Estado.ERROR:
        WebhookEvent.objects.filter(pk=evento.pk, estado=WebhookEvent.Estado.ERROR).update(
            estado=WebhookEvent.Estado.RECIBIDO, error='', procesado=None,
        )
        evento.refresh_from_db()
    return evento.estado == WebhookEvent.Estado.RECIBIDO


def requeue_stuck_events(limit=100):
    """
    Vuelve a encolar los eventos que siguen RECIBIDO porque su tarea se perdió (worker muerto,
    corte por tiempo, Redis vaciado). Si solo iba con retraso no se duplica nada: procesar_evento
    es idempotente. Devuelve cuántos encoló.
    """
    from .tasks import procesar_evento_pms

    ids = WebhookEvent.objects.filter(
        estado=WebhookEvent.Estado.RECIBIDO, recibido__lt=timezone.now() - STUCK_AFTER,
    ).order_by('recibido').values_list('pk', flat=True)[:limit]
    requeued = 0
    for pk in ids:
        try:
            # Caduca antes del barrido siguiente: con la cola parada no se acumulan copias
            procesar_evento_pms.apply_async(args=[pk], retry=False, expires=SWEEP_INTERVAL)
        except Exception as exc:
            logger.warning('Broker Celery no disponible (%s): los eventos del PMS esperan', type(exc).__name__)
            break
        requeued += 1
    if requeued:
        logger.warning('Eventos del PMS atascados en RECIBIDO que se vuelven a encolar: %s', requeued)
    return requeued


def purge_old_events(days=EVENT_RETENTION_DAYS, batch=500):
    """
    Borra por lotes los eventos ERROR/IGNORADO sin cambios desde hace más de `days`: cuenta el
    último intento, para no borrar un error antiguo recién reprocesado. Los PROCESADO
    se quedan (solo llevan property_id): sin ellos, un reenvío del PMS crearía otra
    inspección. Los RECIBIDO siguen pendientes. Devuelve cuántos se borraron.
    """
    old = WebhookEvent.objects.annotate(last_attempt=Coalesce('procesado', 'recibido')).filter(
        estado__in=[WebhookEvent.Estado.ERROR, WebhookEvent.Estado.IGNORADO],
        last_attempt__lt=timezone.now() - timedelta(days=days),
    )
    return _borrar_por_lotes(old, batch)
