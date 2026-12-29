"""
Detecta transiciones de Inspeccion para emitir webhooks salientes: pre_save
recuerda el estado anterior y post_save compara. Las transiciones guardadas con
un UPDATE condicional llegan por las señales propias de inspecciones.signals.

Orden: `inspecciones` va antes que `integraciones` en INSTALLED_APPS, así que su
post_save congela el manifiesto antes de que aquí se emita inspeccion.completada
(con la raíz en el payload). test_completada_lleva_la_raiz_congelada_sin_sello lo fija.
"""
import logging

from celery.exceptions import SoftTimeLimitExceeded
from decouple import config
from django.db import OperationalError, connections, transaction
from django.db.models.signals import post_save, pre_delete, pre_save
from django.dispatch import receiver
from rest_framework import status
from rest_framework.exceptions import APIException

from inspecciones.models import Inspeccion
from inspecciones.signals import manifiesto_reabierto, manifiesto_sellado, pdf_listo

from .models import (
    EVENTO_INSPECCION_COMPLETADA, EVENTO_INSPECCION_REABIERTA, EVENTO_MANIFIESTO_SELLADO, EVENTO_PDF_LISTO,
    EventoSaliente, WebhookDestino,
)

logger = logging.getLogger(__name__)

CAMPOS_VIGILADOS = ('estado', 'pdf_estado')


@receiver(pre_save, sender=Inspeccion, dispatch_uid='integraciones_inspeccion_pre_save')
def recordar_estado_anterior(sender, instance, update_fields=None, raw=False, **kwargs):
    instance._webhook_anterior = None
    if raw or instance.pk is None:
        return
    # Guardados parciales que no tocan los campos vigilados: sin consulta extra
    if update_fields is not None and not set(update_fields) & set(CAMPOS_VIGILADOS):
        return
    instance._webhook_anterior = (
        Inspeccion.objects.filter(pk=instance.pk).values(*CAMPOS_VIGILADOS).first()
    )


@receiver(post_save, sender=Inspeccion, dispatch_uid='integraciones_inspeccion_post_save')
def emitir_transiciones(sender, instance, created=False, raw=False, **kwargs):
    if raw:
        return
    anterior = getattr(instance, '_webhook_anterior', None) or {}
    instance._webhook_anterior = None
    if not created and not anterior:
        return

    eventos = []
    if instance.estado == Inspeccion.Estado.COMPLETADA and anterior.get('estado') != Inspeccion.Estado.COMPLETADA:
        eventos.append(EVENTO_INSPECCION_COMPLETADA)
    if instance.pdf_estado == Inspeccion.PdfEstado.LISTO and anterior.get('pdf_estado') != Inspeccion.PdfEstado.LISTO:
        eventos.append(EVENTO_PDF_LISTO)
    for tipo in eventos:
        _emitir(tipo, instance)


@receiver(pdf_listo, dispatch_uid='integraciones_pdf_listo')
def emitir_pdf_listo(sender, inspeccion, **kwargs):
    _emitir(EVENTO_PDF_LISTO, inspeccion)


@receiver(manifiesto_sellado, dispatch_uid='integraciones_manifiesto_sellado')
def emitir_manifiesto_sellado(sender, inspeccion, raiz=None, **kwargs):
    # Reabierta entre el sello y el aviso: el payload ya no llevaría la raíz sellada
    if raiz and inspeccion.manifiesto_raiz != raiz:
        logger.info('Manifiesto de la inspección %s reabierto tras sellarse: no se emite', inspeccion.pk)
        return
    _emitir(EVENTO_MANIFIESTO_SELLADO, inspeccion)


@receiver(manifiesto_reabierto, dispatch_uid='integraciones_manifiesto_reabierto')
def emitir_inspeccion_reabierta(sender, inspeccion, raiz=None, sellada=False, tsa_timestamp=None, **kwargs):
    # La raíz ya no está en la inspección: viaja en el evento
    reapertura = {'raiz': raiz, 'sellada': sellada, 'tsa_timestamp': tsa_timestamp}
    _emitir(EVENTO_INSPECCION_REABIERTA, inspeccion, extra={'reapertura': reapertura})


def _emitir(tipo, inspeccion, extra=None):
    from .salientes import emitir_evento

    try:
        # Savepoint: un fallo al emitir no debe romper el guardado de la inspección
        with transaction.atomic():
            emitir_evento(tipo, inspeccion, extra=extra)
    except SoftTimeLimitExceeded:
        raise  # no es un fallo al avisar: es la tarea entera la que se corta (ver anunciar)
    except Exception:
        # Con `extra`: es lo único que no se puede reconstruir (p. ej. la raíz reabierta)
        logger.exception("No se pudo emitir el webhook %s de la inspección %s (extra=%s)", tipo, inspeccion.pk, extra)


# Tope de espera de un borrado a un despacho que tiene bloqueado lo que se borra. Un despacho
# no hace red dentro de la transacción (milisegundos): solo se alcanza si uno se cuelga, y
# así el DELETE responde 503 en vez de ocupar un worker de gunicorn hasta su timeout (30 s)
# Entre 0,1 y 20 s: 0 sería esperar sin límite en Postgres y un negativo rompería cada borrado.
# En una cascada (usuario, propiedad con varias inspecciones) el tope es por consulta; con
# Celery en un solo proceso no hay más de un despacho del barrido a la vez.
ESPERA_BORRADO_MIN_SEG, ESPERA_BORRADO_MAX_SEG = 0.1, 20.0


