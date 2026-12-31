"""Cambios de destinos de webhooks, y su máximo de activos, con peticiones simultáneas de verdad: hilos con su propia
conexión a PostgreSQL. SQLite no tiene bloqueos de fila; corren en el job «PostgreSQL 18» del CI."""
import threading
from unittest import skipUnless
from unittest.mock import patch

from django.db import connection
from django.test import TestCase, TransactionTestCase
from rest_framework.test import APIClient

from users.models import User

from . import views
from .models import WebhookDestino
from .serializers import WebhookDestinoSerializer

URL = '/api/v1/integraciones/destinos/'


@skipUnless(connection.vendor == 'postgresql', 'Necesita bloqueos de fila reales')
class DestinationLimitRaceTest(TransactionTestCase):
    def setUp(self):
        self.admin = User.objects.create_user('admin_limit', password='x', role=User.Role.ADMIN)
        self.other = User.objects.create_user('admin_other', password='x', role=User.Role.ADMIN)

    def _together(self, *requests, wait=1):
        """Lanza a la vez cada (usuario, método, url, datos). Todas esperan juntas tras contar
        los destinos: sin bloqueo cuentan lo mismo; con él, solo llega una y la espera caduca."""
        barrier = threading.Barrier(len(requests))
        count = views._limite_destinos_superado
        results, met = [None] * len(requests), []

        def count_and_wait(*args, **kwargs):
            exceeded = count(*args, **kwargs)
            try:
                barrier.wait(wait)
                met.append(True)
            except threading.BrokenBarrierError:
                pass
            return exceeded

        def run(i, user, method, url, data):
            try:
                client = APIClient()
                client.force_authenticate(user=user)
                results[i] = getattr(client, method)(url, data, format='json').status_code
            except BaseException as exc:
                results[i] = exc
            finally:
                connection.close()

        with patch('integraciones.views.MAX_DESTINOS', 1), \
                patch('integraciones.views._limite_destinos_superado', side_effect=count_and_wait):
            threads = [threading.Thread(target=run, args=(i, *r), daemon=True) for i, r in enumerate(requests)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(15)
        self.met = bool(met)
        return sorted(results, key=str)

    def _active(self, user):
        return WebhookDestino.objects.filter(owner=user, activo=True).count()

    def test_two_creations_do_not_exceed_the_limit(self):
        results = self._together(*(
            (self.admin, 'post', URL, {'url': f'https://p{i}.example.com'}) for i in range(2)))
        self.assertEqual(results, [201, 400])
        self.assertEqual(self._active(self.admin), 1)

    def test_neither_do_a_creation_and_a_reactivation(self):
        paused = WebhookDestino.objects.create(owner=self.admin, url='https://a.example.com', activo=False)
        results = self._together(
            (self.admin, 'patch', f'{URL}{paused.pk}/', {'activo': True}),
            (self.admin, 'post', URL, {'url': 'https://b.example.com'}),
        )
        self.assertIn(results, ([200, 400], [201, 400]))
        self.assertEqual(self._active(self.admin), 1)

    def test_one_client_does_not_wait_for_another(self):
        results = self._together(*(
            (user, 'post', URL, {'url': 'https://p.example.com'}) for user in (self.admin, self.other)), wait=10)
        self.assertEqual(results, [201, 201])
        self.assertTrue(self.met)

    def _during_patch(self, method, suffix=''):
        """Edita el nombre y, justo antes de guardarlo, lanza otra petición sobre el mismo destino.
        Con el destino bloqueado, la otra no acaba hasta que se guarda la edición."""
        destination = WebhookDestino.objects.create(owner=self.admin, url='https://a.example.com')
        url = f'{URL}{destination.pk}/'
        other, save = {}, WebhookDestinoSerializer.save

        def client():
            client = APIClient()
            client.force_authenticate(user=self.admin)
            return client

        def run():
            try:
                other['response'] = getattr(client(), method)(url + suffix)
            finally:
                connection.close()

        thread = threading.Thread(target=run, daemon=True)

        def save_during(serializer, **kwargs):
            thread.start()
            thread.join(1)
            return save(serializer, **kwargs)

        with patch.object(WebhookDestinoSerializer, 'save', save_during):
            patched = client().patch(url, {'nombre': 'nuevo'}, format='json')
        thread.join(15)
        self.assertEqual(patched.status_code, 200)
        return destination, other['response']

    def test_editing_does_not_bring_back_a_rotated_secret(self):
        destination, rotated = self._during_patch('post', 'rotar-secreto/')
        self.assertEqual(rotated.status_code, 200)
        destination.refresh_from_db()
        self.assertEqual(destination.secreto, rotated.data['secreto'])
        self.assertEqual(destination.nombre, 'nuevo')

    def test_deleting_while_editing_does_not_fail(self):
        destination, deleted = self._during_patch('delete')
        self.assertEqual(deleted.status_code, 204)
        self.assertFalse(WebhookDestino.objects.filter(pk=destination.pk).exists())


class ChangedWhileWaitingTest(TestCase):
    """Lo que otra petición cambia mientras esta espera el bloqueo. Sirve también en SQLite."""

    def setUp(self):
        self.admin = User.objects.create_user('admin_wait', password='x', role=User.Role.ADMIN)
        self.destination = WebhookDestino.objects.create(owner=self.admin, url='https://a.example.com')
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def _patch(self, meanwhile, data):
        with patch('integraciones.views._lock_owner', side_effect=lambda user: meanwhile()), \
                patch('integraciones.views.MAX_DESTINOS', 1):
            return self.client.patch(f'{URL}{self.destination.pk}/', data, format='json')

    def test_one_paused_meanwhile_counts_as_a_reactivation(self):
        def meanwhile():
            WebhookDestino.objects.filter(pk=self.destination.pk).update(activo=False)
            WebhookDestino.objects.create(owner=self.admin, url='https://b.example.com')

        self.assertEqual(self._patch(meanwhile, {'activo': True}).status_code, 400)
        self.assertEqual(WebhookDestino.objects.filter(activo=True).count(), 1)

    def test_one_deleted_meanwhile_is_a_404(self):
        # Sin releerlo, el guardado fallaría con un 500
        response = self._patch(WebhookDestino.objects.all().delete, {'nombre': 'x'})
        self.assertEqual(response.status_code, 404)
