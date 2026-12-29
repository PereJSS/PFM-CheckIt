"""Repetir la creación de una inspección con la misma Idempotency-Key no crea otra: si se pierde la
respuesta, el panel la vuelve a pedir."""
import threading
import time
from unittest import skipUnless
from unittest.mock import patch

from django.db import connection
from django.test import TransactionTestCase
from rest_framework.test import APIClient

from . import views
from .models import Inspeccion
from .tests_check_in_out import _Api, _TwoClients

URL = '/api/v1/inspecciones/'
WAIT = 15  # segundos; solo se agota si algo va mal


class IdempotentCreateTest(_Api):
    def _create(self, key='k-1', **data):
        body = {'propiedad': self.flat.pk, 'operario': self.operario.pk, **data}
        extra = {} if key is None else {'HTTP_IDEMPOTENCY_KEY': key}
        return self.client.post(URL, body, format='json', **extra)

    def test_the_same_request_returns_the_first_inspection(self):
        first, second = self._create(), self._create()
        self.assertEqual((first.status_code, second.status_code), (201, 200))
        self.assertEqual(first.data['id'], second.data['id'])
        self.assertEqual(Inspeccion.objects.count(), 1)

    def test_the_repeat_shows_the_inspection_as_it_is_now(self):
        first = self._create()
        # Lo que ha cambiado entretanto no convierte la repetición en un error
        self.operario.is_active = False
        self.operario.save()
        Inspeccion.objects.update(estado=Inspeccion.Estado.EN_PROGRESO)
        second = self._create()
        self.assertEqual((second.status_code, second.data['id']), (200, first.data['id']))
        self.assertEqual(second.data['estado'], Inspeccion.Estado.EN_PROGRESO)

    def test_the_same_key_with_other_data_is_a_conflict(self):
        self._create()
        r = self._create(propiedad=self.flat2.pk)
        self.assertEqual(r.status_code, 409)
        self.assertIn('error', r.data)
        self.assertEqual(Inspeccion.objects.count(), 1)

    def test_without_key_or_with_another_one_each_request_creates(self):
        for key in (None, None, 'a', 'b'):
            self.assertEqual(self._create(key).status_code, 201)
        self.assertEqual(Inspeccion.objects.count(), 4)

    def test_a_rejected_request_does_not_use_up_the_key(self):
        self.assertEqual(self._create(operario=None).status_code, 400)
        self.assertEqual(self._create().status_code, 201)

    def test_each_client_has_its_own_keys(self):
        mine = self._create()
        self.client.force_authenticate(self.other)
        self.operario.administrador = self.other
        self.operario.save()
        theirs = self._create(propiedad=self.foreign_flat.pk)
        self.assertEqual(theirs.status_code, 201)
        self.assertNotEqual(theirs.data['id'], mine.data['id'])
        # Ni con los mismos datos se llega a la del otro cliente
        self.assertEqual(self._create(key='k-2', propiedad=self.flat.pk).status_code, 403)

    def test_a_property_that_changed_hands_is_no_longer_shown(self):
        self._create()
        self.flat.owner = self.other
        self.flat.save()
        r = self._create()
        self.assertEqual(r.status_code, 409)
        self.assertNotIn('id', r.data)

    def test_an_operario_cannot_use_it_to_read(self):
        self._create()
        self.client.force_authenticate(self.operario)
        self.assertEqual(self._create().status_code, 403)

    def test_an_invalid_key_is_rejected(self):
        for key in ('', 'x' * 65, 'con espacio', 'ñ'.encode('latin-1').decode('latin-1')):
            with self.subTest(key=key):
                self.assertEqual(self._create(key).status_code, 400)
        self.assertEqual(self._create('x' * 64).status_code, 201)

    def test_after_deleting_the_inspection_the_key_is_free(self):
        first = self._create()
        self.assertEqual(self.client.delete(f"{URL}{first.data['id']}/").status_code, 204)
        self.assertEqual(self._create().status_code, 201)

    def test_the_first_request_ends_between_the_check_and_the_insert(self):
        # Lo que ve la segunda de dos peticiones simultáneas: al mirar aún no estaba, al guardar sí
        first = self._create()
        real, calls = views.InspeccionViewSet._created_with, []

        def late(view, *args):
            calls.append(1)
            return None if len(calls) == 1 else real(view, *args)

        with patch.object(views.InspeccionViewSet, '_created_with', late):
            second = self._create()
        self.assertEqual((second.status_code, second.data['id']), (200, first.data['id']))
        self.assertEqual(Inspeccion.objects.count(), 1)

    def test_the_browser_may_send_the_header(self):
        r = self.client.options(
            URL, HTTP_ORIGIN='https://pfm-check-it.vercel.app', HTTP_ACCESS_CONTROL_REQUEST_METHOD='POST',
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS='authorization,content-type,idempotency-key',
        )
        allowed = r.headers['Access-Control-Allow-Headers']
        for header in ('authorization', 'content-type', 'x-csrftoken', 'idempotency-key'):
            self.assertIn(header, allowed)


@skipUnless(connection.vendor == 'postgresql', 'Necesita bloqueos de fila reales (PostgreSQL)')
class ConcurrentCreateTest(_TwoClients, TransactionTestCase):
    def test_two_at_once_create_only_one(self):
        reached, go_on, results, pids = threading.Event(), threading.Event(), {}, {}
        real = views.instanciar_checklist

        def create(name):
            try:
                with connection.cursor() as cursor:
                    cursor.execute(f"SET lock_timeout = '{WAIT}s'")
                    cursor.execute('SELECT pg_backend_pid()')
                    pids[name] = cursor.fetchone()[0]
                client = APIClient()
                client.force_authenticate(self.admin)
                r = client.post(
                    URL, {'propiedad': self.flat.pk, 'operario': self.operario.pk}, format='json',
                    HTTP_IDEMPOTENCY_KEY='k-1',
                )
                results[name] = (r.status_code, r.data.get('id'))
            finally:
                connection.close()

        def pause_first(*args, **kwargs):
            # Con la clave ya guardada y la transacción abierta
            if threading.current_thread().name == 'first':
                reached.set()
                go_on.wait(WAIT)
            return real(*args, **kwargs)

        with patch('inspecciones.views.instanciar_checklist', pause_first):
            first = threading.Thread(target=create, args=('first',), name='first', daemon=True)
            second = threading.Thread(target=create, args=('second',), name='second', daemon=True)
            first.start()
            self.assertTrue(reached.wait(WAIT))
            second.start()
            waiting, limit = False, time.monotonic() + WAIT
            while not waiting and time.monotonic() < limit:
                if 'second' in pids:
                    with connection.cursor() as cursor:
                        cursor.execute('SELECT cardinality(pg_blocking_pids(%s))', [pids['second']])
                        waiting = cursor.fetchone()[0] > 0
                time.sleep(0.05)
            go_on.set()
            first.join(WAIT)
            second.join(WAIT)
        self.assertTrue(waiting, 'La segunda no esperó a la primera')
        self.assertEqual(results['first'][0], 201)
        self.assertEqual(results['second'], (200, results['first'][1]))
        self.assertEqual(Inspeccion.objects.count(), 1)
