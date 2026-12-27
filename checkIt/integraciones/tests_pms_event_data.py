"""RGPD: de cada evento del PMS solo se guarda lo que se usa, y lo que no creó inspección se purga."""
from datetime import timedelta
from importlib import import_module
from unittest.mock import patch

from django.apps import apps
from django.conf import settings
from django.db.models import QuerySet
from django.utils import timezone

from inspecciones.models import Inspeccion

from . import services, tasks
from .models import WebhookEvent
from .tests import BaseIntegracionTest, _checkout

GUEST_DATA = {'guest': {'name': 'Ana Pérez', 'email': 'ana@example.com'}, 'reservation_id': 'R-1'}
Estado = WebhookEvent.Estado


@patch('integraciones.tasks.procesar_evento_pms.apply_async')
class PmsEventDataTest(BaseIntegracionTest):
    def test_checkout_solo_guarda_property_id(self, _delay):
        body = _checkout()
        body['data'].update(GUEST_DATA)
        self.assertEqual(self._post_webhook(body).status_code, 202)
        evento = WebhookEvent.objects.get()
        self.assertEqual(evento.payload, {'data': {'property_id': 'LISTING-42'}})
        self.assertEqual(services.procesar_evento(evento.pk).estado, Estado.PROCESADO)

    def test_tipo_no_soportado_no_guarda_datos(self, _delay):
        body = {'event_id': 'e', 'event_type': 'reservation.created', 'data': {'property_id': 'X', **GUEST_DATA}}
        self.assertEqual(self._post_webhook(body).status_code, 202)
        self.assertEqual(WebhookEvent.objects.get().payload, {'data': {}})

    def test_property_id_mas_largo_que_external_id_devuelve_400(self, _delay):
        self.assertEqual(self._post_webhook(_checkout('largo', property_id='x' * 101)).status_code, 400)
        self.assertEqual(WebhookEvent.objects.count(), 0)
        # El tope se mira tras quitar los espacios
        self.assertEqual(self._post_webhook(_checkout('justo', property_id=f" {'x' * 100} ")).status_code, 202)

    def test_property_id_con_caracter_nulo_devuelve_400(self, _delay):
        # PostgreSQL no admite el carácter nulo en JSONB: sería un 500
        self.assertEqual(self._post_webhook(_checkout(property_id='A\x00B')).status_code, 400)
        self.assertEqual(WebhookEvent.objects.count(), 0)


class PurgeOldEventsTest(BaseIntegracionTest):
    def _event(self, event_id, estado, days):
        evento = WebhookEvent.objects.create(
            owner=self.admin, event_id=event_id, tipo='reservation.checkout', estado=estado,
            payload={'data': {'property_id': 'LISTING-42'}},
        )
        WebhookEvent.objects.filter(pk=evento.pk).update(recibido=timezone.now() - timedelta(days=days))
        return evento

    def _ids(self):
        return set(WebhookEvent.objects.values_list('event_id', flat=True))

    def test_borra_solo_error_e_ignorado_antiguos(self):
        for estado in Estado.values:
            self._event(f'{estado}-viejo', estado, 91)
            self._event(f'{estado}-reciente', estado, 89)
        self.assertEqual(tasks.purge_pms_events(), 2)
        self.assertEqual(self._ids(), {
            'RECIBIDO-viejo', 'RECIBIDO-reciente', 'PROCESADO-viejo', 'PROCESADO-reciente',
            'IGNORADO-reciente', 'ERROR-reciente',
        })

    def test_un_error_antiguo_que_vuelve_a_fallar_no_se_borra_enseguida(self):
        evento = self._event('reprocesado', Estado.ERROR, 100)
        WebhookEvent.objects.filter(pk=evento.pk).update(procesado=timezone.now() - timedelta(days=1))
        self.assertEqual(services.purge_old_events(), 0)
        WebhookEvent.objects.filter(pk=evento.pk).update(procesado=timezone.now() - timedelta(days=91))
        self.assertEqual(services.purge_old_events(), 1)

    def test_purga_por_lotes(self):
        for n in range(5):
            self._event(f'e{n}', Estado.IGNORADO, 100)
        self.assertEqual(services.purge_old_events(batch=2), 5)
        self.assertEqual(self._ids(), set())

    @patch('integraciones.tasks.procesar_evento_pms.apply_async', side_effect=Exception('Redis caído'))
    def test_reenvio_de_un_procesado_antiguo_no_duplica_la_inspeccion(self, _delay):
        self._post_webhook(_checkout())
        WebhookEvent.objects.update(recibido=timezone.now() - timedelta(days=400))
        tasks.purge_pms_events()
        self.assertEqual(self._post_webhook(_checkout()).status_code, 200)
        self.assertEqual(Inspeccion.objects.count(), 1)

    def test_un_evento_reabierto_durante_la_purga_no_se_borra(self):
        evento = self._event('reabierto', Estado.ERROR, 100)
        original = QuerySet.delete

        def reopen_then_delete(queryset):
            WebhookEvent.objects.filter(pk=evento.pk).update(estado=Estado.RECIBIDO)
            return original(queryset)

        with patch.object(QuerySet, 'delete', reopen_then_delete):
            services.purge_old_events()
        self.assertEqual(self._ids(), {'reabierto'})

    def test_las_purgas_estan_programadas_cada_hora(self):
        # Con 24 h no llegarían a correr si se despliega a diario: el beat cuenta de cero
        schedule = {e['task']: e['schedule'] for e in settings.CELERY_BEAT_SCHEDULE.values()}
        for task in (tasks.purge_pms_events, tasks.purgar_entregas_webhook):
            self.assertEqual(schedule[task.name], 3600.0)


