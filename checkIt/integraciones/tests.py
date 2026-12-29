from unittest.mock import patch

from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APITestCase, APITransactionTestCase

from inspecciones.models import Inspeccion
from propiedades.models import Propiedad
from users.models import User

from .models import ApiKey, WebhookEvent, hash_api_key
from .services import procesar_evento

WEBHOOK_URL = '/api/v1/webhooks/pms/'
API_KEYS_URL = '/api/v1/integraciones/api-keys/'
EVENTOS_URL = '/api/v1/integraciones/eventos/'


def _checkout(event_id='evt_1', property_id='LISTING-42', **extra):
    return {
        'event_id': event_id,
        'event_type': 'reservation.checkout',
        'data': {'property_id': property_id, 'reservation_id': 'R-1'},
        **extra,
    }


class BaseIntegracionTest(APITestCase):
    def setUp(self):
        cache.clear()  # el throttle guarda contadores en caché
        self.admin = User.objects.create_user(username='admin1', password='Pass1234!', role=User.Role.ADMIN)
        self.admin2 = User.objects.create_user(username='admin2', password='Pass1234!', role=User.Role.ADMIN)
        self.operario = User.objects.create_user(username='op', password='Pass1234!', role=User.Role.OPERARIO)
        self.prop = Propiedad.objects.create(
            owner=self.admin, nombre='Piso Centro', direccion='Calle 1', external_id='LISTING-42'
        )
        self.api_key, self.clave = ApiKey.generar(self.admin, 'Guesty')

    def _post_webhook(self, payload, clave=None):
        clave = self.clave if clave is None else clave
        return self.client.post(
            WEBHOOK_URL, payload, format='json', HTTP_AUTHORIZATION=f'Api-Key {clave}'
        )


class ApiKeyModelTest(TestCase):
    def test_generar_guarda_solo_hash(self):
        admin = User.objects.create_user(username='a', password='x', role=User.Role.ADMIN)
        api_key, clave = ApiKey.generar(admin, 'PMS')
        self.assertTrue(clave.startswith(f'ck_{api_key.prefijo}_'))
        self.assertEqual(api_key.hash_sha256, hash_api_key(clave))
        self.assertNotIn(clave, api_key.hash_sha256)
        self.assertNotIn(clave.split('_', 2)[2], str(api_key))


@patch('integraciones.tasks.procesar_evento_pms.apply_async')
class PmsWebhookAuthTest(BaseIntegracionTest):
    def test_sin_cabecera_devuelve_401(self, _delay):
        resp = self.client.post(WEBHOOK_URL, _checkout(), format='json')
        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_clave_incorrecta_devuelve_401(self, _delay):
        falsa = f'ck_{self.api_key.prefijo}_otrosecreto'
        self.assertEqual(self._post_webhook(_checkout(), clave=falsa).status_code, 401)

    def test_clave_mal_formada_devuelve_401(self, _delay):
        self.assertEqual(self._post_webhook(_checkout(), clave='basura').status_code, 401)

    def test_clave_revocada_devuelve_401(self, _delay):
        self.api_key.revocada = True
        self.api_key.save()
        self.assertEqual(self._post_webhook(_checkout()).status_code, 401)

    def test_owner_inactivo_devuelve_401(self, _delay):
        self.admin.is_active = False
        self.admin.save()
        self.assertEqual(self._post_webhook(_checkout()).status_code, 401)

    def test_jwt_no_sirve_en_webhook(self, _delay):
        self.client.force_authenticate(user=None)
        from rest_framework_simplejwt.tokens import AccessToken
        token = AccessToken.for_user(self.admin)
        resp = self.client.post(WEBHOOK_URL, _checkout(), format='json', HTTP_AUTHORIZATION=f'Bearer {token}')
        self.assertEqual(resp.status_code, 401)

    def test_api_key_no_sirve_en_resto_de_api(self, _delay):
        resp = self.client.get('/api/v1/propiedades/', HTTP_AUTHORIZATION=f'Api-Key {self.clave}')
        self.assertEqual(resp.status_code, 401)

    def test_actualiza_ultimo_uso(self, _delay):
        self._post_webhook(_checkout())
        self.api_key.refresh_from_db()
        self.assertIsNotNone(self.api_key.ultimo_uso)

    def test_ultimo_uso_no_se_reescribe_en_cada_peticion(self, _delay):
        self._post_webhook(_checkout('a'))
        self.api_key.refresh_from_db()
        primero = self.api_key.ultimo_uso
        self._post_webhook(_checkout('b'))
        self.api_key.refresh_from_db()
        self.assertEqual(self.api_key.ultimo_uso, primero)


class PmsWebhookFlujoTest(BaseIntegracionTest):
    @patch('integraciones.tasks.procesar_evento_pms.apply_async')
    def test_evento_valido_se_guarda_y_encola(self, mock_delay):
        resp = self._post_webhook(_checkout())
        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED)
        evento = WebhookEvent.objects.get()
        self.assertEqual(evento.owner, self.admin)
        self.assertEqual(evento.api_key, self.api_key)
        self.assertEqual(evento.estado, WebhookEvent.Estado.RECIBIDO)
        mock_delay.assert_called_once_with(args=[evento.pk], retry=False)
        self.assertFalse(resp.data['duplicado'])

    @patch('integraciones.tasks.procesar_evento_pms.apply_async')
    def test_evento_duplicado_ya_procesado_no_se_repite(self, mock_delay):
        self._post_webhook(_checkout())
        WebhookEvent.objects.update(estado=WebhookEvent.Estado.PROCESADO)
        resp = self._post_webhook(_checkout())
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertTrue(resp.data['duplicado'])
        self.assertEqual(WebhookEvent.objects.count(), 1)
        mock_delay.assert_called_once()

    @patch('integraciones.tasks.procesar_evento_pms.apply_async')
    def test_reenvio_de_evento_atascado_en_recibido_se_reencola(self, mock_delay):
        self._post_webhook(_checkout())
        resp = self._post_webhook(_checkout())
        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED)
        self.assertTrue(resp.data['duplicado'])
        self.assertEqual(mock_delay.call_count, 2)
        self.assertEqual(WebhookEvent.objects.count(), 1)

    @patch('integraciones.tasks.procesar_evento_pms.apply_async')
    def test_reenvio_de_evento_en_error_se_reprocesa(self, mock_delay):
        mock_delay.side_effect = Exception('Redis caído')  # fuerza procesamiento en línea
        resp = self._post_webhook(_checkout(property_id='SIN-ENLAZAR'))
        self.assertEqual(resp.data['estado'], WebhookEvent.Estado.ERROR)
        # El admin enlaza la propiedad y el PMS reenvía el mismo evento
        self.prop.external_id = 'SIN-ENLAZAR'
        self.prop.save()
        resp = self._post_webhook(_checkout(property_id='SIN-ENLAZAR'))
        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED)
        self.assertEqual(resp.data['estado'], WebhookEvent.Estado.PROCESADO)
        self.assertEqual(Inspeccion.objects.filter(propiedad=self.prop).count(), 1)

    @patch('integraciones.tasks.procesar_evento_pms.apply_async')
    def test_mismo_event_id_en_otro_tenant_no_colisiona(self, _delay):
        Propiedad.objects.create(owner=self.admin2, nombre='Otra', direccion='C2', external_id='LISTING-42')
        _, clave2 = ApiKey.generar(self.admin2, 'PMS2')
        self._post_webhook(_checkout())
        resp = self._post_webhook(_checkout(), clave=clave2)
        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED)
        self.assertEqual(WebhookEvent.objects.count(), 2)

    @patch('integraciones.tasks.procesar_evento_pms.apply_async')
    def test_checkout_sin_property_id_devuelve_400(self, mock_delay):
        payload = {'event_id': 'e', 'event_type': 'reservation.checkout', 'data': {}}
        resp = self._post_webhook(payload)
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(WebhookEvent.objects.count(), 0)
        mock_delay.assert_not_called()

    @patch('integraciones.tasks.procesar_evento_pms.apply_async')
    def test_sin_event_id_devuelve_400(self, _delay):
        resp = self._post_webhook({'event_type': 'reservation.checkout', 'data': {'property_id': 'x'}})
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    @patch('integraciones.tasks.procesar_evento_pms.apply_async', side_effect=Exception('Redis caído'))
    def test_sin_broker_procesa_en_linea(self, _delay):
        resp = self._post_webhook(_checkout())
        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED)
        self.assertEqual(resp.data['estado'], WebhookEvent.Estado.PROCESADO)
        self.assertEqual(Inspeccion.objects.filter(propiedad=self.prop).count(), 1)

    @patch('integraciones.views.procesar_evento', side_effect=Exception('BD bloqueada'))
    @patch('integraciones.tasks.procesar_evento_pms.apply_async', side_effect=Exception('Redis caído'))
    def test_fallo_en_linea_marca_error_y_responde_202(self, _delay, _procesar):
        resp = self._post_webhook(_checkout())
        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED)
        evento = WebhookEvent.objects.get()
        self.assertEqual(evento.estado, WebhookEvent.Estado.ERROR)
        self.assertIn('BD bloqueada', evento.error)

    @patch('integraciones.tasks.procesar_evento_pms.apply_async')
    def test_property_id_con_espacios_se_normaliza(self, _delay):
        self._post_webhook(_checkout(property_id='  LISTING-42 \n'))
        evento = WebhookEvent.objects.get()
        self.assertEqual(evento.payload['data']['property_id'], 'LISTING-42')
        self.assertEqual(procesar_evento(evento.pk).estado, WebhookEvent.Estado.PROCESADO)

    @patch('integraciones.tasks.procesar_evento_pms.apply_async')
    def test_property_id_numerico_se_acepta(self, _delay):
        self.assertEqual(self._post_webhook(_checkout(property_id=42)).status_code, 202)
        self.assertEqual(WebhookEvent.objects.get().payload['data']['property_id'], '42')

    @patch('integraciones.tasks.procesar_evento_pms.apply_async')
    def test_property_id_de_tipo_invalido_devuelve_400(self, _delay):
        for valor in ({'id': 42}, [1], True, '   '):
            with self.subTest(valor=valor):
                resp = self._post_webhook(_checkout(event_id=f'evt-{valor!r}', property_id=valor))
                self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(WebhookEvent.objects.count(), 0)

    @patch('integraciones.tasks.procesar_evento_pms.apply_async')
    def test_throttle_limita_peticiones(self, _delay):
        from rest_framework.settings import api_settings
        from rest_framework.throttling import ScopedRateThrottle
        rates = {**api_settings.DEFAULT_THROTTLE_RATES, 'webhooks': '2/min'}
        with patch.object(ScopedRateThrottle, 'THROTTLE_RATES', rates):
            self._post_webhook(_checkout('a'))
            self._post_webhook(_checkout('b'))
            resp = self._post_webhook(_checkout('c'))
        self.assertEqual(resp.status_code, status.HTTP_429_TOO_MANY_REQUESTS)


class ProcesarEventoTest(BaseIntegracionTest):
    def _evento(self, tipo='reservation.checkout', property_id='LISTING-42', owner=None):
        return WebhookEvent.objects.create(
            owner=owner or self.admin,
            event_id=f'evt-{WebhookEvent.objects.count()}',
            tipo=tipo,
            payload={'data': {'property_id': property_id}},
        )

    def test_checkout_crea_inspeccion_pendiente_sin_operario(self):
        evento = procesar_evento(self._evento().pk)
        self.assertEqual(evento.estado, WebhookEvent.Estado.PROCESADO)
        self.assertIsNotNone(evento.procesado)
        self.assertEqual(evento.inspeccion.propiedad, self.prop)
        self.assertIsNone(evento.inspeccion.operario)
        self.assertEqual(evento.inspeccion.estado, Inspeccion.Estado.PENDIENTE)

    def test_propiedad_desconocida_marca_error(self):
        evento = procesar_evento(self._evento(property_id='NO-EXISTE').pk)
        self.assertEqual(evento.estado, WebhookEvent.Estado.ERROR)
        self.assertIn('NO-EXISTE', evento.error)
        self.assertEqual(Inspeccion.objects.count(), 0)

    def test_external_id_no_distingue_mayusculas(self):
        # La propiedad se guardó como 'LISTING-42'; el PMS la envía en minúsculas
        evento = procesar_evento(self._evento(property_id='listing-42').pk)
        self.assertEqual(evento.estado, WebhookEvent.Estado.PROCESADO)
        self.assertEqual(evento.inspeccion.propiedad, self.prop)

    def test_no_usa_propiedad_de_otro_tenant(self):
        # admin2 envía el external_id de una propiedad de admin1: no debe tocarla
        evento = procesar_evento(self._evento(owner=self.admin2).pk)
        self.assertEqual(evento.estado, WebhookEvent.Estado.ERROR)
        self.assertEqual(Inspeccion.objects.count(), 0)

    def test_tipo_no_soportado_se_ignora(self):
        evento = procesar_evento(self._evento(tipo='reservation.created').pk)
        self.assertEqual(evento.estado, WebhookEvent.Estado.IGNORADO)
        self.assertEqual(Inspeccion.objects.count(), 0)

    def test_reprocesar_no_duplica_inspeccion(self):
        evento = self._evento()
        procesar_evento(evento.pk)
        procesar_evento(evento.pk)
        self.assertEqual(Inspeccion.objects.count(), 1)

    @patch('integraciones.services.procesar_evento', side_effect=Exception('BD caída'))
    def test_tarea_sin_reintentos_restantes_marca_error(self, _procesar):
        from .tasks import procesar_evento_pms
        evento = self._evento()
        procesar_evento_pms.apply(args=[evento.pk], retries=procesar_evento_pms.max_retries)
        evento.refresh_from_db()
        self.assertEqual(evento.estado, WebhookEvent.Estado.ERROR)
        self.assertIn('BD caída', evento.error)

    def test_tarea_celery_procesa_evento(self):
        from .tasks import procesar_evento_pms
        evento = self._evento()
        procesar_evento_pms.apply(args=[evento.pk])
        evento.refresh_from_db()
        self.assertEqual(evento.estado, WebhookEvent.Estado.PROCESADO)


