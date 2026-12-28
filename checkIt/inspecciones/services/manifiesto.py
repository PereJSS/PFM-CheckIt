"""
Manifiesto Merkle por inspección.

Al completarse la inspección se congela, en la misma transacción, la lista
ordenada de sus evidencias (hash de la foto y metadatos declarados con sal), el
tipo de inspección con la raíz de aquella con la que se compara y, si lo hay, el
checklist (manifiesto v3, ADR-005 y ADR-008), y después se sella con la TSA del perfil
``manifiesto`` solo la raíz del árbol: un sello por inspección en vez de uno
por foto. Cada foto se puede probar después con su ruta de inclusión (ver
services/merkle.py).

Mientras la inspección siga completada, el manifiesto no se recalcula: el
reintento sella exactamente la raíz congelada. Si se reabre, el manifiesto
sellado se archiva en ``manifiestos_anteriores`` y el siguiente completado
congela uno nuevo.
"""
import base64
import logging
import re
import secrets

from django.db import transaction
from django.utils import timezone

from ..models import Inspeccion
from . import merkle
from .tsa import PERFIL_MANIFIESTO, solicitar_sello_tiempo
from .verificador_paquete import (
    CAMPOS_SELLADOS,
    hoja_de_checklist,
    hojas_del_manifiesto,
    inspection_data,
    tiene_foto,
    version_de,
)

logger = logging.getLogger(__name__)

VERSION_MANIFIESTO = 3
_BYTES_SAL = 16
_HASH_HEX = re.compile(r'^[0-9a-f]{64}$')
# La de un manifiesto sin hojas: es siempre la misma y no identifica ninguna inspección
_EMPTY_ROOT = merkle.raiz([]).hex()

_CAMPOS_VACIOS = {
    'manifiesto': None,
    'manifiesto_raiz': None,
    'manifiesto_tsa_token': None,
    'manifiesto_tsa_timestamp': None,
    'manifiesto_tsa_url': '',
    'manifiesto_tsa_cualificada': False,
    'manifiesto_tsa_verificado': False,
    'manifiesto_tsa_ultimo_intento': None,
    # El PDF del completado anterior no describe la inspección reabierta
    'pdf_estado': Inspeccion.PdfEstado.PENDIENTE,
}

# Lo que escribe cada UPDATE: el post_save refresca estos campos en la instancia
CAMPOS_AL_CONGELAR = ('manifiesto', 'manifiesto_raiz')
CAMPOS_AL_REABRIR = (*_CAMPOS_VACIOS, 'manifiestos_anteriores')


class ManifiestoNoSellable(ValueError):
    """Alguna hoja no cumple el formato (p. ej. supera el tope de bytes): mejor no
    completar que sellar algo que verificar.py no podría comprobar."""


def _sal():
    # Aleatoria por hoja: sin ella, el hash de los metadatos dejaría adivinar «Cocina»
    return secrets.token_hex(_BYTES_SAL)


def _declarados(inspeccion):
    """(id, hash válido o None, metadatos sin sal) de cada evidencia, por id. Lo que se
    sella de cada foto: tal como está en la BD, lo vacío como None."""
    filas = inspeccion.evidencias.order_by('pk').values_list(
        'pk', 'hash_sha256', 'estancia', 'descripcion', 'punto_id', 'capturada_en',
    )
    for evidencia_id, hash_sha256, estancia, descripcion, punto_id, capturada_en in filas:
        hash_txt = (hash_sha256 or '').strip().lower()
        yield evidencia_id, hash_txt if _HASH_HEX.match(hash_txt) else None, {
            'evidencia': evidencia_id,
            'estancia': estancia,
            'descripcion': descripcion,
            'punto': punto_id,
            'capturada_en': capturada_en.isoformat() if capturada_en else None,
        }


