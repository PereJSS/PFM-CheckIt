"""Backend en los dos modos de sesión (ADR-004, paso 2): el login abre además una sesión
de Django; la API acepta Bearer (JWT) o la cookie de sesión, y la sesión exige CSRF."""
from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient, APITestCase
from rest_framework_simplejwt.tokens import AccessToken

from integraciones.models import ApiKey
from propiedades.models import Propiedad
from .models import User

LOGIN = '/api/v1/auth/login/'
LOGOUT = '/api/v1/auth/logout/'
ME = '/api/v1/auth/me/'
PROPIEDADES = '/api/v1/propiedades/'
WEBHOOK = '/api/v1/webhooks/pms/'
NUEVA = {'nombre': 'P', 'direccion': 'C'}


class _Base(APITestCase):
    def setUp(self):
        cache.clear()  # contadores del throttling
        self.addCleanup(cache.clear)
        self.usuario = User.objects.create_user(username='adm', password='Pass1234!', role=User.Role.ADMIN)
        # Como un navegador: comprueba CSRF (el cliente de pruebas lo salta por defecto)
        self.client = APIClient(enforce_csrf_checks=True)

    def _login(self, username='adm', password='Pass1234!'):
        return self.client.post(LOGIN, {'username': username, 'password': password}, format='json')

    def _csrf(self):
        return self.client.cookies[settings.CSRF_COOKIE_NAME].value


class LoginAbreSesionTest(_Base):
    def test_el_login_devuelve_el_jwt_y_abre_la_sesion(self):
        resp = self._login()
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIn('access', resp.data)
        self.assertIn('refresh', resp.data)
        self.assertIn(settings.SESSION_COOKIE_NAME, resp.cookies)
        self.assertIn(settings.CSRF_COOKIE_NAME, resp.cookies)
        # La cookie de sesión no se puede leer desde JavaScript, y fuera de desarrollo
        # (los tests corren con DEBUG=False) ninguna de las dos viaja sin HTTPS
        self.assertTrue(resp.cookies[settings.SESSION_COOKIE_NAME]['httponly'])
        self.assertTrue(resp.cookies[settings.SESSION_COOKIE_NAME]['secure'])
        self.assertTrue(resp.cookies[settings.CSRF_COOKIE_NAME]['secure'])

    def test_la_sesion_identifica_al_usuario_sin_bearer(self):
        self._login()
        resp = self.client.get(ME)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data['id'], self.usuario.pk)

    def test_credenciales_incorrectas_no_abren_sesion(self):
        resp = self._login(password='mala')
        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertNotIn(settings.SESSION_COOKIE_NAME, resp.cookies)
        self.assertEqual(self.client.get(ME).status_code, status.HTTP_401_UNAUTHORIZED)

    def test_el_login_con_formulario_se_rechaza(self):
        # Login CSRF: un formulario de otra web no puede abrir aquí la sesión del atacante.
        # Un formulario no puede enviar JSON sin pasar por CORS
        for tipo, cuerpo in (
            ('application/x-www-form-urlencoded', 'username=adm&password=Pass1234%21'),
            ('multipart/form-data; boundary=x', '--x--'),
            ('text/plain', '{"username": "adm", "password": "Pass1234!"}'),
        ):
            with self.subTest(tipo):
                resp = self.client.post(LOGIN, cuerpo, content_type=tipo)
                self.assertEqual(resp.status_code, status.HTTP_415_UNSUPPORTED_MEDIA_TYPE)
                self.assertNotIn(settings.SESSION_COOKIE_NAME, resp.cookies)

    def test_un_usuario_inactivo_no_entra(self):
        self.usuario.is_active = False
        self.usuario.save(update_fields=['is_active'])
        resp = self._login()
        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertNotIn(settings.SESSION_COOKIE_NAME, resp.cookies)

    def test_el_login_de_otro_usuario_sustituye_la_sesion(self):
        User.objects.create_user(username='otro', password='Pass1234!', role=User.Role.ADMIN)
        self._login()
        self._login(username='otro')
        self.assertEqual(self.client.get(ME).data['username'], 'otro')


class CsrfConSesionTest(_Base):
    def test_escribir_con_sesion_sin_csrf_da_403(self):
        self._login()
        resp = self.client.post(PROPIEDADES, NUEVA, format='json')
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(Propiedad.objects.exists())

    def test_escribir_con_sesion_y_csrf_funciona(self):
        self._login()
        resp = self.client.post(PROPIEDADES, NUEVA, format='json', HTTP_X_CSRFTOKEN=self._csrf())
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)

    def test_leer_con_sesion_no_pide_csrf(self):
        self._login()
        self.assertEqual(self.client.get(PROPIEDADES).status_code, status.HTTP_200_OK)

    def test_bearer_no_pide_csrf(self):
        token = AccessToken.for_user(self.usuario)
        resp = self.client.post(PROPIEDADES, NUEVA, format='json', HTTP_AUTHORIZATION=f'Bearer {token}')
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)

    def test_bearer_gana_aunque_haya_sesion_sin_csrf(self):
        # Hoy el navegador usa Bearer: una cookie de sesión presente no debe pedirle CSRF
        self._login()
        token = AccessToken.for_user(self.usuario)
        resp = self.client.post(PROPIEDADES, NUEVA, format='json', HTTP_AUTHORIZATION=f'Bearer {token}')
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)

    def test_sin_credenciales_sigue_dando_401(self):
        self.assertEqual(self.client.get(PROPIEDADES).status_code, status.HTTP_401_UNAUTHORIZED)