class ApiKeyGestionTest(BaseIntegracionTest):
    def test_admin_crea_clave_y_la_ve_una_sola_vez(self):
        self.client.force_authenticate(user=self.admin)
        resp = self.client.post(API_KEYS_URL, {'nombre': 'Hostaway'}, format='json')
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertTrue(resp.data['clave'].startswith('ck_'))
        listado = self.client.get(API_KEYS_URL)
        self.assertEqual(len(listado.data), 2)
        for item in listado.data:
            self.assertNotIn('clave', item)
            self.assertNotIn('hash_sha256', item)

    def test_clave_creada_por_api_funciona_en_webhook(self):
        self.client.force_authenticate(user=self.admin)
        clave = self.client.post(API_KEYS_URL, {'nombre': 'X'}, format='json').data['clave']
        self.client.force_authenticate(user=None)
        with patch('integraciones.tasks.procesar_evento_pms.apply_async'):
            self.assertEqual(self._post_webhook(_checkout(), clave=clave).status_code, 202)

    def test_listado_solo_muestra_claves_propias(self):
        ApiKey.generar(self.admin2, 'Ajena')
        self.client.force_authenticate(user=self.admin)
        nombres = [k['nombre'] for k in self.client.get(API_KEYS_URL).data]
        self.assertEqual(nombres, ['Guesty'])

    def test_operario_no_gestiona_claves(self):
        self.client.force_authenticate(user=self.operario)
        self.assertEqual(self.client.get(API_KEYS_URL).status_code, 403)
        self.assertEqual(self.client.post(API_KEYS_URL, {'nombre': 'x'}, format='json').status_code, 403)

    def test_sin_nombre_devuelve_400(self):
        self.client.force_authenticate(user=self.admin)
        self.assertEqual(self.client.post(API_KEYS_URL, {}, format='json').status_code, 400)

    def test_revocar_clave_propia(self):
        self.client.force_authenticate(user=self.admin)
        resp = self.client.delete(f'{API_KEYS_URL}{self.api_key.pk}/')
        self.assertEqual(resp.status_code, status.HTTP_204_NO_CONTENT)
        self.api_key.refresh_from_db()
        self.assertTrue(self.api_key.revocada)

    def test_revocar_clave_ajena_devuelve_404(self):
        self.client.force_authenticate(user=self.admin2)
        resp = self.client.delete(f'{API_KEYS_URL}{self.api_key.pk}/')
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)
        self.api_key.refresh_from_db()
        self.assertFalse(self.api_key.revocada)

    def test_filtrar_claves_revocadas(self):
        revocada, _ = ApiKey.generar(self.admin, 'Vieja')
        ApiKey.objects.filter(pk=revocada.pk).update(revocada=True)
        self.client.force_authenticate(user=self.admin)
        self.assertEqual([k['nombre'] for k in self.client.get(API_KEYS_URL, {'revocadas': '0'}).data], ['Guesty'])
        self.assertEqual([k['nombre'] for k in self.client.get(API_KEYS_URL, {'revocadas': '1'}).data], ['Vieja'])
        self.assertEqual(len(self.client.get(API_KEYS_URL).data), 2)
        self.assertEqual(self.client.get(API_KEYS_URL, {'revocadas': 'x'}).status_code, 400)

    def test_eliminar_clave_revocada_conserva_sus_eventos(self):
        evento = WebhookEvent.objects.create(owner=self.admin, api_key=self.api_key, event_id='e', tipo='t')
        self.client.force_authenticate(user=self.admin)
        url = f'{API_KEYS_URL}{self.api_key.pk}/eliminar/'
        # Una clave activa no se borra: primero hay que revocarla
        self.assertEqual(self.client.delete(url).status_code, status.HTTP_409_CONFLICT)
        self.client.delete(f'{API_KEYS_URL}{self.api_key.pk}/')
        self.assertEqual(self.client.delete(url).status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(ApiKey.objects.filter(pk=self.api_key.pk).exists())
        evento.refresh_from_db()
        self.assertIsNone(evento.api_key)

    def test_eliminar_clave_ajena_devuelve_404(self):
        ApiKey.objects.filter(pk=self.api_key.pk).update(revocada=True)
        self.client.force_authenticate(user=self.admin2)
        self.assertEqual(self.client.delete(f'{API_KEYS_URL}{self.api_key.pk}/eliminar/').status_code, 404)
        self.assertTrue(ApiKey.objects.filter(pk=self.api_key.pk).exists())

    def test_eventos_solo_del_tenant(self):
        WebhookEvent.objects.create(owner=self.admin, event_id='mio', tipo='t')
        WebhookEvent.objects.create(owner=self.admin2, event_id='ajeno', tipo='t')
        self.client.force_authenticate(user=self.admin)
        resp = self.client.get(EVENTOS_URL)
        self.assertEqual([e['event_id'] for e in resp.data], ['mio'])

    def test_operario_no_ve_eventos(self):
        self.client.force_authenticate(user=self.operario)
        self.assertEqual(self.client.get(EVENTOS_URL).status_code, 403)


class EventosApiTest(BaseIntegracionTest):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(user=self.admin)

    def _evento(self, event_id, **campos):
        campos.setdefault('tipo', 'reservation.checkout')
        return WebhookEvent.objects.create(owner=self.admin, event_id=event_id, **campos)

    def test_filtros_en_servidor(self):
        self._evento('a', estado=WebhookEvent.Estado.ERROR, proveedor='guesty')
        self._evento('b', estado=WebhookEvent.Estado.PROCESADO, proveedor='guesty')
        self._evento('c', estado=WebhookEvent.Estado.ERROR, proveedor='hostaway', tipo='otro')
        ids = lambda **q: [e['event_id'] for e in self.client.get(EVENTOS_URL, q).data]  # noqa: E731
        self.assertEqual(ids(estado='ERROR'), ['c', 'a'])
        self.assertEqual(ids(estado='ERROR', proveedor='guesty'), ['a'])
        self.assertEqual(ids(tipo='otro'), ['c'])
        self.assertEqual(ids(event_id='b'), ['b'])
        self.assertEqual(self.client.get(EVENTOS_URL, {'estado': 'NOPE'}).status_code, 400)

    def test_paginacion_con_antes(self):
        eventos = [self._evento(f'e{n}') for n in range(55)]
        primera = self.client.get(EVENTOS_URL).data
        self.assertEqual(len(primera), 50)
        self.assertEqual(primera[0]['id'], eventos[-1].pk)
        resto = self.client.get(EVENTOS_URL, {'antes': primera[-1]['id']}).data
        self.assertEqual([e['id'] for e in resto], [e.pk for e in reversed(eventos[:5])])
        self.assertEqual(self.client.get(EVENTOS_URL, {'antes': 'x'}).status_code, 400)

    def test_detalle_expone_payload_y_api_key(self):
        evento = self._evento('d', api_key=self.api_key, payload={'data': {'property_id': 'X'}})
        resp = self.client.get(f'{EVENTOS_URL}{evento.pk}/')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['payload'], {'data': {'property_id': 'X'}})
        self.assertEqual(resp.data['api_key'], {'id': self.api_key.pk, 'nombre': 'Guesty',
                                                'prefijo': self.api_key.prefijo})
        # El listado sigue siendo ligero
        self.assertNotIn('payload', self.client.get(EVENTOS_URL).data[0])

    def test_detalle_ajeno_404(self):
        ajeno = WebhookEvent.objects.create(owner=self.admin2, event_id='x', tipo='t')
        self.assertEqual(self.client.get(f'{EVENTOS_URL}{ajeno.pk}/').status_code, 404)
        self.assertEqual(self.client.post(f'{EVENTOS_URL}{ajeno.pk}/reprocesar/').status_code, 404)

    @patch('integraciones.tasks.procesar_evento_pms.apply_async')
    def test_reprocesar_evento_en_error(self, mock_encolar):
        evento = self._evento('r', estado=WebhookEvent.Estado.ERROR, error='sin propiedad',
                              payload={'data': {'property_id': 'LISTING-42'}})
        with self.captureOnCommitCallbacks(execute=True):
            resp = self.client.post(f'{EVENTOS_URL}{evento.pk}/reprocesar/')
        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED)
        mock_encolar.assert_called_once_with(args=[evento.pk], retry=False)
        evento.refresh_from_db()
        self.assertEqual(evento.estado, WebhookEvent.Estado.RECIBIDO)
        self.assertEqual(evento.error, '')

    @patch('integraciones.tasks.procesar_evento_pms.apply_async')
    def test_reprocesar_evento_resuelto_da_409(self, mock_encolar):
        evento = self._evento('p', estado=WebhookEvent.Estado.PROCESADO)
        self.assertEqual(self.client.post(f'{EVENTOS_URL}{evento.pk}/reprocesar/').status_code, 409)
        mock_encolar.assert_not_called()


# --- Webhooks salientes ---

import hashlib  # noqa: E402
import hmac  # noqa: E402
import io  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import socket  # noqa: E402
from datetime import timedelta  # noqa: E402
from uuid import uuid4  # noqa: E402

from celery.exceptions import SoftTimeLimitExceeded  # noqa: E402
from django.test import override_settings  # noqa: E402
from django.utils import timezone  # noqa: E402
from urllib3.response import HTTPResponse  # noqa: E402

from .models import EntregaWebhook, EventoSaliente, WebhookDestino  # noqa: E402
from .signals import BorradoOcupado, _espera_borrado  # noqa: E402
from .salientes import (  # noqa: E402
    MAX_INTENTOS_DESPACHO,
    UrlNoPermitida,
    _sesion,
    despachar_evento,
    entregar,
    reencolar_atascadas,
    validar_esquema_url,
    validar_url_destino,
)

DESTINOS_URL = '/api/v1/integraciones/destinos/'
ENTREGAS_URL = '/api/v1/integraciones/entregas/'
IP_PUBLICA = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 443))]
IP_PRIVADA = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('10.0.0.1', 443))]
URLOPEN = 'urllib3.connectionpool.HTTPConnectionPool.urlopen'


def _respuestas(*codigos):
    """side_effect para urlopen: devuelve los códigos en orden (o lanza si es excepción)."""
    pendientes = list(codigos)

    def _urlopen(pool, method, url, *args, **kwargs):
        siguiente = pendientes.pop(0) if len(pendientes) > 1 else pendientes[0]
        if isinstance(siguiente, BaseException) or (isinstance(siguiente, type) and issubclass(siguiente, BaseException)):
            raise siguiente
        return HTTPResponse(body=io.BytesIO(b'x' * 10), status=siguiente, headers={}, preload_content=False)
    return _urlopen


class BaseSalientesTest(BaseIntegracionTest):
    def setUp(self):
        super().setUp()
        self.destino = WebhookDestino.objects.create(owner=self.admin, url='https://pms.example.com/hook')
        self.inspeccion = Inspeccion.objects.create(propiedad=self.prop)

    def _completar(self, inspeccion=None):
        inspeccion = inspeccion or self.inspeccion
        inspeccion.estado = Inspeccion.Estado.COMPLETADA
        with self.captureOnCommitCallbacks(execute=True):
            inspeccion.save()


