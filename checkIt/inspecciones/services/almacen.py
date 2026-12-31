"""
PDF firmado en el storage de Django (S3/R2 en producción, disco local en
desarrollo). Inspeccion.pdf_ruta guarda el nombre dentro del storage.
"""
import datetime
import logging
import secrets

from django.core.exceptions import SuspiciousFileOperation
from django.core.files import File
from django.core.files.storage import default_storage
from django.utils import timezone

from core.observabilidad import avisar

logger = logging.getLogger(__name__)


class StorageUnavailable(Exception):
    """El almacén no responde: no se sabe si el archivo existe. Se puede repetir más tarde."""

    def __init__(self):
        super().__init__('El almacén de archivos no responde; inténtalo de nuevo en unos minutos.')


def _http_status(error):
    """El código HTTP de un error de S3, o None si no llegó a haber respuesta."""
    return getattr(error, 'response', {}).get('ResponseMetadata', {}).get('HTTPStatusCode')


def report_storage_failure(error, inspeccion_id):
    """Lo deja en el log y avisa a Sentry: el cliente solo ve un 503, y una clave caducada no se
    arregla esperando. Sin el texto del error, que puede llevar la URL del objeto."""
    logger.error('El almacén falló con un archivo de la inspección %s: %s %s',
                 inspeccion_id, type(error).__name__, _http_status(error) or '')
    avisar('El almacén de archivos no responde', inspeccion_id=inspeccion_id)


def nombre_pdf(inspeccion_id):
    """Un nombre nuevo para cada versión del PDF. El bucket está bloqueado (WORM): un
    objeto no se puede borrar ni sobrescribir, así que nunca se reutiliza un nombre."""
    marca = timezone.now().astimezone(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    inspeccion_id = int(inspeccion_id)  # nunca una ruta: solo la PK
    return f'informes/{inspeccion_id}/Reclamacion_Fianza_{inspeccion_id}_{marca}_{secrets.token_hex(4)}_Firmada.pdf'


def guardar_pdf(inspeccion_id, ruta_local):
    """Sube el PDF firmado como una versión nueva y devuelve su nombre en el storage.
    Las versiones anteriores se conservan: no se borra nada."""
    nombre = nombre_pdf(inspeccion_id)
    with open(ruta_local, 'rb') as f:
        guardado = default_storage.save(nombre, File(f))
    # Si la tarea descarta luego esta versión, queda huérfana en el bucket (WORM): así se puede rastrear
    logger.info('PDF de la inspección %s subido como %s', inspeccion_id, guardado)
    return guardado


def abrir_pdf(inspeccion):
    """El PDF abierto en binario, o None si no existe (p. ej. una ruta local de un disco ya borrado).
    Si el almacén falla, StorageUnavailable."""
    nombre = inspeccion.pdf_ruta
    if not nombre:
        return None
    try:
        if not default_storage.exists(nombre):
            return None
        pdf = default_storage.open(nombre, 'rb')
        # S3 no lo descarga hasta que se lee: aquí, y no con la respuesta ya a medias
        pdf.file
        return pdf
    except (SuspiciousFileOperation, FileNotFoundError):
        # Ruta absoluta de antes de usar el storage, o borrado entre buscarlo y abrirlo
        return None
    except Exception as e:
        if _http_status(e) == 404:
            return None  # borrado entre abrirlo y descargarlo
        report_storage_failure(e, inspeccion.pk)
        raise StorageUnavailable from e
