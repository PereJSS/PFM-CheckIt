"""Un evento del PMS cuya tarea se perdió no espera en RECIBIDO a que el PMS lo reenvíe."""
from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.utils import timezone

from inspecciones.models import Inspeccion

from . import tasks
from .models import WebhookEvent
from .tests import BaseIntegracionTest

Estado = WebhookEvent.Estado


@patch('integraciones.tasks.procesar_evento_pms.apply_async')
class PmsSweepTest(BaseIntegracionTest):
    def _event(self, event_id, estado=Estado.RECIBIDO, minutes=11):
        event = WebhookEvent.objects.create(
            owner=self.admin, event_id=event_id, tipo='reservation.checkout', estado=estado,
            payload={'data': {'property_id': 'LISTING-42'}},
        )
        WebhookEvent.objects.filter(pk=event.pk).update(recibido=timezone.now() - timedelta(minutes=minutes))
        return event

    def test_requeues_only_the_stuck_ones_oldest_first(self, enqueue):
        newer, older = self._event('a', minutes=11), self._event('b', minutes=600)
        self._event('reciente', minutes=9)
        for estado in (Estado.PROCESADO, Estado.IGNORADO, Estado.ERROR):
            self._event(estado, estado)
        self.assertEqual(tasks.requeue_stuck_pms_events(), 2)
        self.assertEqual([c.kwargs['args'] for c in enqueue.call_args_list], [[older.pk], [newer.pk]])

    def test_a_copy_that_waits_too_long_expires_before_the_next_sweep(self, enqueue):
        # Con la cola parada, cada barrido encolaría otra copia y se acumularían
        self._event('a')
        tasks.requeue_stuck_pms_events()
        schedule = settings.CELERY_BEAT_SCHEDULE['reencolar-eventos-pms']
        self.assertEqual(schedule['task'], tasks.requeue_stuck_pms_events.name)
        self.assertLessEqual(enqueue.call_args.kwargs['expires'], schedule['schedule'])
        self.assertIs(enqueue.call_args.kwargs['retry'], False)

    def test_processing_the_same_event_twice_creates_one_inspection(self, enqueue):
        event = self._event('a')
        tasks.requeue_stuck_pms_events()
        for _ in range(2):  # la copia del barrido y la original, que solo iba con retraso
            tasks.procesar_evento_pms.apply(args=enqueue.call_args.kwargs['args']).get()
        event.refresh_from_db()
        self.assertEqual(event.estado, Estado.PROCESADO)
        self.assertEqual(Inspeccion.objects.filter(webhook_events=event).count(), 1)
        self.assertEqual(Inspeccion.objects.count(), 1)

    def test_a_broker_down_stops_the_sweep_and_leaves_them_pending(self, enqueue):
        enqueue.side_effect = ConnectionError()
        events = [self._event('a'), self._event('b')]
        with self.assertLogs('integraciones.services', level='WARNING'):
            self.assertEqual(tasks.requeue_stuck_pms_events(), 0)
        enqueue.assert_called_once()
        self.assertEqual(WebhookEvent.objects.filter(pk__in=[e.pk for e in events], estado=Estado.RECIBIDO).count(), 2)