@patch('integraciones.salientes.socket.getaddrinfo', return_value=IP_PUBLICA)
class EntregaWebhookTest(BaseSalientesTest):
    def _entrega(self):
        with patch('integraciones.tasks.entregar_webhook.apply_async'):
            self._completar()
        return EntregaWebhook.objects.get()

    def test_firma_cabeceras_y_ip_fijada(self, _dns):
        entrega = self._entrega()
        with patch(URLOPEN, autospec=True, side_effect=_respuestas(200)) as mock_urlopen:
            self.assertEqual(entregar(entrega.pk), 'ENTREGADA')

        pool = mock_urlopen.call_args[0][0]
        kwargs = mock_urlopen.call_args[1]
        self.assertEqual(kwargs['method'], 'POST')
        # Conexión fijada a la IP validada, con SNI y verificación del hostname original
        self.assertEqual(pool.host, '93.184.216.34')
        self.assertEqual(pool.conn_kw.get('server_hostname'), 'pms.example.com')
        self.assertEqual(pool.assert_hostname, 'pms.example.com')
        self.assertFalse(kwargs['preload_content'])  # stream=True
        self.assertFalse(kwargs['redirect'])
        self.assertEqual(kwargs['timeout'].connect_timeout, 3)
        self.assertEqual(kwargs['timeout'].read_timeout, 5)

        cabeceras = kwargs['headers']
        cuerpo = kwargs['body']
        esperada = hmac.new(self.destino.secreto.encode(), cuerpo, hashlib.sha256).hexdigest()
        self.assertEqual(cabeceras['X-CheckIt-Signature'], f'sha256={esperada}')
        self.assertEqual(cabeceras['X-CheckIt-Event'], 'inspeccion.completada')
        self.assertEqual(cabeceras['X-CheckIt-Delivery'], str(entrega.entrega_id))
        self.assertEqual(cabeceras['Host'], 'pms.example.com')
        self.assertEqual(cabeceras['Connection'], 'close')

        payload = json.loads(cuerpo)
        self.assertEqual(payload['tipo'], 'inspeccion.completada')
        self.assertEqual(payload['event_id'], str(entrega.event_id))
        self.assertEqual(payload['data']['inspeccion_id'], self.inspeccion.pk)
        self.assertEqual(payload['data']['propiedad_id'], self.prop.pk)
        self.assertEqual(payload['data']['external_id'], 'LISTING-42')
        self.assertIn('fecha', payload)

        entrega.refresh_from_db()
        self.assertEqual(entrega.estado, EntregaWebhook.Estado.ENTREGADA)
        self.assertEqual(entrega.ultimo_codigo, 200)
        self.assertEqual(entrega.intentos, 1)
        self.assertIsNotNone(entrega.entregada)

    def test_proxy_de_entorno_ignorado(self, _dns):
        self.assertFalse(_sesion().trust_env)
        entrega = self._entrega()
        with patch.dict(os.environ, {'HTTPS_PROXY': 'http://10.0.0.1:3128', 'https_proxy': 'http://10.0.0.1:3128'}), \
                patch(URLOPEN, autospec=True, side_effect=_respuestas(200)) as mock_urlopen:
            entregar(entrega.pk)
        self.assertEqual(mock_urlopen.call_args[0][0].host, '93.184.216.34')

    def test_5xx_reintenta_hasta_el_maximo(self, _dns):
        from .tasks import entregar_webhook
        entrega = self._entrega()
        with patch(URLOPEN, autospec=True, side_effect=_respuestas(503)) as mock_urlopen:
            entregar_webhook.apply(args=[entrega.pk])  # en modo eager los reintentos se encadenan
        entrega.refresh_from_db()
        self.assertEqual(mock_urlopen.call_count, entregar_webhook.max_retries + 1)
        self.assertEqual(entrega.intentos, entregar_webhook.max_retries + 1)
        self.assertEqual(entrega.estado, EntregaWebhook.Estado.FALLIDA)
        self.assertEqual(entrega.ultimo_codigo, 503)

    def test_5xx_y_luego_exito(self, _dns):
        from .tasks import entregar_webhook
        entrega = self._entrega()
        with patch(URLOPEN, autospec=True, side_effect=_respuestas(500, 201)) as mock_urlopen:
            entregar_webhook.apply(args=[entrega.pk])
        entrega.refresh_from_db()
        self.assertEqual(mock_urlopen.call_count, 2)
        self.assertEqual(entrega.estado, EntregaWebhook.Estado.ENTREGADA)

    def test_backoff_exponencial(self, _dns):
        from celery.exceptions import Retry
        from .tasks import entregar_webhook
        entrega = self._entrega()
        with patch(URLOPEN, autospec=True, side_effect=_respuestas(502)), \
                patch.object(entregar_webhook, 'retry', side_effect=Retry()) as mock_retry:
            entregar_webhook.apply(args=[entrega.pk], retries=2)
        self.assertEqual(mock_retry.call_args[1]['countdown'], 30 * 4)

    def test_error_de_red_reintenta_sin_guardar_la_url(self, _dns):
        from celery.exceptions import Retry
        from .tasks import entregar_webhook
        entrega = self._entrega()
        with patch(URLOPEN, autospec=True, side_effect=_respuestas(OSError('pms.example.com caído'), 200)), \
                patch.object(entregar_webhook, 'retry', side_effect=Retry()):
            entregar_webhook.apply(args=[entrega.pk])
        entrega.refresh_from_db()
        self.assertEqual(entrega.estado, EntregaWebhook.Estado.PENDIENTE)
        self.assertEqual(entrega.error, 'Error de red: ConnectionError')
        self.assertNotIn('example.com', entrega.error)
        with patch(URLOPEN, autospec=True, side_effect=_respuestas(200)):
            entregar_webhook.apply(args=[entrega.pk])
        entrega.refresh_from_db()
        self.assertEqual(entrega.estado, EntregaWebhook.Estado.ENTREGADA)
        self.assertEqual(entrega.intentos, 2)

    def test_soft_time_limit_se_reintenta(self, _dns):
        entrega = self._entrega()
        with patch(URLOPEN, autospec=True, side_effect=_respuestas(SoftTimeLimitExceeded())):
            self.assertEqual(entregar(entrega.pk), 'REINTENTAR')
        entrega.refresh_from_db()
        self.assertEqual(entrega.estado, EntregaWebhook.Estado.PENDIENTE)
        self.assertEqual(entrega.intentos, 1)
        self.assertIn('Tiempo límite', entrega.error)

    def test_4xx_no_reintenta(self, _dns):
        from .tasks import entregar_webhook
        entrega = self._entrega()
        with patch(URLOPEN, autospec=True, side_effect=_respuestas(410)) as mock_urlopen:
            entregar_webhook.apply(args=[entrega.pk])
        entrega.refresh_from_db()
        self.assertEqual(mock_urlopen.call_count, 1)
        self.assertEqual(entrega.estado, EntregaWebhook.Estado.FALLIDA)
        self.assertEqual(entrega.ultimo_codigo, 410)

    def test_ssrf_dns_a_ip_privada_bloqueado(self, mock_dns):
        mock_dns.return_value = IP_PRIVADA
        entrega = self._entrega()
        with patch(URLOPEN, autospec=True) as mock_urlopen:
            self.assertEqual(entregar(entrega.pk), 'FALLIDA')
        mock_urlopen.assert_not_called()
        entrega.refresh_from_db()
        self.assertIn('URL bloqueada', entrega.error)

    def test_dns_rebinding_bloqueado_al_conectar(self, mock_dns):
        # Primera resolución (validación previa) pública; la de la conexión, privada
        mock_dns.side_effect = [IP_PUBLICA, IP_PRIVADA]
        entrega = self._entrega()
        with patch(URLOPEN, autospec=True) as mock_urlopen, \
                self.assertLogs('integraciones.salientes', level='WARNING') as logs:
            self.assertEqual(entregar(entrega.pk), 'FALLIDA')
        mock_urlopen.assert_not_called()
        self.assertEqual(mock_dns.call_count, 2)
        entrega.refresh_from_db()
        self.assertEqual(entrega.estado, EntregaWebhook.Estado.FALLIDA)
        # La IP interna va solo al log del servidor, nunca al error visible por el admin
        self.assertNotIn('10.0.0.1', entrega.error)
        self.assertTrue(any('10.0.0.1' in linea for linea in logs.output))

    def test_url_con_backslash_guardada_se_bloquea_al_entregar(self, _dns):
        entrega = self._entrega()
        WebhookDestino.objects.filter(pk=self.destino.pk).update(url='https://127.0.0.1\\@example.com/')
        with patch(URLOPEN, autospec=True) as mock_urlopen:
            self.assertEqual(entregar(entrega.pk), 'FALLIDA')
        mock_urlopen.assert_not_called()

    def test_destino_desactivado_no_envia(self, _dns):
        entrega = self._entrega()
        WebhookDestino.objects.filter(pk=self.destino.pk).update(activo=False)
        with patch(URLOPEN, autospec=True) as mock_urlopen:
            self.assertEqual(entregar(entrega.pk), 'FALLIDA')
        mock_urlopen.assert_not_called()

    def test_entrega_ya_cerrada_no_se_reenvia(self, _dns):
        entrega = self._entrega()
        with patch(URLOPEN, autospec=True, side_effect=_respuestas(200)) as mock_urlopen:
            entregar(entrega.pk)
            entregar(entrega.pk)
        self.assertEqual(mock_urlopen.call_count, 1)

    def test_resultado_tardio_no_pisa_una_entregada(self, _dns):
        entrega = self._entrega()

        def _otro_worker_entrega(pool, *args, **kwargs):
            EntregaWebhook.objects.filter(pk=entrega.pk).update(estado=EntregaWebhook.Estado.ENTREGADA)
            return HTTPResponse(body=io.BytesIO(b''), status=500, preload_content=False)

        with patch(URLOPEN, autospec=True, side_effect=_otro_worker_entrega):
            entregar(entrega.pk)
        entrega.refresh_from_db()
        self.assertEqual(entrega.estado, EntregaWebhook.Estado.ENTREGADA)

    def test_reserva_perdida_no_envia(self, _dns):
        from django.db.models.query import QuerySet
        entrega = self._entrega()
        first_original = QuerySet.first

        def _first_y_otro_worker_reserva(qs):
            # Otro worker reserva la entrega justo después de nuestra lectura
            obj = first_original(qs)
            EntregaWebhook.objects.filter(pk=entrega.pk).update(
                actualizada=timezone.now() + timedelta(seconds=1), intentos=1)
            return obj

        with patch.object(QuerySet, 'first', _first_y_otro_worker_reserva), \
                patch(URLOPEN, autospec=True) as mock_urlopen:
            entregar(entrega.pk)
        mock_urlopen.assert_not_called()
        entrega.refresh_from_db()
        self.assertEqual(entrega.intentos, 1)


class SsrfTest(TestCase):
    def test_ips_no_permitidas(self):
        for ip in ('127.0.0.1', '10.1.2.3', '192.168.1.1', '172.16.0.1', '169.254.169.254', '::1', '0.0.0.0',
                   '::ffff:127.0.0.1', '100.64.0.1', '64:ff9b::a00:1', '64:ff9b::808:808', '2002:a00:1::1',
                   '2001:0:4136:e378:8000:63bf:3fff:fdd2', 'fe80::1', 'fc00::1'):
            with self.subTest(ip=ip):
                host = f'[{ip}]' if ':' in ip else ip
                with self.assertRaises(UrlNoPermitida):
                    validar_url_destino(f'https://{host}/hook')

    def test_diferencias_de_parser_y_userinfo(self):
        for url in (
            'https://127.0.0.1\\@example.com/',
            'https://169.254.169.254\\@x.com/',
            'https://good.com:443@127.0.0.1/',
            'https://a@10.0.0.1/',
            'https://user:pass@pms.example.com/',
            'https://pms.example.com /hook',
            'https://pms.example.com/\nhook',
            'https://pms.exa\tmple.com/',
        ):
            with self.subTest(url=url), self.assertRaises(UrlNoPermitida):
                validar_esquema_url(url)

    def test_http_y_localhost_rechazados(self):
        for url in ('http://pms.example.com/hook', 'https://localhost/hook', 'ftp://pms.example.com/'):
            with self.subTest(url=url), self.assertRaises(UrlNoPermitida):
                validar_url_destino(url)

    @override_settings(DEBUG=True)
    def test_debug_no_relaja_la_proteccion(self):
        with self.assertRaises(UrlNoPermitida):
            validar_url_destino('http://127.0.0.1/hook')

    @patch('integraciones.salientes.PERMITIR_LOCAL', True)
    def test_permitir_local_admite_http_y_local(self):
        validar_url_destino('http://localhost:9000/hook')
        validar_url_destino('http://127.0.0.1/hook')

    @patch('integraciones.salientes.socket.getaddrinfo', return_value=IP_PUBLICA + IP_PRIVADA)
    def test_basta_una_ip_privada_entre_varias(self, _dns):
        with self.assertRaises(UrlNoPermitida):
            validar_url_destino('https://pms.example.com/hook')