class UsuarioDadoDeBajaTest(_Base):
    def test_desactivado_tras_el_login_la_sesion_deja_de_valer(self):
        self._login()
        self.usuario.is_active = False
        self.usuario.save(update_fields=['is_active'])
        self.assertEqual(self.client.get(ME).status_code, status.HTTP_401_UNAUTHORIZED)

    def test_desactivado_tras_el_login_el_bearer_deja_de_valer(self):
        token = AccessToken.for_user(self.usuario)
        self.usuario.is_active = False
        self.usuario.save(update_fields=['is_active'])
        resp = self.client.get(ME, HTTP_AUTHORIZATION=f'Bearer {token}')
        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_cambiar_la_contrasena_cierra_la_sesion(self):
        self._login()
        self.usuario.set_password('Otra5678!')
        self.usuario.save()
        self.assertEqual(self.client.get(ME).status_code, status.HTTP_401_UNAUTHORIZED)


class LogoutCierraSesionTest(_Base):
    def test_logout_con_refresh_cierra_tambien_la_sesion(self):
        refresh = self._login().data['refresh']
        resp = self.client.post(LOGOUT, {'refresh': refresh}, format='json')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.get(ME).status_code, status.HTTP_401_UNAUTHORIZED)

    def test_logout_solo_con_sesion_y_csrf(self):
        self._login()
        resp = self.client.post(LOGOUT, {}, format='json', HTTP_X_CSRFTOKEN=self._csrf())
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.get(ME).status_code, status.HTTP_401_UNAUTHORIZED)

    def test_logout_solo_con_sesion_sin_csrf_da_403_y_no_cierra(self):
        # Otra web no puede cerrar la sesión del usuario
        self._login()
        resp = self.client.post(LOGOUT, {}, format='json')
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.client.get(ME).status_code, status.HTTP_200_OK)

    def test_logout_sin_refresh_ni_sesion_sigue_dando_400(self):
        resp = self.client.post(LOGOUT, {}, format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_logout_con_un_cuerpo_que_no_es_un_objeto_da_400(self):
        for cuerpo in ('[]', 'null', '"x"', '3'):
            with self.subTest(cuerpo):
                resp = self.client.post(LOGOUT, cuerpo, content_type='application/json')
                self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_logout_con_refresh_no_valido_no_cierra_la_sesion(self):
        self._login()
        resp = self.client.post(LOGOUT, {'refresh': 'basura'}, format='json')
        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(self.client.get(ME).status_code, status.HTTP_200_OK)


@patch('integraciones.tasks.procesar_evento_pms.apply_async')
class ApiKeySinCambiosTest(_Base):
    def setUp(self):
        super().setUp()
        Propiedad.objects.create(owner=self.usuario, nombre='P', direccion='C', external_id='L-1')
        self.api_key, self.clave = ApiKey.generar(self.usuario, 'Guesty')

    def _evento(self):
        return {
            'event_id': 'evt_s1', 'event_type': 'reservation.checkout',
            'data': {'property_id': 'L-1', 'reservation_id': 'R-1'},
        }

    def test_la_api_key_sigue_entrando_en_el_webhook(self, _delay):
        resp = self.client.post(WEBHOOK, self._evento(), format='json', HTTP_AUTHORIZATION=f'Api-Key {self.clave}')
        self.assertEqual(resp.status_code, status.HTTP_202_ACCEPTED)

    def test_la_sesion_con_csrf_no_abre_el_webhook(self, _delay):
        self._login()
        resp = self.client.post(WEBHOOK, self._evento(), format='json', HTTP_X_CSRFTOKEN=self._csrf())
        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_la_api_key_sigue_sin_abrir_el_resto_de_la_api(self, _delay):
        resp = self.client.get(PROPIEDADES, HTTP_AUTHORIZATION=f'Api-Key {self.clave}')
        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)


class LimpiezaDeSesionesTest(_Base):
    def test_borra_las_sesiones_caducadas_y_deja_las_vigentes(self):
        from users.tasks import purgar_sesiones_caducadas
        self._login()
        vigente = Session.objects.get()
        Session.objects.create(
            session_key='caducada', session_data='', expire_date=timezone.now() - timedelta(seconds=1),
        )
        purgar_sesiones_caducadas()
        self.assertEqual(list(Session.objects.values_list('pk', flat=True)), [vigente.pk])

    def test_se_programa_una_vez_al_dia(self):
        tareas = {t['task']: t for t in settings.CELERY_BEAT_SCHEDULE.values()}
        self.assertEqual(tareas['users.tasks.purgar_sesiones_caducadas']['schedule'], 24 * 3600.0)

