"""Entrada y salida en las integraciones (ADR-008): el check-out del PMS crea una salida con su
referencia, y los webhooks dicen el tipo y con qué inspección se compara."""
import json
from unittest.mock import patch

from django.utils import timezone

from inspecciones.models import Inspeccion
from inspecciones.services.manifiesto import reabrir_manifiesto
from propiedades.models import Propiedad

from .models import WebhookEvent
from .salientes import construir_datos
from .services import procesar_evento
from .tests import BaseIntegracionTest

COMPLETED = Inspeccion.Estado.COMPLETADA


class _Base(BaseIntegracionTest):
    def _completed(self, flat=None, seal=True, **fields):
        inspection = Inspeccion.objects.create(propiedad=flat or self.prop, operario=self.operario, **fields)
        return self._complete(inspection, seal)

    def _complete(self, inspection, seal=True):
        inspection.estado = COMPLETED
        inspection.save(update_fields=['estado'])
        if seal:
            Inspeccion.objects.filter(pk=inspection.pk).update(
                manifiesto_tsa_token=b'token', manifiesto_tsa_timestamp=timezone.now(),
            )
        return Inspeccion.objects.get(pk=inspection.pk)


class PmsCheckoutTest(_Base):
    def _checkout(self, event_id='evt', owner=None):
        event = WebhookEvent.objects.create(
            owner=owner or self.admin, event_id=event_id, tipo='reservation.checkout',
            payload={'data': {'property_id': 'LISTING-42'}},
        )
        event = procesar_evento(event.pk)
        self.assertEqual(event.estado, WebhookEvent.Estado.PROCESADO)
        return event.inspeccion

    def test_creates_a_check_out_against_the_last_completed(self):
        self._completed()
        last = self._completed(kind='CHECK_IN')
        Inspeccion.objects.create(propiedad=self.prop)  # abierta: no vale
        created = self._checkout()
        self.assertEqual((created.kind, created.baseline_id), ('CHECK_OUT', last.pk))
        self.assertEqual((created.estado, created.operario_id), (Inspeccion.Estado.PENDIENTE, None))

    def test_without_a_previous_one_there_is_no_baseline(self):
        created = self._checkout()
        self.assertEqual((created.kind, created.baseline_id), ('CHECK_OUT', None))

    def test_two_clients_with_the_same_listing_id(self):
        other = Propiedad.objects.create(
            owner=self.admin2, nombre='Ajena', direccion='Ajena', external_id='LISTING-42',
        )
        mine, theirs = self._completed(), self._completed(flat=other)
        self.assertEqual(self._checkout('a').baseline_id, mine.pk)
        self.assertEqual(self._checkout('b', owner=self.admin2).baseline_id, theirs.pk)


@patch('integraciones.tasks.entregar_webhook.apply_async')
class OutgoingWebhookTest(_Base):
    def _data(self, inspection):
        return construir_datos('inspeccion.completada', Inspeccion.objects.get(pk=inspection.pk))

    def test_kind_and_baseline(self, _delay):
        base = self._completed(kind='CHECK_IN')
        data = self._data(base)
        self.assertEqual((data['kind'], data['baseline']), ('CHECK_IN', None))
        done = self._completed(kind='CHECK_OUT', baseline=base)
        data = self._data(done)
        self.assertEqual(data['kind'], 'CHECK_OUT')
        self.assertEqual(data['baseline'], {'inspeccion_id': base.pk, 'raiz': base.manifiesto_raiz})

    def test_unspecified_goes_as_null(self, _delay):
        data = self._data(self._completed())
        self.assertEqual((data['kind'], data['baseline']), (None, None))

    def test_unsealed_baseline_goes_without_root(self, _delay):
        base = self._completed(seal=False)
        done = self._completed(kind='CHECK_OUT', baseline=base)
        self.assertEqual(self._data(done)['baseline'], {'inspeccion_id': base.pk, 'raiz': None})

    def test_it_says_what_was_sealed_even_if_the_baseline_is_gone(self, _delay):
        base = self._completed()
        done = self._completed(kind='CHECK_OUT', baseline=base)
        expected = {'inspeccion_id': base.pk, 'raiz': base.manifiesto_raiz}
        reabrir_manifiesto(base.pk)
        self.assertEqual(self._data(done)['baseline'], expected)
        Inspeccion.objects.get(pk=base.pk).delete()
        self.assertEqual(self._data(done)['baseline'], expected)

    def test_reopened_goes_without_root(self, _delay):
        base = self._completed()
        done = self._completed(kind='CHECK_OUT', baseline=base)
        done.estado = Inspeccion.Estado.EN_PROGRESO
        done.save(update_fields=['estado'])
        data = self._data(done)
        self.assertNotIn('manifiesto', data)
        self.assertEqual((data['kind'], data['baseline']), ('CHECK_OUT', {'inspeccion_id': base.pk, 'raiz': None}))

    def test_unreadable_manifest_does_not_block_the_event(self, _delay):
        base = self._completed()
        done = self._completed(kind='CHECK_OUT', baseline=base)
        Inspeccion.objects.filter(pk=done.pk).update(manifiesto={'version': 3, 'hojas': 'x'})
        with self.assertLogs('integraciones.salientes', level='ERROR'):
            data = self._data(done)
        self.assertEqual(data['baseline'], {'inspeccion_id': base.pk, 'raiz': None})

    def test_no_salts_leave(self, _delay):
        done = self._completed(kind='CHECK_OUT', baseline=self._completed())
        self.assertNotIn('"sal"', json.dumps(self._data(done)))