@patch('integraciones.tasks.entregar_webhook.apply_async')
class SenalesSalientesTest(BaseSalientesTest):
    def test_completar_emite_y_encola_al_confirmar(self, mock_encolar):
        self._completar()
        entrega = EntregaWebhook.objects.get()
        self.assertEqual(entrega.evento, 'inspeccion.completada')
        self.assertEqual(entrega.destino, self.destino)
        self.assertEqual(entrega.inspeccion, self.inspeccion)
        mock_encolar.assert_called_once_with(args=[entrega.pk], retry=False)

    def test_no_encola_hasta_confirmar_transaccion(self, mock_encolar):
        self.inspeccion.estado = Inspeccion.Estado.COMPLETADA
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            self.inspeccion.save()
        mock_encolar.assert_not_called()
        # El webhook y el sellado del manifiesto Merkle (inspecciones.signals)
        self.assertEqual(len(callbacks), 2)

    def test_solo_dispara_en_la_transicion(self, mock_encolar):
        self._completar()
        # Guardados posteriores ya en COMPLETADA no reemiten
        with self.captureOnCommitCallbacks(execute=True):
            self.inspeccion.save()
            self.inspeccion.operario = self.operario
            self.inspeccion.save(update_fields=['operario'])
        self.assertEqual(EntregaWebhook.objects.count(), 1)
        self.assertEqual(mock_encolar.call_count, 1)

    def test_otros_cambios_de_estado_no_emiten(self, mock_encolar):
        self.inspeccion.estado = Inspeccion.Estado.EN_PROGRESO
        with self.captureOnCommitCallbacks(execute=True):
            self.inspeccion.save()
        self.assertEqual(EntregaWebhook.objects.count(), 0)

    def test_pdf_listo_emite_una_vez(self, mock_encolar):
        self.inspeccion.pdf_estado = Inspeccion.PdfEstado.GENERANDO
        self.inspeccion.save(update_fields=['pdf_estado'])
        self.inspeccion.pdf_estado = Inspeccion.PdfEstado.LISTO
        self.inspeccion.pdf_ruta = default_storage.save('informes/x.pdf', ContentFile(b'%PDF-1.7 x'))
        with self.captureOnCommitCallbacks(execute=True):
            self.inspeccion.save(update_fields=['pdf_estado', 'pdf_ruta'])
            self.inspeccion.save(update_fields=['pdf_estado', 'pdf_ruta'])
        entrega = EntregaWebhook.objects.get()
        self.assertEqual(entrega.evento, 'pdf.listo')
        datos = entrega.payload['data']
        self.assertIn('/api/v1/informes/', datos['pdf_url'])
        self.assertIn('pdf_url_caduca', datos)
        # El enlace funciona sin autenticación
        ruta = datos['pdf_url'].split('/api/v1/', 1)[1]
        resp = self.client.get(f'/api/v1/{ruta}')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(b''.join(resp.streaming_content), b'%PDF-1.7 x')

    def _generar_pdf(self, firmar=None, ejecutar=True):
        from inspecciones.tasks import generar_pdf_async

        def firmar_por_defecto(entrada, salida):
            open(salida, 'wb').write(b'%PDF-1.7 x')

        with patch('inspecciones.services.pdf_generator.generar_informe_base',
                   side_effect=lambda insp, ruta: open(ruta, 'wb').close() or ruta), \
                patch('inspecciones.services.pdf_signer.firmar_pdf_reclamacion',
                      side_effect=firmar or firmar_por_defecto), \
                self.captureOnCommitCallbacks(execute=ejecutar):
            generar_pdf_async.apply(args=[self.inspeccion.pk])

    def test_la_tarea_del_pdf_emite_pdf_listo(self, mock_encolar):
        # Regresión: la tarea marca LISTO con un UPDATE condicional, que no dispara post_save
        self._generar_pdf()
        self.inspeccion.refresh_from_db()
        self.assertEqual(self.inspeccion.pdf_estado, Inspeccion.PdfEstado.LISTO)
        entrega = EntregaWebhook.objects.get()
        self.assertEqual(entrega.evento, 'pdf.listo')
        self.assertEqual(entrega.payload['data']['pdf_estado'], Inspeccion.PdfEstado.LISTO)
        self.assertIn('pdf_url', entrega.payload['data'])
        mock_encolar.assert_called_once_with(args=[entrega.pk], retry=False)

    def test_si_el_worker_muere_tras_guardar_el_pdf_el_evento_sigue_en_el_outbox(self, mock_encolar):
        # Los callbacks on_commit no llegan a ejecutarse
        self._generar_pdf(ejecutar=False)
        self.inspeccion.refresh_from_db()
        self.assertEqual(self.inspeccion.pdf_estado, Inspeccion.PdfEstado.LISTO)
        evento = EventoSaliente.objects.get(tipo='pdf.listo')
        self.assertEqual(evento.estado, EventoSaliente.Estado.PENDIENTE)

    def test_a_time_limit_while_announcing_does_not_leave_a_ready_report_without_event(self, mock_encolar):
        from celery.exceptions import SoftTimeLimitExceeded
        with patch('integraciones.salientes._destinos_suscritos', side_effect=SoftTimeLimitExceeded()):
            self._generar_pdf()
        self.inspeccion.refresh_from_db()
        # Se deshacen los dos: el reintento vuelve a generar el acta y avisa
        self.assertNotEqual(self.inspeccion.pdf_estado, Inspeccion.PdfEstado.LISTO)
        self.assertFalse(EventoSaliente.objects.filter(tipo='pdf.listo').exists())

    def test_si_falla_una_senal_al_completar_no_queda_completada_sin_evento(self, mock_encolar):
        self.inspeccion.operario = self.operario
        self.inspeccion.save()
        self.client.force_authenticate(user=self.operario)
        self.client.raise_request_exception = False
        with patch('inspecciones.services.manifiesto.congelar_manifiesto', side_effect=RuntimeError('boom')), \
                self.captureOnCommitCallbacks(execute=True):
            resp = self.client.patch(
                f'/api/v1/inspecciones/{self.inspeccion.pk}/', {'estado': 'COMPLETADA'}, format='json'
            )
        self.assertEqual(resp.status_code, 500)
        self.inspeccion.refresh_from_db()
        # Todo o nada: el cliente puede reintentar sin dejar una COMPLETADA sin manifiesto
        self.assertNotEqual(self.inspeccion.estado, Inspeccion.Estado.COMPLETADA)
        self.assertFalse(EventoSaliente.objects.exists())

    def test_pdf_descartado_no_emite_pdf_listo(self, mock_encolar):
        def firmar_y_cambiar_raiz(entrada, salida):
            Inspeccion.objects.filter(pk=self.inspeccion.pk).update(manifiesto_raiz='ef' * 32)
            open(salida, 'wb').write(b'%PDF-1.7 x')

        self._generar_pdf(firmar_y_cambiar_raiz)
        self.assertFalse(EntregaWebhook.objects.filter(evento='pdf.listo').exists())

    def test_inspeccion_completada_sin_pdf_url(self, mock_encolar):
        self._completar()
        self.assertNotIn('pdf_url', EntregaWebhook.objects.get().payload['data'])

    def test_respeta_eventos_suscritos_y_destinos_inactivos(self, mock_encolar):
        self.destino.eventos = ['pdf.listo']
        self.destino.save()
        WebhookDestino.objects.create(owner=self.admin, url='https://b.example.com', activo=False)
        self._completar()
        self.assertEqual(EntregaWebhook.objects.count(), 0)

    def test_varios_destinos_comparten_event_id(self, mock_encolar):
        WebhookDestino.objects.create(owner=self.admin, url='https://b.example.com')
        self._completar()
        entregas = list(EntregaWebhook.objects.all())
        self.assertEqual(len(entregas), 2)
        self.assertEqual(entregas[0].event_id, entregas[1].event_id)
        self.assertNotEqual(entregas[0].entrega_id, entregas[1].entrega_id)

    def test_no_notifica_a_destinos_de_otro_tenant(self, mock_encolar):
        ajeno = WebhookDestino.objects.create(owner=self.admin2, url='https://ajeno.example.com')
        self._completar()
        self.assertFalse(EntregaWebhook.objects.filter(destino=ajeno).exists())
        self.assertEqual(EntregaWebhook.objects.count(), 1)

    def test_fallo_al_emitir_no_rompe_el_guardado(self, mock_encolar):
        with patch('integraciones.salientes.emitir_evento', side_effect=Exception('boom')):
            self._completar()
        self.inspeccion.refresh_from_db()
        self.assertEqual(self.inspeccion.estado, Inspeccion.Estado.COMPLETADA)

    def test_sin_broker_queda_pendiente(self, mock_encolar):
        mock_encolar.side_effect = Exception('Redis caído')
        self._completar()
        self.assertEqual(EntregaWebhook.objects.get().estado, EntregaWebhook.Estado.PENDIENTE)

    def test_completar_via_api_emite(self, mock_encolar):
        self.inspeccion.operario = self.operario
        self.inspeccion.save()
        self.client.force_authenticate(user=self.operario)
        with self.captureOnCommitCallbacks(execute=True):
            resp = self.client.patch(
                f'/api/v1/inspecciones/{self.inspeccion.pk}/', {'estado': 'COMPLETADA'}, format='json'
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(EntregaWebhook.objects.count(), 1)
        mock_encolar.assert_called_once()


@patch('integraciones.tasks.entregar_webhook.apply_async')
class AtascadasTest(BaseSalientesTest):
    def _entrega(self, hace_minutos, estado=EntregaWebhook.Estado.PENDIENTE):
        entrega = EntregaWebhook.objects.create(destino=self.destino, evento='pdf.listo', event_id=uuid4(),
                                                estado=estado)
        EntregaWebhook.objects.filter(pk=entrega.pk).update(
            actualizada=timezone.now() - timedelta(minutes=hace_minutos))
        return entrega

    def test_tarea_periodica_reencola_solo_las_atascadas(self, mock_encolar):
        from .tasks import reencolar_entregas_atascadas
        vieja = self._entrega(30)
        self._entrega(2)
        self._entrega(30, estado=EntregaWebhook.Estado.FALLIDA)
        self.assertEqual(reencolar_entregas_atascadas.apply().get(), 1)
        mock_encolar.assert_called_once_with(args=[vieja.pk], retry=False)
        # Ya reclamada: una segunda pasada inmediata no la duplica
        self.assertEqual(reencolar_atascadas(), 0)

    def test_reintento_manual_de_pendiente(self, mock_encolar):
        reciente = self._entrega(2)
        vieja = self._entrega(30)
        self.client.force_authenticate(user=self.admin)
        self.assertEqual(self.client.post(f'{ENTREGAS_URL}{reciente.pk}/reintentar/').status_code, 409)
        with self.captureOnCommitCallbacks(execute=True):
            resp = self.client.post(f'{ENTREGAS_URL}{vieja.pk}/reintentar/')
        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED)
        mock_encolar.assert_called_once_with(args=[vieja.pk], retry=False)


class WebhookDestinoApiTest(BaseIntegracionTest):
    def test_crear_muestra_secreto_una_sola_vez(self):
        self.client.force_authenticate(user=self.admin)
        resp = self.client.post(DESTINOS_URL, {'url': 'https://pms.example.com/hook'}, format='json')
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertTrue(resp.data['secreto'].startswith('whsec_'))
        self.assertEqual(
            resp.data['eventos'],
            ['inspeccion.completada', 'pdf.listo', 'manifiesto.sellado', 'inspeccion.reabierta'],
        )
        destino = WebhookDestino.objects.get()
        self.assertEqual(destino.owner, self.admin)
        self.assertEqual(destino.secreto, resp.data['secreto'])
        self.assertEqual(resp.data['secreto_prefijo'], f'whsec_…{destino.secreto[-4:]}')
        for r in (self.client.get(DESTINOS_URL).data[0], self.client.get(f'{DESTINOS_URL}{destino.pk}/').data):
            self.assertNotIn('secreto', r)
            self.assertNotIn(destino.secreto, json.dumps(r))

    def test_validaciones_de_url_y_eventos(self):
        self.client.force_authenticate(user=self.admin)
        for datos in (
            {'url': 'http://pms.example.com/hook'},
            {'url': 'https://127.0.0.1/hook'},
            {'url': 'https://169.254.169.254/latest'},
            {'url': 'https://localhost/hook'},
            {'url': 'https://127.0.0.1\\@example.com/'},
            {'url': 'https://good.com:443@127.0.0.1/'},
            {'url': 'https://a@10.0.0.1/'},
            {'url': 'https://pms.example.com', 'eventos': []},
            {'url': 'https://pms.example.com', 'eventos': ['otro.evento']},
        ):
            with self.subTest(datos=datos):
                resp = self.client.post(DESTINOS_URL, datos, format='json')
                self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(WebhookDestino.objects.count(), 0)

    @patch('integraciones.views.MAX_DESTINOS', 2)
    def test_maximo_de_destinos_activos(self):
        self.client.force_authenticate(user=self.admin)
        for i in range(2):
            self.assertEqual(self.client.post(DESTINOS_URL, {'url': f'https://p{i}.example.com'}, format='json').status_code, 201)
        resp = self.client.post(DESTINOS_URL, {'url': 'https://p3.example.com'}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('máximo de 2', resp.data['detail'])
        # Inactivos no cuentan, pero reactivar uno sí se comprueba
        resp = self.client.post(DESTINOS_URL, {'url': 'https://p3.example.com', 'activo': False}, format='json')
        self.assertEqual(resp.status_code, 201)
        url = f"{DESTINOS_URL}{resp.data['id']}/"
        self.assertEqual(self.client.patch(url, {'activo': True}, format='json').status_code, 400)
        self.assertEqual(self.client.patch(url, {'nombre': 'x'}, format='json').status_code, 200)
        # Otro tenant tiene su propio cupo
        self.client.force_authenticate(user=self.admin2)
        self.assertEqual(self.client.post(DESTINOS_URL, {'url': 'https://q.example.com'}, format='json').status_code, 201)

    def test_rotar_secreto(self):
        destino = WebhookDestino.objects.create(owner=self.admin, url='https://a.example.com')
        anterior = destino.secreto
        self.client.force_authenticate(user=self.admin)
        resp = self.client.post(f'{DESTINOS_URL}{destino.pk}/rotar-secreto/')
        self.assertEqual(resp.status_code, 200)
        destino.refresh_from_db()
        self.assertNotEqual(destino.secreto, anterior)
        self.assertEqual(resp.data['secreto'], destino.secreto)
        self.assertEqual(resp.data['secreto_prefijo'], f'whsec_…{destino.secreto[-4:]}')
        self.client.force_authenticate(user=self.admin2)
        self.assertEqual(self.client.post(f'{DESTINOS_URL}{destino.pk}/rotar-secreto/').status_code, 404)

    def test_editar_y_borrar_destino_propio(self):
        destino = WebhookDestino.objects.create(owner=self.admin, url='https://a.example.com')
        self.client.force_authenticate(user=self.admin)
        resp = self.client.patch(f'{DESTINOS_URL}{destino.pk}/', {'activo': False, 'eventos': ['pdf.listo']}, format='json')
        self.assertEqual(resp.status_code, 200)
        destino.refresh_from_db()
        self.assertFalse(destino.activo)
        self.assertEqual(destino.eventos, ['pdf.listo'])
        resp = self.client.patch(f'{DESTINOS_URL}{destino.pk}/', {'url': 'https://10.0.0.1/'}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(self.client.delete(f'{DESTINOS_URL}{destino.pk}/').status_code, 204)
        self.assertFalse(WebhookDestino.objects.exists())

    def test_destino_ajeno_devuelve_404(self):
        ajeno = WebhookDestino.objects.create(owner=self.admin2, url='https://ajeno.example.com')
        self.client.force_authenticate(user=self.admin)
        url = f'{DESTINOS_URL}{ajeno.pk}/'
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.patch(url, {'activo': False}, format='json').status_code, 404)
        self.assertEqual(self.client.delete(url).status_code, 404)
        ajeno.refresh_from_db()
        self.assertTrue(ajeno.activo)
        self.assertEqual(self.client.get(DESTINOS_URL).data, [])

    def test_operario_no_gestiona_destinos(self):
        self.client.force_authenticate(user=self.operario)
        self.assertEqual(self.client.get(DESTINOS_URL).status_code, 403)
        self.assertEqual(self.client.get(ENTREGAS_URL).status_code, 403)

    def test_entregas_solo_del_tenant_y_filtros(self):
        mio = WebhookDestino.objects.create(owner=self.admin, url='https://a.example.com')
        ajeno = WebhookDestino.objects.create(owner=self.admin2, url='https://b.example.com')
        e1 = EntregaWebhook.objects.create(destino=mio, evento='pdf.listo', event_id=uuid4())
        EntregaWebhook.objects.create(destino=mio, evento='pdf.listo', event_id=uuid4(),
                                      estado=EntregaWebhook.Estado.FALLIDA)
        e_ajena = EntregaWebhook.objects.create(destino=ajeno, evento='pdf.listo', event_id=uuid4(),
                                                estado=EntregaWebhook.Estado.FALLIDA)
        self.client.force_authenticate(user=self.admin)
        self.assertEqual(len(self.client.get(ENTREGAS_URL).data), 2)
        resp = self.client.get(ENTREGAS_URL, {'estado': 'PENDIENTE'})
        self.assertEqual([e['id'] for e in resp.data], [e1.pk])
        self.assertEqual(self.client.get(ENTREGAS_URL, {'destino': ajeno.pk}).data, [])
        self.assertEqual(self.client.get(ENTREGAS_URL, {'estado': 'X'}).status_code, 400)
        self.assertEqual(self.client.get(ENTREGAS_URL, {'destino': 'x'}).status_code, 400)
        url = f'{ENTREGAS_URL}{e_ajena.pk}/reintentar/'
        self.assertEqual(self.client.post(url).status_code, 404)

    @patch('integraciones.tasks.entregar_webhook.apply_async')
    def test_reintentar_entrega_fallida(self, mock_encolar):
        destino = WebhookDestino.objects.create(owner=self.admin, url='https://a.example.com')
        entrega = EntregaWebhook.objects.create(destino=destino, evento='pdf.listo', event_id=uuid4(),
                                                estado=EntregaWebhook.Estado.FALLIDA)
        self.client.force_authenticate(user=self.admin)
        url = f'{ENTREGAS_URL}{entrega.pk}/reintentar/'
        with self.captureOnCommitCallbacks(execute=True):
            resp = self.client.post(url)
        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED)
        entrega.refresh_from_db()
        self.assertEqual(entrega.estado, EntregaWebhook.Estado.PENDIENTE)
        mock_encolar.assert_called_once_with(args=[entrega.pk], retry=False)
        # Ahora es PENDIENTE reciente: no se puede reintentar de nuevo
        self.assertEqual(self.client.post(url).status_code, status.HTTP_409_CONFLICT)