def _sealed_baseline(inspeccion):
    """La referencia de una salida tal como se sella: su número y su raíz, o None.

    La raíz solo si ya tiene sello de tiempo: entonces, si reabren la referencia, se archiva y
    se puede seguir enseñando. Sin una que sirva es null, y el acta lo dice: completar no se
    bloquea nunca por la referencia, que el operario no puede arreglar."""
    baseline_id = inspeccion.baseline_id
    if baseline_id is None:
        return None
    if inspeccion.kind != Inspeccion.Kind.CHECK_OUT or baseline_id >= inspeccion.pk:
        # La API y el admin no lo permiten, y verificar.py rechazaría el manifiesto
        logger.error('Inspección %s: su referencia %s no es válida y no se sella', inspeccion.pk, baseline_id)
        return None
    # De la base de datos y en una sola fila: la raíz y el sello tienen que ser del mismo momento
    raiz = Inspeccion.objects.filter(
        pk=baseline_id, propiedad_id=inspeccion.propiedad_id, manifiesto_tsa_token__isnull=False,
    ).values_list('manifiesto_raiz', flat=True).first()
    if not raiz or not _HASH_HEX.match(raiz) or raiz == _EMPTY_ROOT:
        raiz = None
    return {'inspeccion': baseline_id, 'raiz': raiz}


def construir_manifiesto(inspeccion):
    """Manifiesto v3 (ADR-005 y ADR-008): una hoja por foto con sus metadatos declarados y su
    sal, ordenadas por id de evidencia; una con el tipo de la inspección, su propiedad y su
    referencia; y una final con el checklist si lo hay. La raíz
    (RFC 6962, hex) la calcula la misma referencia que usa verificar.py."""
    from .checklist import checklist_canonico

    hojas = []
    for evidencia_id, hash_txt, metadatos in _declarados(inspeccion):
        if hash_txt:
            hojas.append({
                'tipo': 'foto', 'evidencia': evidencia_id, 'sha256': hash_txt,
                'metadatos': {**metadatos, 'sal': _sal()},
            })
        else:
            # La subida ya rechaza hashes mal formados: esto solo afecta a datos antiguos
            logger.warning(
                'Evidencia %s sin hash SHA-256 válido: queda fuera del manifiesto de la inspección %s',
                evidencia_id, inspeccion.pk,
            )
    hojas.append({'tipo': 'inspeccion', 'metadatos': {
        'inspeccion': inspeccion.pk,
        'propiedad': inspeccion.propiedad_id,
        'kind': inspeccion.kind or None,
        'baseline': _sealed_baseline(inspeccion),
        'sal': _sal(),
    }})
    checklist = checklist_canonico(inspeccion)
    if checklist is not None:
        hojas.append({'tipo': 'checklist', 'checklist': checklist, 'sal': _sal()})
    manifiesto = {
        'version': VERSION_MANIFIESTO,
        'inspeccion': inspeccion.pk,
        'algoritmo': 'sha256',
        'arbol': 'RFC6962-SHA256',
        'hojas': hojas,
    }
    try:
        manifiesto['raiz'] = merkle.raiz(hojas_del_manifiesto(manifiesto)).hex()
    except ValueError as e:
        logger.warning('Manifiesto de la inspección %s no sellable: %s', inspeccion.pk, e)
        raise ManifiestoNoSellable(str(e)) from e
    return manifiesto


def leer_manifiesto(manifiesto):
    """(versión, número de fotos) de un manifiesto guardado, validado con la misma
    referencia que verificar.py; (None, None) si no se puede interpretar. Quien lo llama
    decide cómo avisar: un manifiesto ilegible no es ni v1 ni v2."""
    try:
        hojas_del_manifiesto(manifiesto)
        version = version_de(manifiesto)
    except (ValueError, TypeError, KeyError):
        return None, None
    return version, sum(1 for hoja in manifiesto['hojas'] if tiene_foto(hoja, version))


