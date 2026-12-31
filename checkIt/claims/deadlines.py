"""Plazos de Airbnb para reclamar un daño. Todo lo que depende de sus términos está aquí: si los
cambian, se cambia aquí y se actualiza CONSULTED."""
import datetime
from zoneinfo import ZoneInfo

from django.utils import timezone

SOURCE = 'https://www.airbnb.com/help/article/2869'
CONSULTED = datetime.date(2026, 12, 28)
# Los términos dan 14 días para pedir el dinero al huésped y 30 para las pruebas; la guía de ayuda
# dice 14 para todo: se recomienda hacerlo antes del primero
REQUEST_DAYS = 14
EVIDENCE_DAYS = 30


def local_today():
    """El día del cliente, no el de UTC: por la noche no son el mismo."""
    return timezone.localdate(timezone=ZoneInfo('Europe/Madrid'))


def deadlines(checkout_date, today=None):
    """Las fechas límite contadas desde el día de salida del huésped, o None si no se sabe.
    `days_left` es 0 el último día y negativo cuando ya ha pasado."""
    if checkout_date is None:
        return None
    today = today or local_today()

    def limit(days):
        date = checkout_date + datetime.timedelta(days=days)
        return {'date': date, 'days_left': (date - today).days}

    return {
        'request': limit(REQUEST_DAYS), 'evidence': limit(EVIDENCE_DAYS), 'source': SOURCE, 'consulted': CONSULTED,
    }