@patch('integraciones.salientes.socket.getaddrinfo', return_value=IP_PUBLICA)
class AdaptadorIpFijadaTest(TestCase):
    """
    Guarda contra actualizaciones de `requests`: el anti-rebinding depende de que
    HTTPAdapter llame a build_connection_pool_key_attributes al abrir la conexión.
    Si deja de hacerlo, la conexión volvería a resolver el nombre por su cuenta.
    """

    def test_la_conexion_real_usa_la_ip_validada(self, mock_dns):
        with patch(URLOPEN, autospec=True, side_effect=_respuestas(200)) as mock_urlopen:
            with _sesion() as sesion:
                sesion.post('https://pms.example.com/hook', data=b'{}', timeout=1, allow_redirects=False)
        mock_dns.assert_called_once()
        pool = mock_urlopen.call_args.args[0]
        self.assertEqual(pool.host, '93.184.216.34', 'requests ya no llama al hook del adaptador')
        self.assertEqual(pool.conn_kw.get('server_hostname'), 'pms.example.com')
        self.assertEqual(pool.assert_hostname, 'pms.example.com')


class ChecksTest(TestCase):
    def _errores(self):
        from .checks import check_permitir_local
        return check_permitir_local(None)

    @override_settings(DEBUG=False)
    @patch('integraciones.salientes.PERMITIR_LOCAL', True)
    def test_avisa_si_permitir_local_en_produccion(self):
        avisos = self._errores()
        self.assertEqual([a.id for a in avisos], ['integraciones.W001'])

    @override_settings(DEBUG=True)
    @patch('integraciones.salientes.PERMITIR_LOCAL', True)
    def test_sin_aviso_en_desarrollo(self):
        self.assertEqual(self._errores(), [])

    @override_settings(DEBUG=False)
    def test_sin_aviso_por_defecto(self):
        self.assertEqual(self._errores(), [])