def diferencias_con_lo_sellado(inspeccion):
    """Lo que en la BD ya no es lo sellado en un manifiesto legible (v2 o v3): textos cortos para
    el log y el acta. Vacía si coincide, si es v1 o si no hay manifiesto."""
    from .checklist import checklist_canonico

    manifiesto = inspeccion.manifiesto
    if not inspeccion.manifiesto_raiz or leer_manifiesto(manifiesto)[0] not in (2, 3):
        return []
    actuales = {evidencia_id: (sha256, metadatos) for evidencia_id, sha256, metadatos in _declarados(inspeccion)}
    diferencias = []
    sealed = inspection_data(manifiesto)
    if sealed is not None:
        if sealed['inspeccion'] != inspeccion.pk:
            diferencias.append('la inspección')
        if sealed['propiedad'] != inspeccion.propiedad_id:
            diferencias.append('la propiedad')
        if sealed['kind'] != (inspeccion.kind or None):
            diferencias.append('el tipo de inspección')
        sealed_id = sealed['baseline']['inspeccion'] if sealed['baseline'] else None
        # Borrar la referencia deja el campo vacío: no es un cambio de lo sellado
        deleted = inspeccion.baseline_id is None and not Inspeccion.objects.filter(pk=sealed_id).exists()
        if sealed_id != inspeccion.baseline_id and not deleted:
            diferencias.append('la inspección de referencia')
    for hoja in manifiesto['hojas']:
        if hoja['tipo'] == 'inspeccion':
            continue
        if hoja['tipo'] == 'checklist':
            if hoja['checklist'] != checklist_canonico(inspeccion):
                diferencias.append('el checklist')
            continue
        actual = actuales.get(hoja['evidencia'])
        if actual is None:
            diferencias.append(f'la evidencia {hoja["evidencia"]} ya no está')
            continue
        sha256, metadatos = actual
        if hoja['tipo'] == 'foto' and hoja['sha256'] != sha256:
            diferencias.append(f'la huella de la evidencia {hoja["evidencia"]}')
        campos = [c for c in CAMPOS_SELLADOS if hoja['metadatos'].get(c) != metadatos[c]]
        if campos:
            diferencias.append(f'{", ".join(campos)} de la evidencia {hoja["evidencia"]}')
    if hoja_de_checklist(manifiesto) is None and checklist_canonico(inspeccion) is not None:
        diferencias.append('el checklist (no estaba al completar)')
    return diferencias


def congelar_manifiesto(inspeccion_id):
    """Congela el manifiesto si aún no lo está. Sin red: se llama dentro de la transacción del completado.

    Bloquea la fila de la inspección para que no entren evidencias mientras se leen
    (upload_evidence toma el mismo bloqueo).
    """
    with transaction.atomic():
        inspeccion = Inspeccion.objects.select_for_update().filter(pk=inspeccion_id).first()
        if inspeccion is None or inspeccion.manifiesto_raiz:
            return
        manifiesto = construir_manifiesto(inspeccion)
        Inspeccion.objects.filter(pk=inspeccion_id, manifiesto_raiz__isnull=True).update(
            manifiesto=manifiesto, manifiesto_raiz=manifiesto['raiz'],
        )


