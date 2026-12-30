"""Límite de intentos en el login del admin de Django (/admin/login/), que no pasa por DRF."""
import threading
import time
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings

from core.testing import limitar

from .models import User
from .throttles import LoginUsuarioThrottle, _LoginAdminIpThrottle
from .views import ThrottledTokenObtainPairView

LOGIN_ADMIN = '/admin/login/'
CLAVE = 'Pass1234!'


class LimiteLoginAdminTest(TestCase):
    def setUp(self):
        cache.clear()  # el throttle guarda contadores en caché
        self.addCleanup(cache.clear)
        User.objects.create_superuser(username='su', password=CLAVE)

    def _login(self, username='su', password='mala', **extra):
        return self.client.post(LOGIN_ADMIN, {'username': username, 'password': password}, **extra)

    def _login_api(self, username='su', **extra):
        return self.client.post(
            '/api/v1/auth/login/', {'username': username, 'password': 'mala'},
            content_type='application/json', **extra,
        )

    def test_por_encima_del_limite_por_ip_da_429_y_dice_cuanto_esperar(self):
        with limitar(auth_login='2/min', auth_usuario='100/min'):
            resps = [self._login(username=f'u{i}') for i in range(3)]
        self.assertEqual([r.status_code for r in resps], [200, 200, 429])
        self.assertGreater(int(resps[2]['Retry-After']), 0)
        self.assertContains(resps[2], 'Demasiados intentos', status_code=429)

    def test_bloqueado_no_entra_ni_con_la_clave_buena(self):
        # Si no, el atacante sabría que ha acertado aunque esté limitado
        with limitar(auth_login='2/min', auth_usuario='100/min'):
            self._login()
            self._login()
            resp = self._login(password=CLAVE)
        self.assertEqual(resp.status_code, 429)
        self.assertNotIn('_auth_user_id', self.client.session)

    @override_settings(REST_FRAMEWORK={**settings.REST_FRAMEWORK, 'NUM_PROXIES': 1})
    def test_rotar_la_ip_falsificada_no_elude_el_limite(self):
        with limitar(auth_login='2/min', auth_usuario='100/min'):
            codigos = [
                self._login(username=f'u{i}', HTTP_X_FORWARDED_FOR=f'9.9.9.{i}, 10.0.0.1').status_code
                for i in range(3)
            ]
        self.assertEqual(codigos, [200, 200, 429])

    def test_limite_por_usuario_aunque_cambie_la_ip(self):
        with limitar(auth_login='100/min', auth_usuario='2/min'):
            codigos = [
                self._login(username=nombre, HTTP_X_FORWARDED_FOR=f'1.1.1.{i}').status_code
                for i, nombre in enumerate(['su', 'SU', ' su '])
            ]
            otro = self._login(username='otro', HTTP_X_FORWARDED_FOR='1.1.1.9')
        self.assertEqual(codigos, [200, 200, 429])
        self.assertEqual(otro.status_code, 200)

    def test_escribir_el_usuario_con_otros_caracteres_no_elude_el_limite(self):
        # El formulario del admin normaliza a NFKC: «ｓｕ» (ancho completo) entra como «su»
        with limitar(auth_login='100/min', auth_usuario='100/min'):
            self.assertEqual(self._login(username='ｓｕ', password=CLAVE).status_code, 302)
        self.client.logout()
        cache.clear()
        with limitar(auth_login='100/min', auth_usuario='2/min'):
            codigos = [self._login(username=nombre).status_code for nombre in ('su', 'ｓｕ', 'ｓu')]
        self.assertEqual(codigos, [200, 200, 429])

    def test_comparte_los_contadores_con_el_login_de_la_api(self):
        # Con contadores separados se podría probar el doble de contraseñas
        for tasas in ({'auth_login': '2/min', 'auth_usuario': '100/min'},
                      {'auth_login': '100/min', 'auth_usuario': '2/min'}):
            with self.subTest(tasas=tasas), limitar(**tasas):
                cache.clear()
                self.assertEqual([self._login_api().status_code for _ in range(2)], [401, 401])
                self.assertEqual(self._login().status_code, 429)

    def test_con_otra_sesion_abierta_sigue_contando_por_ip(self):
        # DRF cuenta por usuario si hay sesión: una cuenta de operario daría un contador nuevo
        operario = User.objects.create_user(username='op', password=CLAVE, role=User.Role.OPERARIO)
        with limitar(auth_login='2/min', auth_usuario='100/min'):
            self._login()
            self._login()
            self.client.force_login(operario)
            self.assertEqual(self._login().status_code, 429)

    def test_ver_la_pagina_no_gasta_intentos_ni_se_bloquea(self):
        with limitar(auth_login='1/min', auth_usuario='1/min'):
            self.assertEqual([self.client.get(LOGIN_ADMIN).status_code for _ in range(3)], [200] * 3)
            self.assertEqual(self._login().status_code, 200)
            self.assertEqual(self.client.get(LOGIN_ADMIN).status_code, 200)

    def test_por_debajo_del_limite_se_entra_y_se_trabaja_con_normalidad(self):
        with limitar(auth_login='1/min', auth_usuario='1/min'):
            self.assertRedirects(self._login(password=CLAVE), '/accounts/profile/', fetch_redirect_response=False)
            self.assertEqual([self.client.get('/admin/').status_code for _ in range(3)], [200] * 3)
            # Los demás formularios del admin no gastan intentos
            for _ in range(3):
                self.assertNotEqual(self.client.post('/admin/users/user/add/', {}).status_code, 429)