@patch('integraciones.tasks.procesar_evento_pms.apply_async')
class PurgeDuringReopenTest(BaseIntegracionTest):
    """La purga borra un evento en ERROR justo cuando se iba a reabrir."""

    def _post(self):
        return self._post_webhook(_checkout('evt-purga'))

    def _old_error(self):
        self._post()
        WebhookEvent.objects.update(estado=Estado.ERROR, recibido=timezone.now() - timedelta(days=100))
        return WebhookEvent.objects.get()

    def _purge_before_reopening(self):
        def purge_then_reopen(evento):
            services.purge_old_events()
            return services.reabrir_para_reproceso(evento)

        return patch('integraciones.views.reabrir_para_reproceso', side_effect=purge_then_reopen)

    def test_el_reenvio_se_registra_como_nuevo(self, delay):
        old = self._old_error()
        delay.reset_mock()
        with self._purge_before_reopening():
            response = self._post()
        self.assertEqual(response.status_code, 202)
        evento = WebhookEvent.objects.get()
        self.assertNotEqual(evento.pk, old.pk)
        self.assertEqual((response.data['id'], response.data['duplicado']), (evento.pk, False))
        self.assertEqual((evento.owner, evento.estado), (self.admin, Estado.RECIBIDO))
        self.assertEqual(evento.payload, {'data': {'property_id': 'LISTING-42'}})
        delay.assert_called_once_with(args=[evento.pk], retry=False)

    def test_si_otro_reenvio_ya_lo_registro_no_se_duplica(self, _delay):
        self._old_error()
        calls = []

        def purge_and_resend(evento):
            if not calls:
                calls.append(evento.pk)
                services.purge_old_events()
                self.assertEqual(self._post().status_code, 202)
            return services.reabrir_para_reproceso(evento)

        with patch('integraciones.views.reabrir_para_reproceso', side_effect=purge_and_resend):
            response = self._post()
        self.assertEqual((response.status_code, response.data['duplicado']), (202, True))
        self.assertEqual(response.data['id'], WebhookEvent.objects.get().pk)

    def test_reprocesar_desde_el_panel_responde_404(self, delay):
        old = self._old_error()
        delay.reset_mock()
        self.client.force_authenticate(self.admin)
        with self._purge_before_reopening(), self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(f'/api/v1/integraciones/eventos/{old.pk}/reprocesar/')
        self.assertEqual(response.status_code, 404)
        delay.assert_not_called()


class TrimStoredEventsMigrationTest(BaseIntegracionTest):
    def _run(self):
        import_module('integraciones.migrations.0007_trim_pms_event_data').trim_event_data(apps, None)

    def test_recorta_lo_ya_guardado(self):
        cases = [
            ('reservation.checkout', {'data': {'property_id': 'L', **GUEST_DATA}}, {'data': {'property_id': 'L'}}),
            ('reservation.checkout', {'data': {'property_id': 'L'}}, {'data': {'property_id': 'L'}}),
            ('reservation.checkout', {'data': GUEST_DATA}, {'data': {}}),
            ('reservation.created', {'data': {'property_id': 'L', **GUEST_DATA}}, {'data': {}}),
            ('reservation.created', {'otro': 'x'}, {'data': {}}),
            ('reservation.checkout', ['x'], {'data': {}}),
            ('reservation.checkout', {'data': None}, {'data': {}}),
        ]
        events = [
            WebhookEvent.objects.create(owner=self.admin, event_id=str(n), tipo=tipo, payload=payload)
            for n, (tipo, payload, _) in enumerate(cases)
        ]
        self._run()
        self._run()  # repetirla no cambia nada
        for evento, (tipo, before, expected) in zip(events, cases):
            with self.subTest(tipo=tipo, before=before):
                evento.refresh_from_db()
                self.assertEqual(evento.payload, expected)
