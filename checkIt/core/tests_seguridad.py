"""HSTS en la API detrás del proxy de Render (X-Forwarded-Proto). Los tests corren con
DEBUG=False, como producción."""
from django.conf import settings
from django.test import TestCase

RUTA = '/api/v1/auth/me/'  # cualquiera que pase por SecurityMiddleware (no /healthz)


class HstsTest(TestCase):
    def test_por_https_detras_del_proxy_se_envia_hsts(self):
        respuesta = self.client.get(RUTA, HTTP_X_FORWARDED_PROTO='https')
        self.assertEqual(respuesta['Strict-Transport-Security'], 'max-age=31536000; includeSubDomains')

    def test_sin_https_no_se_envia(self):
        # La cabecera solo vale por HTTPS; por HTTP la redirección la hace Render
        respuesta = self.client.get(RUTA)
        self.assertNotIn('Strict-Transport-Security', respuesta)

    def test_configuracion_de_produccion(self):
        self.assertFalse(settings.DEBUG)
        self.assertEqual(settings.SECURE_PROXY_SSL_HEADER, ('HTTP_X_FORWARDED_PROTO', 'https'))
        self.assertFalse(settings.SECURE_HSTS_PRELOAD)