class ThrottleGestionTest(BaseIntegracionTest):
    def test_vistas_de_gestion_limitadas(self):
        from rest_framework.settings import api_settings
        from rest_framework.throttling import ScopedRateThrottle
        rates = {**api_settings.DEFAULT_THROTTLE_RATES, 'integraciones': '2/min'}
        self.client.force_authenticate(user=self.admin)
        for url in (API_KEYS_URL, EVENTOS_URL, DESTINOS_URL, ENTREGAS_URL):
            cache.clear()
            with self.subTest(url=url), patch.object(ScopedRateThrottle, 'THROTTLE_RATES', rates):
                self.client.get(url)
                self.client.get(url)
                self.assertEqual(self.client.get(url).status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    def test_scope_configurado(self):
        from rest_framework.settings import api_settings
        self.assertIn('integraciones', api_settings.DEFAULT_THROTTLE_RATES)


class PurgaEntregasTest(BaseSalientesTest):
    def _entrega(self, dias, estado):
        entrega = EntregaWebhook.objects.create(destino=self.destino, evento='pdf.listo', event_id=uuid4(),
                                                estado=estado)
        EntregaWebhook.objects.filter(pk=entrega.pk).update(creada=timezone.now() - timedelta(days=dias))
        return entrega

    def test_borra_solo_cerradas_antiguas(self):
        from .salientes import purgar_entregas_antiguas
        E = EntregaWebhook.Estado
        viejas = [self._entrega(100, E.ENTREGADA), self._entrega(100, E.FALLIDA)]
        quedan = [self._entrega(100, E.PENDIENTE), self._entrega(10, E.ENTREGADA)]
        self.assertEqual(purgar_entregas_antiguas(dias=90, lote=1), 2)
        restantes = set(EntregaWebhook.objects.values_list('pk', flat=True))
        self.assertEqual(restantes, {e.pk for e in quedan})
        self.assertFalse(restantes & {e.pk for e in viejas})

    def test_tarea_periodica_registrada(self):
        from django.conf import settings
        from .tasks import purgar_entregas_webhook
        tareas = {c['task'] for c in settings.CELERY_BEAT_SCHEDULE.values()}
        self.assertIn('integraciones.tasks.purgar_entregas_webhook', tareas)
        self._entrega(200, EntregaWebhook.Estado.ENTREGADA)
        self.assertEqual(purgar_entregas_webhook.apply().get(), 1)


@patch('integraciones.tasks.entregar_webhook.apply_async')
class TestigoRaizTest(BaseSalientesTest):
    """#27: la raíz del manifiesto (y su sello) sale hacia el PMS, fuera del control de CheckIt."""

    SELLO = {
        'token': b'tst', 'url': 'https://tsa.example/tsr', 'cualificada': False, 'verificado': True,
    }

    def _sellar(self, ejecutar=True):
        from inspecciones.services.manifiesto import sellar_manifiesto
        datos = {**self.SELLO, 'timestamp': timezone.now()}
        with patch('inspecciones.services.manifiesto.solicitar_sello_tiempo', return_value=datos), \
                self.captureOnCommitCallbacks(execute=ejecutar):
            return sellar_manifiesto(self.inspeccion.pk)

    def test_si_el_worker_muere_tras_sellar_el_evento_sigue_en_el_outbox(self, mock_encolar):
        self._completar()
        self.assertTrue(self._sellar(ejecutar=False))
        evento = EventoSaliente.objects.get(tipo='manifiesto.sellado')
        self.assertEqual(evento.estado, EventoSaliente.Estado.PENDIENTE)
        self.assertIsNotNone(evento.datos['manifiesto']['tsa_timestamp'])

    def test_a_time_limit_while_announcing_does_not_leave_a_seal_without_event(self, mock_encolar):
        from celery.exceptions import SoftTimeLimitExceeded
        self._completar()
        with patch('integraciones.salientes._destinos_suscritos', side_effect=SoftTimeLimitExceeded()), \
                self.assertRaises(SoftTimeLimitExceeded):
            self._sellar()
        self.inspeccion.refresh_from_db()
        self.assertIsNone(self.inspeccion.manifiesto_tsa_token)
        self.assertFalse(EventoSaliente.objects.filter(tipo='manifiesto.sellado').exists())
        # El re-sellado periódico lo recoge, y esta vez avisa
        self.assertTrue(self._sellar())
        self.assertTrue(EventoSaliente.objects.filter(tipo='manifiesto.sellado').exists())

    def test_completada_lleva_la_raiz_congelada_sin_sello(self, mock_encolar):
        self._completar()
        self.inspeccion.refresh_from_db()
        manifiesto = EntregaWebhook.objects.get().payload['data']['manifiesto']
        self.assertEqual(manifiesto['raiz'], self.inspeccion.manifiesto_raiz)
        self.assertEqual((manifiesto['version'], manifiesto['evidencias'], manifiesto['hojas']), (3, 0, 1))
        self.assertIsNone(manifiesto['tsa_timestamp'])

    def test_sellar_emite_manifiesto_sellado_una_vez(self, mock_encolar):
        self._completar()
        self.assertTrue(self._sellar())
        self.assertTrue(self._sellar())  # ya sellado: no reemite
        entrega = EntregaWebhook.objects.get(evento='manifiesto.sellado')
        self.inspeccion.refresh_from_db()
        manifiesto = entrega.payload['data']['manifiesto']
        self.assertEqual(manifiesto['raiz'], self.inspeccion.manifiesto_raiz)
        self.assertEqual(manifiesto['tsa_timestamp'], self.inspeccion.manifiesto_tsa_timestamp.isoformat())
        self.assertEqual(manifiesto['tsa_url'], 'https://tsa.example/tsr')
        self.assertFalse(manifiesto['tsa_cualificada'])
        self.assertTrue(manifiesto['tsa_verificado'])

    def test_tsa_caida_no_emite(self, mock_encolar):
        from inspecciones.services.manifiesto import sellar_manifiesto
        self._completar()
        with patch('inspecciones.services.manifiesto.solicitar_sello_tiempo', return_value=None), \
                self.captureOnCommitCallbacks(execute=True):
            self.assertFalse(sellar_manifiesto(self.inspeccion.pk))
        self.assertFalse(EntregaWebhook.objects.filter(evento='manifiesto.sellado').exists())

    def test_respeta_la_suscripcion(self, mock_encolar):
        self.destino.eventos = ['pdf.listo']
        self.destino.save()
        self._completar()
        self._sellar()
        self.assertEqual(EntregaWebhook.objects.count(), 0)

    def test_sin_raiz_no_hay_bloque_manifiesto(self, mock_encolar):
        from .salientes import construir_payload
        datos = construir_payload('pdf.listo', self.inspeccion, uuid4())['data']
        self.assertNotIn('manifiesto', datos)

    def test_pdf_listo_dice_que_raiz_describe_el_pdf(self, mock_encolar):
        self._completar()
        self._sellar()
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(
            pdf_estado=Inspeccion.PdfEstado.GENERANDO, pdf_ruta=default_storage.save('informes/y.pdf', ContentFile(b'%PDF')),
        )
        self.inspeccion.refresh_from_db()
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(
            pdf_estado=Inspeccion.PdfEstado.LISTO, pdf_manifiesto_raiz=self.inspeccion.manifiesto_raiz,
        )
        from inspecciones.signals import anunciar, pdf_listo
        with self.captureOnCommitCallbacks(execute=True):
            anunciar(pdf_listo, self.inspeccion.pk)
        datos = EntregaWebhook.objects.get(evento='pdf.listo').payload['data']
        self.assertEqual(datos['pdf_manifiesto_raiz'], self.inspeccion.manifiesto_raiz)
        self.assertEqual(datos['manifiesto']['raiz'], self.inspeccion.manifiesto_raiz)

    def test_destino_nuevo_se_suscribe_al_evento(self, mock_encolar):
        self.assertIn('manifiesto.sellado', WebhookDestino.objects.create(
            owner=self.admin, url='https://pms.example.com/otro').eventos)

    def test_sellado_lleva_el_token_para_verificarlo_fuera(self, mock_encolar):
        import base64
        self._completar()
        self._sellar()
        manifiesto = EntregaWebhook.objects.get(evento='manifiesto.sellado').payload['data']['manifiesto']
        self.assertEqual(base64.b64decode(manifiesto['tsa_token']), b'tst')

    def test_reabierta_tras_sellar_no_emite(self, mock_encolar):
        from inspecciones.signals import anunciar, manifiesto_sellado
        self._completar()
        with self.captureOnCommitCallbacks(execute=True):
            anunciar(manifiesto_sellado, self.inspeccion.pk, raiz='ab' * 32)
        self.assertFalse(EntregaWebhook.objects.filter(evento='manifiesto.sellado').exists())

    def test_manifiesto_corrupto_no_tumba_el_webhook(self, mock_encolar):
        self._completar()
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(manifiesto=['no', 'dict'])
        from django.db import transaction
        from .salientes import construir_payload
        with patch('integraciones.salientes.avisar') as aviso, \
                self.assertLogs('integraciones.salientes', level='ERROR'):
            # Si la transacción se deshace, no hay aviso
            with self.captureOnCommitCallbacks(execute=True), self.assertRaises(RuntimeError), \
                    transaction.atomic():
                construir_payload('pdf.listo', self.inspeccion, uuid4())
                raise RuntimeError('rollback')
            aviso.assert_not_called()
            with self.captureOnCommitCallbacks(execute=True):
                manifiesto = construir_payload('pdf.listo', self.inspeccion, uuid4())['data']['manifiesto']
        aviso.assert_called_once_with(
            'Webhook con un manifiesto guardado que no se puede interpretar', inspeccion_id=self.inspeccion.pk,
        )
        self.assertIsNone(manifiesto['hojas'])
        self.assertIsNone(manifiesto['version'])
        self.assertIsNone(manifiesto['evidencias'])
        self.assertTrue(manifiesto['raiz'])

    def test_distingue_evidencias_de_hojas(self, mock_encolar):
        # ADR-005: el tipo de inspección y el checklist son hojas, pero no evidencias
        from inspecciones.models import Evidencia, PuntoInspeccion
        from inspecciones.services.checklist import instanciar_checklist
        from propiedades.models import PlantillaChecklist
        plantilla = PlantillaChecklist.objects.create(owner=self.admin, nombre='Piso', estructura={
            'estancias': [{'nombre': 'Cocina', 'puntos': [{'texto': 'Horno'}]}],
        })
        instanciar_checklist(self.inspeccion, plantilla)
        PuntoInspeccion.objects.filter(inspeccion=self.inspeccion).update(resultado='OK')
        for n in range(2):
            Evidencia.objects.create(inspeccion=self.inspeccion, foto='evidencias/x.jpg', hash_sha256=f'{n:064x}')
        self._completar()
        manifiesto = EntregaWebhook.objects.get(evento='inspeccion.completada').payload['data']['manifiesto']
        self.assertEqual((manifiesto['version'], manifiesto['evidencias'], manifiesto['hojas']), (3, 2, 4))
        # El PMS no recibe los metadatos sellados ni las sales: solo estas claves
        self.assertEqual(set(manifiesto), {
            'raiz', 'version', 'hojas', 'evidencias', 'tsa_token', 'tsa_timestamp', 'tsa_url',
            'tsa_cualificada', 'tsa_verificado', 'raiz_anterior',
        })
        for dato in ('Cocina', 'Horno'):
            self.assertNotIn(dato, json.dumps(manifiesto))

    def test_v1_cuenta_todas_las_hojas_como_evidencias(self, mock_encolar):
        self._completar()
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(
            manifiesto={'hojas': [{'evidencia': 1, 'sha256': 'a' * 64}, {'evidencia': 2, 'sha256': 'b' * 64}]},
        )
        from .salientes import construir_payload
        manifiesto = construir_payload('pdf.listo', self.inspeccion, uuid4())['data']['manifiesto']
        self.assertEqual((manifiesto['version'], manifiesto['evidencias'], manifiesto['hojas']), (1, 2, 2))

    def test_version_desconocida_no_inventa_el_numero_de_evidencias(self, mock_encolar):
        self._completar()
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(manifiesto={'version': 3, 'hojas': [{}, {}]})
        from .salientes import construir_payload
        manifiesto = construir_payload('pdf.listo', self.inspeccion, uuid4())['data']['manifiesto']
        self.assertEqual((manifiesto['version'], manifiesto['evidencias'], manifiesto['hojas']), (None, None, 2))

    def test_fallo_al_avisar_no_marca_el_pdf_como_error(self, mock_encolar):
        # Si avisar falla, el PDF ya guardado como LISTO no debe pasar a ERROR ni regenerarse
        with patch('inspecciones.signals.Inspeccion.objects.select_related', side_effect=RuntimeError('bd caída')):
            SenalesSalientesTest._generar_pdf(self)
        self.inspeccion.refresh_from_db()
        self.assertEqual(self.inspeccion.pdf_estado, Inspeccion.PdfEstado.LISTO)


@patch('integraciones.tasks.entregar_webhook.apply_async')
class OutboxTest(BaseSalientesTest):
    """El evento se registra en la transacción del cambio y se reparte al confirmar:
    si el reparto falla o el proceso muere, queda PENDIENTE para el barrido."""

    def _registrar_sin_despachar(self):
        self.inspeccion.estado = Inspeccion.Estado.COMPLETADA
        with self.captureOnCommitCallbacks(execute=False):
            self.inspeccion.save()
        return EventoSaliente.objects.get()

    def test_completar_registra_el_evento_y_lo_despacha_al_confirmar(self, mock_encolar):
        self._completar()
        evento = EventoSaliente.objects.get()
        self.assertEqual(evento.estado, EventoSaliente.Estado.DESPACHADO)
        self.assertEqual(evento.tipo, 'inspeccion.completada')
        self.assertEqual(evento.owner, self.admin)
        entrega = EntregaWebhook.objects.get()
        self.assertEqual(entrega.evento_saliente, evento)
        self.assertEqual(entrega.event_id, evento.event_id)
        self.assertEqual(entrega.payload['event_id'], str(evento.event_id))
        mock_encolar.assert_called_once_with(args=[entrega.pk], retry=False)

    def test_sin_despachar_el_evento_queda_pendiente(self, mock_encolar):
        evento = self._registrar_sin_despachar()
        self.assertEqual(evento.estado, EventoSaliente.Estado.PENDIENTE)
        self.assertEqual(EntregaWebhook.objects.count(), 0)
        self.assertIsNotNone(evento.datos)

    def test_despachar_dos_veces_no_duplica_entregas(self, mock_encolar):
        evento = self._registrar_sin_despachar()
        with self.captureOnCommitCallbacks(execute=True):
            despachar_evento(evento.pk)
            despachar_evento(evento.pk)
        self.assertEqual(EntregaWebhook.objects.count(), 1)
        self.assertEqual(mock_encolar.call_count, 1)

    def test_una_sola_entrega_por_destino_y_evento(self, mock_encolar):
        from django.db import IntegrityError, transaction
        self._completar()
        entrega = EntregaWebhook.objects.get()
        with self.assertRaises(IntegrityError), transaction.atomic():
            EntregaWebhook.objects.create(
                destino=entrega.destino, evento=entrega.evento, event_id=entrega.event_id,
                evento_saliente=entrega.evento_saliente,
            )

    def test_destino_creado_despues_del_evento_no_lo_recibe(self, mock_encolar):
        evento = self._registrar_sin_despachar()
        EventoSaliente.objects.filter(pk=evento.pk).update(creado=timezone.now() - timedelta(minutes=5))
        WebhookDestino.objects.filter(pk=self.destino.pk).update(creado=timezone.now() - timedelta(days=1))
        WebhookDestino.objects.create(owner=self.admin, url='https://otro.example.com/hook')
        with self.captureOnCommitCallbacks(execute=True):
            despachar_evento(evento.pk)
        self.assertEqual(list(EntregaWebhook.objects.values_list('destino', flat=True)), [self.destino.pk])

    def test_fallo_al_despachar_deja_el_evento_pendiente_con_el_error(self, mock_encolar):
        with patch('integraciones.salientes.construir_datos', side_effect=RuntimeError('boom')), \
                patch('integraciones.salientes.avisar') as aviso, \
                self.assertLogs('integraciones.salientes', level='ERROR'):
            self._completar()
        # Un fallo suelto lo reintenta el barrido: no es una alerta
        aviso.assert_not_called()
        self.inspeccion.refresh_from_db()
        self.assertEqual(self.inspeccion.estado, Inspeccion.Estado.COMPLETADA)
        evento = EventoSaliente.objects.get()
        self.assertEqual(evento.estado, EventoSaliente.Estado.PENDIENTE)
        self.assertIsNone(evento.datos)
        self.assertEqual(evento.intentos, 1)
        self.assertIn('RuntimeError', evento.error)
        self.assertEqual(EntregaWebhook.objects.count(), 0)
        # Al reintentar, sin el fallo, se reconstruyen los datos y se entrega
        with self.captureOnCommitCallbacks(execute=True):
            despachar_evento(evento.pk)
        self.assertEqual(EntregaWebhook.objects.get().payload['data']['inspeccion_id'], self.inspeccion.pk)

    def test_tras_max_intentos_el_evento_se_descarta(self, mock_encolar):
        evento = self._registrar_sin_despachar()
        EventoSaliente.objects.filter(pk=evento.pk).update(intentos=MAX_INTENTOS_DESPACHO - 1)
        with patch('integraciones.salientes._destinos_suscritos', side_effect=RuntimeError('boom')), \
                patch('integraciones.salientes.avisar') as aviso, \
                self.assertLogs('integraciones.salientes', level='ERROR'):
            despachar_evento(evento.pk)
        evento.refresh_from_db()
        self.assertEqual(evento.estado, EventoSaliente.Estado.DESCARTADO)
        # Llega a Sentry (el log no se envía): mensaje fijo, solo el id y los intentos
        aviso.assert_called_once_with(
            'Webhook saliente descartado tras agotar los intentos de despacho',
            evento_id=evento.pk, intentos=MAX_INTENTOS_DESPACHO,
        )

    def test_sin_destinos_suscritos_no_se_escribe_en_el_outbox(self, mock_encolar):
        self.destino.eventos = ['pdf.listo']
        self.destino.save()
        self._completar()
        self.assertEqual(EventoSaliente.objects.count(), 0)

    def test_inspeccion_borrada_antes_de_despachar_se_descarta(self, mock_encolar):
        evento = self._registrar_sin_despachar()
        self.inspeccion.delete()
        despachar_evento(evento.pk)
        evento.refresh_from_db()
        self.assertEqual(evento.estado, EventoSaliente.Estado.DESCARTADO)
        self.assertEqual(EntregaWebhook.objects.count(), 0)

    def test_fecha_es_la_del_despacho_y_ocurrido_la_del_evento(self, mock_encolar):
        evento = self._registrar_sin_despachar()
        hace_una_hora = timezone.now() - timedelta(hours=1)
        EventoSaliente.objects.filter(pk=evento.pk).update(creado=hace_una_hora)
        WebhookDestino.objects.filter(pk=self.destino.pk).update(creado=timezone.now() - timedelta(days=1))
        with self.captureOnCommitCallbacks(execute=True):
            despachar_evento(evento.pk)
        payload = EntregaWebhook.objects.get().payload
        from datetime import datetime
        self.assertEqual(datetime.fromisoformat(payload['ocurrido']), hace_una_hora)
        self.assertGreater(datetime.fromisoformat(payload['fecha']), hace_una_hora + timedelta(minutes=59))

    def test_el_enlace_del_pdf_se_firma_al_despachar(self, mock_encolar):
        self.destino.eventos = ['pdf.listo']
        self.destino.save()
        from .salientes import emitir_evento
        with self.captureOnCommitCallbacks(execute=False):
            emitir_evento('pdf.listo', self.inspeccion)
        evento = EventoSaliente.objects.get()
        self.assertNotIn('pdf_url', evento.datos)
        with self.captureOnCommitCallbacks(execute=True):
            despachar_evento(evento.pk)
        self.assertIn('/api/v1/informes/', EntregaWebhook.objects.get().payload['data']['pdf_url'])

    def test_si_no_se_puede_anotar_el_fallo_despachar_no_lanza(self, mock_encolar):
        evento = self._registrar_sin_despachar()
        with patch('integraciones.salientes._destinos_suscritos', side_effect=RuntimeError('boom')), \
                patch('integraciones.salientes._fallo_despacho', side_effect=RuntimeError('bd caída')), \
                self.assertLogs('integraciones.salientes', level='ERROR') as logs:
            self.assertEqual(despachar_evento(evento.pk), [])
        self.assertTrue(any('anotar el fallo' in m for m in logs.output))

    def test_un_fallo_anotado_tarde_no_toca_un_evento_ya_despachado_por_otro(self, mock_encolar):
        # Este despacho falla y, entre su rollback y la anotación del fallo, otro proceso
        # (el barrido) despacha el mismo evento: el fallo no debe sumar intento ni descartarlo
        from . import salientes
        evento = self._registrar_sin_despachar()
        EventoSaliente.objects.filter(pk=evento.pk).update(intentos=MAX_INTENTOS_DESPACHO - 1)
        anotar_fallo = salientes._fallo_despacho
        destinos = salientes._destinos_suscritos

        def otro_despacha_antes(evento_id, exc):
            with patch('integraciones.salientes._destinos_suscritos', side_effect=destinos), \
                    self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(len(despachar_evento(evento_id)), 1)
            anotar_fallo(evento_id, exc)
        with patch('integraciones.salientes._destinos_suscritos', side_effect=RuntimeError('boom')), \
                patch('integraciones.salientes._fallo_despacho', side_effect=otro_despacha_antes), \
                self.assertLogs('integraciones.salientes', level='ERROR'):
            self.assertEqual(despachar_evento(evento.pk), [])
        evento.refresh_from_db()
        self.assertEqual(
            (evento.estado, evento.intentos, evento.error), (EventoSaliente.Estado.DESPACHADO, MAX_INTENTOS_DESPACHO - 1, ''),
        )
        self.assertEqual(EntregaWebhook.objects.get().evento_saliente_id, evento.pk)

    def test_datos_no_serializables_se_guardan_como_null(self, mock_encolar):
        with patch('integraciones.salientes.construir_datos', return_value={'x': object()}), \
                self.assertLogs('integraciones.salientes', level='ERROR'):
            evento = self._registrar_sin_despachar()
        self.assertIsNone(evento.datos)


@patch('integraciones.tasks.entregar_webhook.apply_async')
class CompletarAtomicoTest(APITransactionTestCase):
    """Sin la transacción de TestCase: el UPDATE de la inspección y el INSERT del
    outbox deben ir juntos, o un proceso que muera entre ambos pierde el evento."""

    def test_completar_via_api_es_atomico_con_el_outbox(self, mock_encolar):
        from django.db import connection
        admin = User.objects.create_user(username='admin_tx', password='x', role=User.Role.ADMIN)
        operario = User.objects.create_user(username='op_tx', password='x', role=User.Role.OPERARIO)
        prop = Propiedad.objects.create(owner=admin, nombre='P', direccion='C')
        WebhookDestino.objects.create(owner=admin, url='https://pms.example.com/hook')
        inspeccion = Inspeccion.objects.create(propiedad=prop, operario=operario)
        anidado = []
        original = EventoSaliente.objects.create

        def crear(**campos):
            # Con una transacción exterior, el atomic() de _emitir es un savepoint
            anidado.append(bool(connection.savepoint_ids))
            return original(**campos)
        self.client.force_authenticate(user=operario)
        with patch.object(EventoSaliente.objects, 'create', side_effect=crear), \
                patch('inspecciones.signals._encolar'):
            resp = self.client.patch(f'/api/v1/inspecciones/{inspeccion.pk}/', {'estado': 'COMPLETADA'}, format='json')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(anidado, [True])


@patch('integraciones.tasks.entregar_webhook.apply_async')
class BarridoOutboxTest(BaseSalientesTest):
    """La tarea periódica despacha lo que quedó PENDIENTE (proceso muerto, fallo al
    repartir) y descarta lo que lleva demasiado tiempo esperando."""

    def setUp(self):
        super().setUp()
        WebhookDestino.objects.filter(pk=self.destino.pk).update(creado=timezone.now() - timedelta(days=10))

    def _pendiente(self, hace):
        evento = EventoSaliente.objects.create(
            owner=self.admin, tipo='inspeccion.completada', inspeccion=self.inspeccion, datos={'inspeccion_id': 1},
        )
        EventoSaliente.objects.filter(pk=evento.pk).update(creado=timezone.now() - hace)
        return evento

    def test_destino_borrado_durante_el_despacho_no_afecta_a_los_demas(self, mock_encolar):
        from . import salientes
        otro = WebhookDestino.objects.create(owner=self.admin, url='https://otro.example.com/hook')
        WebhookDestino.objects.filter(pk=otro.pk).update(creado=timezone.now() - timedelta(days=10))
        evento = self._pendiente(timedelta(minutes=10))
        original = salientes._destinos_suscritos

        def leer_y_borrar(*args, **kwargs):
            # El administrador borra el destino justo después de que el despacho lo lea
            destinos = original(*args, **kwargs)
            WebhookDestino.objects.filter(pk=self.destino.pk).delete()
            return destinos
        with patch('integraciones.salientes._destinos_suscritos', leer_y_borrar), \
                self.assertNoLogs('integraciones.salientes', level='ERROR'), \
                self.captureOnCommitCallbacks(execute=True):
            entregas = salientes.despachar_evento(evento.pk)

        self.assertEqual([(e.destino_id, e.secuencia) for e in entregas], [(otro.pk, 1)])
        self.assertEqual(EntregaWebhook.objects.count(), 1)
        mock_encolar.assert_called_once()
        evento.refresh_from_db()
        self.assertEqual((evento.estado, evento.intentos, evento.error),
                         ('DESPACHADO', 0, '1 destino borrado durante el despacho: se omitió.'))

    def test_despacha_los_pendientes_pasada_la_gracia(self, mock_encolar):
        from .salientes import despachar_pendientes
        evento = self._pendiente(timedelta(minutes=10))
        with self.captureOnCommitCallbacks(execute=True):
            despachar_pendientes()
        evento.refresh_from_db()
        self.assertEqual(evento.estado, EventoSaliente.Estado.DESPACHADO)
        self.assertEqual(EntregaWebhook.objects.get().evento_saliente, evento)
        mock_encolar.assert_called_once()

    def test_no_toca_los_recientes(self, mock_encolar):
        # El despacho en línea aún puede estar en curso
        from .salientes import despachar_pendientes
        evento = self._pendiente(timedelta(seconds=5))
        with patch('integraciones.salientes.avisar') as aviso:
            despachar_pendientes()
        evento.refresh_from_db()
        self.assertEqual(evento.estado, EventoSaliente.Estado.PENDIENTE)
        aviso.assert_not_called()

    def test_descarta_los_que_pasan_de_la_ventana_sin_entregarlos(self, mock_encolar):
        from .salientes import despachar_pendientes
        evento = self._pendiente(timedelta(days=3))
        self._pendiente(timedelta(days=4))
        with patch('integraciones.salientes.avisar') as aviso, \
                self.assertLogs('integraciones.salientes', level='ERROR'):
            despachar_pendientes()
        evento.refresh_from_db()
        self.assertEqual(evento.estado, EventoSaliente.Estado.DESCARTADO)
        self.assertIn('ventana', evento.error)
        # Un solo aviso por barrido, con el recuento por tipo
        aviso.assert_called_once_with(
            'Webhooks salientes descartados sin entregar: fuera de la ventana de despacho',
            eventos=2, por_tipo={'inspeccion.completada': 2},
        )
        self.assertEqual(EntregaWebhook.objects.count(), 0)

    def test_tarea_periodica_registrada(self, mock_encolar):
        from django.conf import settings
        from .tasks import despachar_eventos_salientes
        tareas = {c['task'] for c in settings.CELERY_BEAT_SCHEDULE.values()}
        self.assertIn('integraciones.tasks.despachar_eventos_salientes', tareas)
        self._pendiente(timedelta(minutes=10))
        self.assertEqual(despachar_eventos_salientes.apply().get(), {'despachados': 1, 'descartados': 0})

    def test_la_purga_borra_el_outbox_cerrado_antiguo_y_conserva_el_pendiente(self, mock_encolar):
        from .salientes import RETENCION_DIAS, purgar_entregas_antiguas
        pendiente_antiguo = self._pendiente(timedelta(days=RETENCION_DIAS + 1))
        cerrado_antiguo = self._pendiente(timedelta(days=RETENCION_DIAS + 1))
        EventoSaliente.objects.filter(pk=cerrado_antiguo.pk).update(estado=EventoSaliente.Estado.DESPACHADO)
        cerrado_reciente = self._pendiente(timedelta(days=1))
        EventoSaliente.objects.filter(pk=cerrado_reciente.pk).update(estado=EventoSaliente.Estado.DESCARTADO)
        purgar_entregas_antiguas()
        self.assertEqual(
            set(EventoSaliente.objects.values_list('pk', flat=True)), {pendiente_antiguo.pk, cerrado_reciente.pk},
        )

    def test_mezcla_de_caducados_y_pendientes_en_un_barrido(self, mock_encolar):
        from .salientes import despachar_pendientes
        self._pendiente(timedelta(days=3))
        self._pendiente(timedelta(minutes=10))
        with self.assertLogs('integraciones.salientes', level='ERROR') as logs, \
                self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(despachar_pendientes(), {'despachados': 1, 'descartados': 1})
        self.assertIn('inspeccion.completada', logs.output[0])

    def test_sin_tiempo_corta_el_barrido_sin_contarlo_como_fallo(self, mock_encolar):
        from .salientes import despachar_pendientes
        evento = self._pendiente(timedelta(minutes=10))
        with patch('integraciones.salientes._destinos_suscritos', side_effect=SoftTimeLimitExceeded()), \
                self.assertLogs('integraciones.salientes', level='WARNING'):
            despachar_pendientes()
        evento.refresh_from_db()
        self.assertEqual((evento.estado, evento.intentos), (EventoSaliente.Estado.PENDIENTE, 0))


@patch('integraciones.tasks.entregar_webhook.apply_async')
class SecuenciaTest(BaseSalientesTest):
    """Cada destino numera sus entregas: el PMS detecta huecos (eventos que no le llegaron)."""

    def _emitir(self, tipo='inspeccion.completada'):
        from .salientes import emitir_evento
        with self.captureOnCommitCallbacks(execute=True):
            emitir_evento(tipo, self.inspeccion)

    def test_secuencia_consecutiva_por_destino(self, mock_encolar):
        for _ in range(3):
            self._emitir()
        entregas = EntregaWebhook.objects.order_by('pk')
        self.assertEqual([e.secuencia for e in entregas], [1, 2, 3])
        self.assertEqual([e.payload['secuencia'] for e in entregas], [1, 2, 3])
        self.destino.refresh_from_db()
        self.assertEqual(self.destino.ultima_secuencia, 3)

    def test_cada_destino_tiene_su_secuencia_y_comparten_event_id(self, mock_encolar):
        self._emitir()
        otro = WebhookDestino.objects.create(owner=self.admin, url='https://b.example.com/hook')
        self._emitir()
        self.assertEqual(
            list(EntregaWebhook.objects.filter(destino=self.destino).values_list('secuencia', flat=True)), [1, 2],
        )
        segunda = list(EntregaWebhook.objects.filter(event_id=EntregaWebhook.objects.get(destino=otro).event_id))
        self.assertEqual(sorted(e.secuencia for e in segunda), [1, 2])

    def test_si_el_despacho_falla_no_se_consume_numero(self, mock_encolar):
        otro = WebhookDestino.objects.create(owner=self.admin, url='https://b.example.com/hook')
        original = EntregaWebhook.objects.create

        def falla_en_el_segundo(**campos):
            if campos['destino'] == otro:
                raise RuntimeError('boom')
            return original(**campos)
        with patch.object(EntregaWebhook.objects, 'create', side_effect=falla_en_el_segundo), \
                self.assertLogs('integraciones.salientes', level='ERROR'):
            self._emitir()
        self.assertFalse(EntregaWebhook.objects.exists())
        self.assertEqual(
            list(WebhookDestino.objects.order_by('pk').values_list('ultima_secuencia', flat=True)), [0, 0],
        )

    def test_si_la_secuencia_retrocede_salta_hacia_delante_y_avisa(self, mock_encolar):
        # SQL a mano o una restauración parcial: el siguiente número ya lo tiene una entrega
        otro = WebhookDestino.objects.create(owner=self.admin, url='https://b.example.com/hook')
        for _ in range(3):
            self._emitir()
        WebhookDestino.objects.filter(pk=self.destino.pk).update(ultima_secuencia=1)
        with patch('integraciones.salientes.avisar') as aviso, \
                self.assertLogs('integraciones.salientes', level='WARNING'):
            self._emitir()
        evento = EventoSaliente.objects.latest('pk')
        self.assertEqual((evento.estado, evento.intentos, evento.error), ('DESPACHADO', 0, ''))
        # Los dos destinos reciben el evento con la secuencia que esperan
        self.assertEqual(
            dict(EntregaWebhook.objects.filter(evento_saliente=evento).values_list('destino_id', 'secuencia')),
            {self.destino.pk: 4, otro.pk: 4},
        )
        self.assertEqual(
            list(WebhookDestino.objects.filter(pk__in=[self.destino.pk, otro.pk]).order_by('pk')
                 .values_list('ultima_secuencia', flat=True)), [4, 4],
        )
        aviso.assert_called_once_with(
            'Webhook saliente: la secuencia de un destino retrocedió y se saltó hacia delante',
            evento_id=evento.pk, destino_id=self.destino.pk,
        )
        # El siguiente sigue la secuencia sin más avisos
        with patch('integraciones.salientes.avisar') as aviso:
            self._emitir()
        self.assertEqual(EntregaWebhook.objects.filter(destino=self.destino).latest('pk').secuencia, 5)
        aviso.assert_not_called()

    def test_un_fallo_que_no_es_de_secuencia_no_avisa_de_retroceso(self, mock_encolar):
        with patch('integraciones.salientes._siguiente_secuencia', side_effect=RuntimeError('boom')), \
                patch('integraciones.salientes.avisar') as aviso, \
                self.assertLogs('integraciones.salientes', level='ERROR'):
            self._emitir()
        self.assertEqual(EventoSaliente.objects.get().error, 'Error al despachar: RuntimeError')
        aviso.assert_not_called()

    def test_los_destinos_omitidos_quedan_anotados_en_el_evento(self, mock_encolar):
        from . import salientes
        otro = WebhookDestino.objects.create(owner=self.admin, url='https://b.example.com/hook')
        tercero = WebhookDestino.objects.create(owner=self.admin, url='https://c.example.com/hook')
        original = salientes._siguiente_secuencia
        # Borrados después de leer la lista de destinos (ver tests_concurrencia)
        borrados = {otro.pk, tercero.pk}
        with patch('integraciones.salientes._siguiente_secuencia',
                   side_effect=lambda pk: None if pk in borrados else original(pk)):
            self._emitir()
        evento = EventoSaliente.objects.get()
        self.assertEqual(evento.estado, EventoSaliente.Estado.DESPACHADO)
        self.assertEqual(evento.error, '2 destinos borrados durante el despacho: se omitieron.')
        borrados = {otro.pk}
        with patch('integraciones.salientes._siguiente_secuencia',
                   side_effect=lambda pk: None if pk in borrados else original(pk)):
            self._emitir()
        self.assertEqual(EventoSaliente.objects.latest('pk').error,
                         '1 destino borrado durante el despacho: se omitió.')
        self._emitir()
        self.assertEqual(EventoSaliente.objects.latest('pk').error, '')

    def test_destino_inactivo_o_sin_suscripcion_no_consume_numero(self, mock_encolar):
        inactivo = WebhookDestino.objects.create(owner=self.admin, url='https://b.example.com', activo=False)
        solo_pdf = WebhookDestino.objects.create(owner=self.admin, url='https://c.example.com', eventos=['pdf.listo'])
        self._emitir()
        for destino in (inactivo, solo_pdf):
            destino.refresh_from_db()
            self.assertEqual(destino.ultima_secuencia, 0)

    def test_la_api_de_entregas_muestra_la_secuencia(self, mock_encolar):
        self._emitir()
        self.client.force_authenticate(user=self.admin)
        resp = self.client.get(ENTREGAS_URL)
        self.assertEqual(resp.data[0]['secuencia'], 1)

    def test_guardar_un_destino_leido_antes_no_hace_retroceder_la_secuencia(self, mock_encolar):
        # PATCH de la API o admin con la instancia leída antes de un despacho
        obsoleto = WebhookDestino.objects.get(pk=self.destino.pk)
        self._emitir()
        obsoleto.nombre = 'Renombrado'
        obsoleto.save()
        self.destino.refresh_from_db()
        self.assertEqual((self.destino.nombre, self.destino.ultima_secuencia), ('Renombrado', 1))
        self._emitir()
        self.assertEqual(EntregaWebhook.objects.order_by('-pk').first().secuencia, 2)

    def test_la_bd_rechaza_una_secuencia_repetida_en_el_mismo_destino(self, mock_encolar):
        from django.db import IntegrityError, transaction
        self._emitir()
        entrega = EntregaWebhook.objects.get()
        with self.assertRaises(IntegrityError), transaction.atomic():
            EntregaWebhook.objects.create(
                destino=entrega.destino, evento=entrega.evento, event_id=uuid4(), secuencia=entrega.secuencia,
            )
        # El mismo número en otro destino sí vale: cada destino lleva su cuenta
        otro = WebhookDestino.objects.create(owner=self.admin, url='https://b.example.com/hook')
        EntregaWebhook.objects.create(destino=otro, evento=entrega.evento, event_id=uuid4(), secuencia=1)

    def test_las_entregas_sin_secuencia_anteriores_no_chocan(self, mock_encolar):
        # Las entregas anteriores a la 0004 tienen secuencia NULL: puede haber muchas por destino
        for _ in range(2):
            EntregaWebhook.objects.create(destino=self.destino, evento='inspeccion.completada', event_id=uuid4())
        self.assertEqual(EntregaWebhook.objects.filter(destino=self.destino, secuencia__isnull=True).count(), 2)


@patch('integraciones.tasks.entregar_webhook.apply_async')
class ReaperturaTest(BaseSalientesTest):
    """inspeccion.reabierta: el PMS sabe que la raíz que guardó ya no es la vigente."""

    def _sellar(self):
        from inspecciones.services.manifiesto import sellar_manifiesto
        datos = {'token': b'tst', 'url': 'https://tsa.example/tsr', 'cualificada': False,
                 'verificado': True, 'timestamp': timezone.now()}
        with patch('inspecciones.services.manifiesto.solicitar_sello_tiempo', return_value=datos), \
                self.captureOnCommitCallbacks(execute=True):
            self.assertTrue(sellar_manifiesto(self.inspeccion.pk))

    def _reabrir(self, ejecutar=True):
        self.inspeccion.refresh_from_db()
        self.inspeccion.estado = Inspeccion.Estado.EN_PROGRESO
        with self.captureOnCommitCallbacks(execute=ejecutar):
            self.inspeccion.save()

    def _reapertura(self):
        return EntregaWebhook.objects.get(evento='inspeccion.reabierta').payload['data']

    def test_reabrir_sellada_avisa_con_la_raiz_y_el_sello(self, mock_encolar):
        self._completar()
        self._sellar()
        self.inspeccion.refresh_from_db()
        raiz, sello = self.inspeccion.manifiesto_raiz, self.inspeccion.manifiesto_tsa_timestamp
        self._reabrir()
        datos = self._reapertura()
        self.assertEqual(datos['reapertura'], {'raiz': raiz, 'sellada': True, 'tsa_timestamp': sello.isoformat()})
        self.assertEqual(datos['estado'], Inspeccion.Estado.EN_PROGRESO)
        self.assertNotIn('manifiesto', datos)
        self.assertEqual(EventoSaliente.objects.get(tipo='inspeccion.reabierta').estado,
                         EventoSaliente.Estado.DESPACHADO)

    def test_reabrir_sin_sello_tambien_avisa(self, mock_encolar):
        self._completar()
        self.inspeccion.refresh_from_db()
        raiz = self.inspeccion.manifiesto_raiz
        self._reabrir()
        self.assertEqual(self._reapertura()['reapertura'], {'raiz': raiz, 'sellada': False, 'tsa_timestamp': None})

    def test_sin_raiz_no_avisa(self, mock_encolar):
        self.inspeccion.estado = Inspeccion.Estado.EN_PROGRESO
        self.inspeccion.save()
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(estado=Inspeccion.Estado.COMPLETADA)
        self._reabrir()
        self.assertFalse(EventoSaliente.objects.filter(tipo='inspeccion.reabierta').exists())

    def test_respeta_la_suscripcion(self, mock_encolar):
        self.destino.eventos = ['inspeccion.completada']
        self.destino.save()
        self._completar()
        self._reabrir()
        self.assertFalse(EventoSaliente.objects.filter(tipo='inspeccion.reabierta').exists())
        self.assertFalse(EntregaWebhook.objects.filter(evento='inspeccion.reabierta').exists())

    def test_si_el_worker_muere_el_evento_conserva_la_reapertura(self, mock_encolar):
        self._completar()
        self.inspeccion.refresh_from_db()
        raiz = self.inspeccion.manifiesto_raiz
        self._reabrir(ejecutar=False)
        evento = EventoSaliente.objects.get(tipo='inspeccion.reabierta')
        self.assertEqual(evento.estado, EventoSaliente.Estado.PENDIENTE)
        self.assertEqual(evento.datos['reapertura']['raiz'], raiz)

    def test_si_fallan_los_datos_se_guarda_la_reapertura_y_se_completa_al_despachar(self, mock_encolar):
        from . import salientes
        self._completar()
        self.inspeccion.refresh_from_db()
        raiz = self.inspeccion.manifiesto_raiz
        original = salientes.construir_datos
        llamadas = []

        def falla_la_primera(*args, **kwargs):
            llamadas.append(1)
            if len(llamadas) == 1:
                raise RuntimeError('boom')
            return original(*args, **kwargs)
        with patch('integraciones.salientes.construir_datos', side_effect=falla_la_primera), \
                self.assertLogs('integraciones.salientes', level='ERROR'):
            self._reabrir(ejecutar=False)
        evento = EventoSaliente.objects.get(tipo='inspeccion.reabierta')
        self.assertEqual(set(evento.datos), {'_extra'})
        self.assertEqual(evento.datos['_extra']['reapertura']['raiz'], raiz)
        with self.captureOnCommitCallbacks(execute=True):
            salientes.despachar_evento(evento.pk)
        datos = self._reapertura()
        self.assertNotIn('_extra', datos)
        self.assertEqual(datos['reapertura']['raiz'], raiz)
        self.assertEqual(datos['inspeccion_id'], self.inspeccion.pk)

    def test_si_se_deshace_la_reapertura_no_queda_aviso(self, mock_encolar):
        from django.db import transaction
        self._completar()
        mock_encolar.reset_mock()
        with self.assertRaises(RuntimeError), transaction.atomic():
            self._reabrir(ejecutar=False)
            self.assertTrue(EventoSaliente.objects.filter(tipo='inspeccion.reabierta').exists())
            raise RuntimeError('rollback')
        self.assertFalse(EventoSaliente.objects.filter(tipo='inspeccion.reabierta').exists())
        self.assertFalse(EntregaWebhook.objects.filter(evento='inspeccion.reabierta').exists())
        mock_encolar.assert_not_called()

    def test_reabrir_y_recompletar_sale_en_orden(self, mock_encolar):
        self._completar()
        self._reabrir()
        self._completar()
        entregas = EntregaWebhook.objects.order_by('secuencia')
        self.assertEqual(
            [(e.secuencia, e.evento) for e in entregas],
            [(1, 'inspeccion.completada'), (2, 'inspeccion.reabierta'), (3, 'inspeccion.completada')],
        )

    def test_despacho_tardio_no_mezcla_el_manifiesto_de_una_recompletacion(self, mock_encolar):
        from . import salientes
        self._completar()
        self.inspeccion.refresh_from_db()
        raiz = self.inspeccion.manifiesto_raiz
        with patch('integraciones.salientes.construir_datos', side_effect=RuntimeError('boom')), \
                self.assertLogs('integraciones.salientes', level='ERROR'):
            self._reabrir(ejecutar=False)
        evento = EventoSaliente.objects.get(tipo='inspeccion.reabierta')
        # Se vuelve a completar (con otra evidencia: otra raíz) antes de que el barrido lo despache
        self.inspeccion.refresh_from_db()
        self.inspeccion.estado = Inspeccion.Estado.COMPLETADA
        with self.captureOnCommitCallbacks(execute=False):
            self.inspeccion.save()
        with self.captureOnCommitCallbacks(execute=True):
            salientes.despachar_evento(evento.pk)
        datos = self._reapertura()
        self.assertEqual(datos['reapertura']['raiz'], raiz)
        self.assertNotIn('manifiesto', datos)

    def test_extra_no_pisa_la_base(self, mock_encolar):
        from .salientes import registrar_evento
        with self.captureOnCommitCallbacks(execute=True):
            registrar_evento('inspeccion.reabierta', self.inspeccion, extra={'inspeccion_id': 0, 'reapertura': {}})
        datos = self._reapertura()
        self.assertEqual((datos['inspeccion_id'], datos['reapertura']), (self.inspeccion.pk, {}))


class MigracionSuscribirReabiertaTest(BaseIntegracionTest):
    def test_suscribe_a_los_destinos_que_guardan_la_raiz(self):
        from importlib import import_module

        from django.apps import apps
        migracion = import_module('integraciones.migrations.0005_suscribir_inspeccion_reabierta')
        crear = WebhookDestino.objects.create
        completada = crear(owner=self.admin, url='https://a.example.com', eventos=['inspeccion.completada'])
        sellado = crear(owner=self.admin, url='https://b.example.com', eventos=['pdf.listo', 'manifiesto.sellado'])
        solo_pdf = crear(owner=self.admin, url='https://c.example.com', eventos=['pdf.listo'])
        ya = crear(owner=self.admin, url='https://d.example.com', eventos=['inspeccion.reabierta'])
        WebhookDestino.objects.filter(pk=completada.pk).update(ultima_secuencia=7)
        migracion.suscribir_reabierta(apps, None)
        eventos = dict(WebhookDestino.objects.values_list('pk', 'eventos'))
        self.assertEqual(eventos[completada.pk], ['inspeccion.completada', 'inspeccion.reabierta'])
        self.assertEqual(eventos[sellado.pk], ['pdf.listo', 'manifiesto.sellado', 'inspeccion.reabierta'])
        self.assertEqual(eventos[solo_pdf.pk], ['pdf.listo'])
        self.assertEqual(eventos[ya.pk], ['inspeccion.reabierta'])
        completada.refresh_from_db()
        self.assertEqual(completada.ultima_secuencia, 7)


@patch('integraciones.tasks.entregar_webhook.apply_async')
class RaizAnteriorTest(BaseSalientesTest):
    """El bloque manifiesto dice qué raíz sellada sustituye la vigente."""

    _sellar = ReaperturaTest._sellar
    _reabrir = ReaperturaTest._reabrir

    def _manifiesto(self, evento='inspeccion.completada'):
        return EntregaWebhook.objects.filter(evento=evento).order_by('-pk').first().payload['data']['manifiesto']

    def test_primera_vez_sin_raiz_anterior(self, mock_encolar):
        self._completar()
        self.assertIsNone(self._manifiesto()['raiz_anterior'])

    def test_tras_reabrir_lleva_la_raiz_sellada_archivada(self, mock_encolar):
        self._completar()
        self._sellar()
        self.inspeccion.refresh_from_db()
        sellada = self.inspeccion.manifiesto_raiz
        self._reabrir()
        # Como una petición nueva: la instancia de la reapertura no tiene lo que archivó el UPDATE
        self.inspeccion.refresh_from_db()
        self._completar()
        self.assertEqual(self._manifiesto()['raiz_anterior'], sellada)

    def test_archivo_corrupto_no_tumba_el_webhook(self, mock_encolar):
        for corrupto in (['no', 'dict'], [{'raiz': {'x': 1}}], [{'sin': 'raiz'}], [{'raiz': '<script>'}]):
            with self.subTest(corrupto=corrupto):
                EntregaWebhook.objects.all().delete()
                Inspeccion.objects.filter(pk=self.inspeccion.pk).update(
                    estado=Inspeccion.Estado.EN_PROGRESO, manifiestos_anteriores=corrupto,
                    manifiesto=None, manifiesto_raiz=None,
                )
                self.inspeccion.refresh_from_db()
                with self.assertLogs('integraciones.salientes', level='WARNING'):
                    self._completar()
                self.assertIsNone(self._manifiesto()['raiz_anterior'])

    def test_con_varias_reaperturas_toma_la_ultima(self, mock_encolar):
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(
            manifiestos_anteriores=[{'raiz': 'aa' * 32}, {'raiz': 'bb' * 32}],
        )
        self.inspeccion.refresh_from_db()
        self._completar()
        self.assertEqual(self._manifiesto()['raiz_anterior'], 'bb' * 32)


class BorradoOcupadoApiTest(APITransactionTestCase):
    """Si un despacho tiene bloqueado lo que se borra más allá del tope, 503 con Retry-After
    y no se borra nada: el cliente reintenta (la espera real se prueba en tests_concurrencia).
    Transaccional: DRF marca la transacción para deshacerla y aquí se comprueba que se deshizo."""

    def setUp(self):
        cache.clear()  # el throttle guarda contadores en caché
        self.admin = User.objects.create_user(username='admin1', password='Pass1234!', role=User.Role.ADMIN)
        self.prop = Propiedad.objects.create(owner=self.admin, nombre='Piso Centro', direccion='Calle 1')
        self.client.force_authenticate(user=self.admin)
        parche = patch('integraciones.signals._bloquear_con_tope', side_effect=BorradoOcupado(5))
        parche.start()
        self.addCleanup(parche.stop)

    def _assert_ocupado(self, resp):
        self.assertEqual(resp.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertEqual(resp['Retry-After'], '5')
        self.assertEqual(resp.data['detail'].code, 'borrado_ocupado')

    def test_borrar_un_destino(self):
        destino = WebhookDestino.objects.create(owner=self.admin, url='https://a.example.com/hook')
        self._assert_ocupado(self.client.delete(f'{DESTINOS_URL}{destino.pk}/'))
        self.assertTrue(WebhookDestino.objects.filter(pk=destino.pk).exists())

    def test_borrar_una_inspeccion(self):
        inspeccion = Inspeccion.objects.create(propiedad=self.prop)
        self._assert_ocupado(self.client.delete(f'/api/v1/inspecciones/{inspeccion.pk}/'))
        self.assertTrue(Inspeccion.objects.filter(pk=inspeccion.pk).exists())


class EsperaBorradoTest(TestCase):
    def test_valores_raros_se_limitan_con_aviso(self):
        self.assertEqual(_espera_borrado('5'), 5.0)
        self.assertEqual(_espera_borrado('0.5'), 0.5)
        for valor, esperado in (('0', 0.1), ('-3', 0.1), ('600', 20.0), ('nan', 5.0), ('inf', 20.0), ('cinco', 5.0)):
            with self.subTest(valor=valor), self.assertLogs('integraciones.signals', level='WARNING'):
                self.assertEqual(_espera_borrado(valor), esperado)