class UsernameThrottleKeyTest(SimpleTestCase):
    """La clave de caché del límite por usuario: el nombre lo escribe quien ataca."""

    def _key(self, username):
        request = type('Request', (), {'data': {'username': username}})()
        return LoginUsuarioThrottle().get_cache_key(request, None)

    def test_key_size_does_not_depend_on_the_username(self):
        # Sin tope, cada intento podría guardar en Redis una clave de megabytes
        self.assertEqual(len(self._key('a' * 1_000_000)), len(self._key('su')))
        self.assertLess(len(self._key('su')), 200)

    def test_long_usernames_with_the_same_start_do_not_share_the_counter(self):
        # Recortar el nombre los juntaría
        self.assertNotEqual(self._key('a' * 500 + '1'), self._key('a' * 500 + '2'))

    def test_username_is_not_readable_in_the_key(self):
        self.assertNotIn('operario1', self._key('operario1'))

    def test_variants_of_a_username_share_the_counter(self):
        self.assertEqual(len({self._key(name) for name in ('su', ' SU ', 'ｓｕ')}), 1)

    def test_lone_surrogate_does_not_break_the_key(self):
        # JSON permite "\ud800", que no se puede codificar en UTF-8
        self.assertTrue(self._key('\ud800'))


class SimultaneousAttemptsTest(SimpleTestCase):
    """La web atiende varias peticiones a la vez: enviarlas juntas no da más intentos."""

    def _allowed(self, throttle_class):
        cache.clear()
        self.addCleanup(cache.clear)
        request = RequestFactory().post('/', REMOTE_ADDR='1.1.1.1')
        request.data, request.user = {'username': 'su'}, None
        view = type('View', (), {'throttle_scope': 'auth_login'})()
        allowed, real_get = [], cache.get

        def slow_get(*args, **kwargs):
            value = real_get(*args, **kwargs)
            time.sleep(0.05)
            return value

        def attempt():
            allowed.append(throttle_class().allow_request(request, view))

        with limitar(auth_login='2/min', auth_usuario='2/min'), patch.object(throttle_class, 'cache') as slow_cache:
            slow_cache.get, slow_cache.set = slow_get, cache.set
            threads = [threading.Thread(target=attempt) for _ in range(6)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(10)
        self.assertEqual(len(allowed), 6)
        return sum(allowed)

    def test_login_limits_count_every_attempt(self):
        for throttle_class in (*ThrottledTokenObtainPairView.throttle_classes, _LoginAdminIpThrottle):
            with self.subTest(throttle=throttle_class.__name__):
                self.assertEqual(self._allowed(throttle_class), 2)
