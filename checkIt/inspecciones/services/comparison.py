"""
Comparación de una inspección de salida con la que tiene de referencia, punto por punto (#17).

Sale solo de lo sellado: el manifiesto de la salida y el de la referencia cuya raíz selló la
salida, aunque después la hayan reabierto. Lo que hoy diga la base de datos no cuenta.

No copia las notas ni las descripciones de la referencia: puede ser la revisión de otro huésped
y ese texto libre puede llevar sus datos.
"""
import logging
import unicodedata
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime

from django.utils.dateparse import parse_datetime

from ..models import Inspeccion
from . import merkle
from .manifiesto import leer_manifiesto
from .verificador_paquete import hoja_de_checklist, hojas_del_manifiesto, inspection_data, version_de

logger = logging.getLogger(__name__)

# Por qué no se puede comparar punto por punto: van en el acta tal cual
NO_ROOT = 'al completar esta inspección, la de referencia no tenía una raíz con sello de tiempo que se pudiera usar'
NOT_AVAILABLE = 'esa versión de la inspección de referencia ya no está disponible en esta cuenta'
UNREADABLE = 'el manifiesto guardado de alguna de las dos no da la raíz sellada'
OLD_FORMAT = 'la referencia se selló con un formato anterior, sin el checklist'
NO_CHECKLIST = 'esta inspección no tiene checklist'
NO_BASELINE_CHECKLIST = 'la inspección de referencia no tiene checklist'


@dataclass(frozen=True)
class SealedPhoto:
    evidencia_id: int
    sha256: str


@dataclass(frozen=True)
class SealedPoint:
    point_id: int
    room: str
    text: str
    result: str | None
    photos: tuple[SealedPhoto, ...]


@dataclass(frozen=True)
class PointPair:
    after: SealedPoint
    before: SealedPoint | None  # None: no figura en la referencia


@dataclass(frozen=True)
class BaselineSeal:
    """Lo que el anexo del acta dice del sello de la referencia. Sin su manifiesto, que lleva notas."""
    version: int | None  # None: no se puede leer
    sealed_at: datetime | None
    reopened: bool


@dataclass(frozen=True)
class Comparison:
    """`problem` dice por qué no se puede comparar; entonces no hay puntos."""
    baseline_id: int
    problem: str | None = None
    pairs: tuple[PointPair, ...] = ()
    removed: tuple[SealedPoint, ...] = ()  # solo figuran en la referencia
    seal: BaselineSeal | None = None  # None: esa versión ya no está


def find_sealed_root(inspeccion_id, owner_id, root):
    """(manifiesto, hora del sello, si se reabrió) de esa raíz en la inspección de referencia:
    en el manifiesto vigente o en uno archivado. None si ya no está."""
    row = Inspeccion.objects.filter(pk=inspeccion_id, propiedad__owner_id=owner_id).values(
        'manifiesto', 'manifiesto_raiz', 'manifiesto_tsa_timestamp', 'manifiestos_anteriores',
    ).first()
    if row is None:
        return None
    if row['manifiesto_raiz'] == root:
        return row['manifiesto'], row['manifiesto_tsa_timestamp'], False
    for archived in row['manifiestos_anteriores'] or []:
        if archived.get('raiz') == root:
            return archived.get('manifiesto'), parse_datetime(archived.get('tsa_timestamp') or ''), True
    return None


def baseline_seal(found):
    """BaselineSeal de lo que devuelve `find_sealed_root`."""
    if found is None:
        return None
    manifest, sealed_at, reopened = found
    return BaselineSeal(leer_manifiesto(manifest)[0], sealed_at, reopened)


def _gives_root(manifest, root):
    """Si el manifiesto se puede leer y es el de esa raíz: la columna y el JSON son datos aparte."""
    try:
        return merkle.raiz(hojas_del_manifiesto(manifest)).hex() == root
    except (ValueError, TypeError, KeyError):
        return False