def reabrir_manifiesto(inspeccion_id):
    """Al salir de COMPLETADA: archiva el manifiesto sellado (si lo hay), deja los campos
    vacíos y lo anuncia en la misma transacción."""
    from ..signals import anunciar, manifiesto_reabierto
    from .checklist import checklist_canonico

    with transaction.atomic():
        inspeccion = Inspeccion.objects.select_for_update().filter(pk=inspeccion_id).first()
        if inspeccion is None or not inspeccion.manifiesto_raiz:
            return
        anteriores = list(inspeccion.manifiestos_anteriores or [])
        ts = inspeccion.manifiesto_tsa_timestamp
        ts_iso = ts.isoformat() if ts else None
        if inspeccion.manifiesto_tsa_token:
            anteriores.append({
                'manifiesto': inspeccion.manifiesto,
                'raiz': inspeccion.manifiesto_raiz,
                'tsa_token': base64.b64encode(bytes(inspeccion.manifiesto_tsa_token)).decode('ascii'),
                'tsa_timestamp': ts_iso,
                'tsa_url': inspeccion.manifiesto_tsa_url,
                'tsa_cualificada': inspeccion.manifiesto_tsa_cualificada,
                'tsa_verificado': inspeccion.manifiesto_tsa_verificado,
                'archivado': timezone.now().isoformat(),
            })
            # v1: el checklist tal como estaba al completar, fuera del sello (única copia).
            # En v2 ya va sellado dentro del manifiesto archivado: una copia de la BD
            # podría no coincidir con lo sellado
            checklist = checklist_canonico(inspeccion) if leer_manifiesto(inspeccion.manifiesto)[0] == 1 else None
            if checklist is not None:
                anteriores[-1]['checklist'] = checklist
        Inspeccion.objects.filter(pk=inspeccion_id).update(manifiestos_anteriores=anteriores, **_CAMPOS_VACIOS)
        # El PMS que guardó la raíz sabe que ya no vale. También sin sello: la raíz
        # pudo salir en inspeccion.completada.
        anunciar(
            manifiesto_reabierto, inspeccion_id, raiz=inspeccion.manifiesto_raiz,
            sellada=bool(inspeccion.manifiesto_tsa_token), tsa_timestamp=ts_iso,
        )


def sellar_manifiesto(inspeccion_id):
    """Congela (si hace falta) y sella el manifiesto. Devuelve True si queda sellado.

    Idempotente y seguro entre procesos: el sello se guarda con un UPDATE
    condicional, así que nunca se pisa uno ya puesto ni se sella una raíz que
    ya no es la vigente. La llamada a la TSA va fuera de cualquier transacción.
    """
    inspeccion = Inspeccion.objects.filter(pk=inspeccion_id).first()
    if inspeccion is None or inspeccion.estado != Inspeccion.Estado.COMPLETADA:
        return False
    if inspeccion.manifiesto_tsa_token:
        return True

    pendientes = Inspeccion.objects.filter(pk=inspeccion_id)
    # Inspecciones completadas sin pasar por la señal (p. ej. con queryset.update())
    if not inspeccion.manifiesto_raiz:
        try:
            congelar_manifiesto(inspeccion_id)
        except ManifiestoNoSellable:
            # Sin esto, la inspección encabezaría siempre la cola del re-sellado y cortaría
            # el lote; el intento queda anotado para que rote
            pendientes.update(manifiesto_tsa_ultimo_intento=timezone.now())
            logger.error(
                'Inspección %s completada sin manifiesto: no se puede sellar (hoja demasiado grande)',
                inspeccion_id,
            )
            return False
    raiz = pendientes.values_list('manifiesto_raiz', flat=True).first()
    if not raiz:
        return False

    pendientes.update(manifiesto_tsa_ultimo_intento=timezone.now())
    datos = solicitar_sello_tiempo(raiz, perfil=PERFIL_MANIFIESTO)
    if not datos or not datos.get('token'):
        logger.warning('Manifiesto de la inspección %s sin sellar (TSA no disponible)', inspeccion_id)
        return False

    from ..signals import anunciar, manifiesto_sellado

    # El aviso va en la transacción del sello: si el worker muere tras el commit,
    # el evento ya está en el outbox de webhooks
    with transaction.atomic():
        sellada = pendientes.filter(
            estado=Inspeccion.Estado.COMPLETADA, manifiesto_raiz=raiz, manifiesto_tsa_token__isnull=True,
        ).update(
            manifiesto_tsa_token=datos['token'],
            manifiesto_tsa_timestamp=datos.get('timestamp'),
            manifiesto_tsa_url=datos.get('url') or '',
            manifiesto_tsa_cualificada=bool(datos.get('cualificada')),
            manifiesto_tsa_verificado=bool(datos.get('verificado')),
        )
        if sellada:
            anunciar(manifiesto_sellado, inspeccion_id, raiz=raiz)
    return pendientes.filter(manifiesto_raiz=raiz, manifiesto_tsa_token__isnull=False).exists()
