"""
Reglas de las inspecciones de entrada y salida (ADR-008). Las comparten la API, el admin y
los eventos del PMS.

Una salida se puede comparar con otra inspección (`baseline`): cualquiera anterior y
completada de la misma propiedad, sea del tipo que sea. Una única revisión entre dos
huéspedes sirve así de salida de uno y de referencia del siguiente.
"""
from ..models import Inspeccion

# El mismo texto si no existe o es de otro cliente: la respuesta no revela cuál de las dos
BASELINE_NOT_FOUND = 'La inspección de referencia no existe.'
LOCKED = 'La inspección está completada: su tipo, su referencia y su propiedad ya no se pueden cambiar.'
BASELINE_IN_USE = 'Otra inspección se compara con esta: no se puede cambiar de propiedad.'
# Lo que queda fijo al completar
LOCKED_FIELDS = ('kind', 'baseline', 'propiedad')
# Lo único que hace falta de una referencia: su manifiesto puede pesar mucho
_RULE_FIELDS = ('pk', 'propiedad_id', 'estado')


def suggested_baseline(propiedad_id):
    """La última inspección completada de la propiedad, o None. Por id: no hay fecha de completado."""
    return Inspeccion.objects.filter(
        propiedad_id=propiedad_id, estado=Inspeccion.Estado.COMPLETADA,
    ).only(*_RULE_FIELDS).order_by('-pk').first()


def baseline_problem(kind, baseline, propiedad_id, inspeccion_id=None):
    """Por qué `baseline` no vale como referencia, o None. Sin `inspeccion_id`, para una nueva."""
    if baseline is None:
        return None
    if kind != Inspeccion.Kind.CHECK_OUT:
        return 'Solo una inspección de salida se compara con otra: quita la referencia.'
    if baseline.propiedad_id != propiedad_id:
        return 'La inspección de referencia es de otra propiedad.'
    if baseline.estado != Inspeccion.Estado.COMPLETADA:
        return 'La inspección de referencia no está completada.'
    # Evita ciclos, y el lector del manifiesto v3 rechaza una referencia que no sea anterior
    if inspeccion_id is not None and baseline.pk >= inspeccion_id:
        return 'La inspección de referencia tiene que ser anterior.'
    return None


def locked_baseline_problem(kind, baseline, propiedad_id, inspeccion_id=None):
    """Lo mismo, releyendo la referencia bloqueada, dentro de la transacción que la va a guardar:
    nadie la borra, la reabre ni la cambia de propiedad entre la comprobación y el guardado.
    Se bloquea después de la inspección que se compara, y siempre es anterior: no hay ciclos."""
    if baseline is None:
        return None
    current = Inspeccion.objects.select_for_update(no_key=True).only(*_RULE_FIELDS).filter(pk=baseline.pk).first()
    if current is None:
        return BASELINE_NOT_FOUND
    return baseline_problem(kind, current, propiedad_id, inspeccion_id)


def is_baseline(inspeccion_id):
    return Inspeccion.objects.filter(baseline_id=inspeccion_id).exists()