def _sealed_points(manifest):
    """Los puntos sellados, en orden, o None si no hay checklist sellado."""
    leaf = hoja_de_checklist(manifest)
    if leaf is None:
        return None
    hashes = {h['evidencia']: h['sha256'] for h in manifest['hojas'] if h['tipo'] == 'foto'}
    return [
        SealedPoint(
            point_id=point['id'], room=room['nombre'], text=point['texto'], result=point['resultado'],
            # Una foto sin hoja propia no está sellada: no se puede enseñar como tal
            photos=tuple(SealedPhoto(pk, hashes[pk]) for pk in point['evidencias'] if pk in hashes),
        )
        for room in leaf['checklist']['estancias'] for point in room['puntos']
    ]


def sealed_points(inspeccion):
    """Los puntos del checklist que selló esta inspección, en orden. Vacío si no hay checklist
    sellado o si el manifiesto guardado no da la raíz."""
    manifest = inspeccion.manifiesto
    if not inspeccion.manifiesto_raiz or not _gives_root(manifest, inspeccion.manifiesto_raiz):
        return []
    try:
        return (_sealed_points(manifest) or []) if version_de(manifest) >= 2 else []
    except (KeyError, TypeError):
        logger.error('Checklist sellado con otra forma en la inspección %s', inspeccion.pk)
        return []


def _same_text(text):
    """Solo sin mayúsculas ni espacios de más, que es lo que distingue una plantilla."""
    return ' '.join(unicodedata.normalize('NFC', text).casefold().split())


def _normalize(text):
    """Sin mayúsculas, tildes ni espacios de más: «Baño » y «baño» son la misma estancia."""
    decomposed = unicodedata.normalize('NFKD', text.casefold())
    return ' '.join(''.join(c for c in decomposed if not unicodedata.combining(c)).split())


def _pair(after, before):
    """Por estancia y texto; los repetidos, por orden. Los puntos se copian de una plantilla que
    pudo cambiar entre las dos: sus números no coinciden nunca. Primero los de texto igual: «Baño»
    y «Bano» pueden convivir en una plantilla, y no se deben cruzar."""
    found, left = {}, list(before)
    for key in (_same_text, _normalize):
        pending = defaultdict(deque)
        for point in left:
            pending[key(point.room), key(point.text)].append(point)
        for point in after:
            same = pending[key(point.room), key(point.text)]
            if same and point.point_id not in found:
                found[point.point_id] = same.popleft()
        used = {point.point_id for point in found.values()}
        left = [point for point in before if point.point_id not in used]
    return tuple(PointPair(point, found.get(point.point_id)) for point in after), tuple(left)


def compare_with_baseline(inspeccion):
    """La comparación sellada, o None si esta inspección no lleva una referencia sellada."""
    manifest = inspeccion.manifiesto
    if not inspeccion.manifiesto_raiz or not _gives_root(manifest, inspeccion.manifiesto_raiz):
        # Sin manifiesto legible no se sabe qué referencia se selló; el acta ya avisa de ello
        return None
    sealed = inspection_data(manifest)
    baseline = sealed and sealed['baseline']
    if not baseline:
        return None

    seal = None

    def impossible(problem):
        return Comparison(baseline['inspeccion'], problem=problem, seal=seal)

    if baseline['raiz'] is None:
        return impossible(NO_ROOT)
    found = find_sealed_root(baseline['inspeccion'], inspeccion.propiedad.owner_id, baseline['raiz'])
    if found is None:
        return impossible(NOT_AVAILABLE)
    seal = baseline_seal(found)
    old_manifest = found[0]
    if not _gives_root(old_manifest, baseline['raiz']):
        logger.error(
            'Comparación de la inspección %s: el manifiesto guardado de la %s no da la raíz sellada',
            inspeccion.pk, baseline['inspeccion'],
        )
        return impossible(UNREADABLE)
    if version_de(old_manifest) < 2:
        return impossible(OLD_FORMAT)
    try:
        after, before = _sealed_points(manifest), _sealed_points(old_manifest)
    except (KeyError, TypeError):
        # El sello cubre el checklist tal cual: con otra forma, no se sabe explicar
        logger.error('Comparación de la inspección %s: checklist sellado con otra forma', inspeccion.pk)
        return impossible(UNREADABLE)
    if after is None:
        return impossible(NO_CHECKLIST)
    if before is None:
        return impossible(NO_BASELINE_CHECKLIST)
    pairs, removed = _pair(after, before)
    return Comparison(baseline['inspeccion'], pairs=pairs, removed=removed, seal=seal)