def _espera_borrado(valor):
    try:
        segundos = float(valor)
    except (TypeError, ValueError):
        segundos = float('nan')
    if not ESPERA_BORRADO_MIN_SEG <= segundos <= ESPERA_BORRADO_MAX_SEG:  # también NaN
        limitado = 5.0 if segundos != segundos else min(max(segundos, ESPERA_BORRADO_MIN_SEG), ESPERA_BORRADO_MAX_SEG)
        logger.warning('WEBHOOK_BORRADO_ESPERA_SEG=%r fuera de %s–%s s: se usa %s',
                       valor, ESPERA_BORRADO_MIN_SEG, ESPERA_BORRADO_MAX_SEG, limitado)
        return limitado
    return segundos


ESPERA_BORRADO_SEG = _espera_borrado(config('WEBHOOK_BORRADO_ESPERA_SEG', default='5'))
_LOCK_NOT_AVAILABLE = '55P03'


class BorradoOcupado(APIException):
    """Lanzada desde una señal: la API responde 503 con Retry-After (DRF lo pone con `wait`),
    también en las cascadas desde otras vistas. En el admin, un aviso y vuelta a la página
    (integraciones/middleware.py); en el shell, la excepción. En todos los casos no se borra
    nada. Solo pasa si un despacho se cuelga."""
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_detail = 'Se están enviando webhooks de este elemento. Vuelve a intentarlo en unos segundos.'
    default_code = 'borrado_ocupado'

    def __init__(self, espera):
        super().__init__()
        self.wait = max(int(espera), 1)


def _bloquear_con_tope(using, consulta, que):
    """SELECT … FOR UPDATE de `consulta` esperando como mucho ESPERA_BORRADO_SEG.

    El tope (SET LOCAL) solo dura esta consulta: después se vuelve al lock_timeout que
    hubiera, para no cambiar el resto del borrado ni de la transacción que lo envuelve.
    """
    conexion = connections[using]
    if conexion.vendor != 'postgresql':
        # SQLite no bloquea filas: no hay nada que esperar
        list(consulta.select_for_update().values_list('pk'))
        return
    with conexion.cursor() as cursor:
        cursor.execute('SHOW lock_timeout')
        anterior = cursor.fetchone()[0]
        cursor.execute("SELECT set_config('lock_timeout', %s, true)", [f'{int(ESPERA_BORRADO_SEG * 1000)}ms'])
    try:
        list(consulta.select_for_update().values_list('pk'))
    except OperationalError as exc:
        causa = exc.__cause__
        # sqlstate en psycopg 3; pgcode en psycopg 2
        if (getattr(causa, 'sqlstate', None) or getattr(causa, 'pgcode', None)) != _LOCK_NOT_AVAILABLE:
            raise
        logger.warning('Borrado de %s rechazado: un despacho de webhooks lo tiene bloqueado más de %s s',
                       que, ESPERA_BORRADO_SEG)
        raise BorradoOcupado(ESPERA_BORRADO_SEG) from exc
    with conexion.cursor() as cursor:
        cursor.execute("SELECT set_config('lock_timeout', %s, true)", [anterior])


@receiver(pre_delete, sender=WebhookDestino, dispatch_uid='integraciones_destino_pre_delete')
def esperar_despacho_antes_de_borrar(sender, instance, using, **kwargs):
    """
    Un despacho que ya tomó el número de un destino lo tiene bloqueado hasta confirmar
    su entrega. Django busca las entregas a borrar antes, pero las borra después de las
    señales: bloqueando aquí, el borrado espera al despacho y se lleva también su entrega
    (si no, falla por la clave ajena). Cubre la API, el admin y la cascada de un usuario.
    """
    _bloquear_con_tope(using, WebhookDestino._base_manager.using(using).filter(pk=instance.pk),
                       f'destino {instance.pk}')


@receiver(pre_delete, sender=Inspeccion, dispatch_uid='integraciones_inspeccion_pre_delete')
def esperar_despacho_antes_de_borrar_inspeccion(sender, instance, using, **kwargs):
    """
    Un despacho tiene bloqueado su evento hasta confirmar las entregas, que apuntan a la
    inspección. Django pone a NULL la inspección de las entregas antes que la de los eventos:
    sin esperar aquí, la entrega que el despacho confirma después rompería la clave ajena.
    Bloqueando sus eventos pendientes, el borrado espera al despacho y la consulta que pone
    a NULL las entregas (se ejecuta después de las señales) ya ve la nueva. Si el despacho
    llega después, encuentra el evento sin inspección y lo descarta.
    """
    _bloquear_con_tope(using, EventoSaliente._base_manager.using(using).filter(
        inspeccion_id=instance.pk, estado=EventoSaliente.Estado.PENDIENTE,
    ).order_by('pk'), f'inspección {instance.pk}')
