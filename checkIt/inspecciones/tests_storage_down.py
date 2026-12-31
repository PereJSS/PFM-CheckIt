"""Si el almacén (R2) no responde, las descargas dan 503 y no 500: se pueden repetir más tarde."""
from unittest.mock import patch

from botocore.exceptions import ClientError, EndpointConnectionError
from django.core.files.base import File
from django.core.files.storage import default_storage, storages
from rest_framework.test import APITestCase

from users.models import User

from .models import Inspeccion
from .pdf_publico import token_pdf
from .tests_paquete import _ConExpediente

UNREACHABLE = EndpointConnectionError(endpoint_url='https://r2.example.com')
SERVER_ERROR = ClientError(
    {'Error': {'Code': '500'}, 'ResponseMetadata': {'HTTPStatusCode': 500}}, 'HeadObject')
DENIED = ClientError({'Error': {'Code': '403'}, 'ResponseMetadata': {'HTTPStatusCode': 403}}, 'HeadObject')
MISSING = ClientError({'Error': {'Code': '404'}, 'ResponseMetadata': {'HTTPStatusCode': 404}}, 'GetObject')


class LazyFile(File):
    """Como el archivo de S3: se abre sin fallar y la descarga llega al leerlo."""

    def __init__(self, error):
        self.name, self.error = 'informe.pdf', error

    @property
    def file(self):
        raise self.error

    def close(self):
        pass


class StorageDownDownloadTest(_ConExpediente, APITestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()  # el throttle guarda contadores en caché
        self.addCleanup(cache.clear)
        self._crear_expediente()
        self.report = f'/api/v1/inspecciones/{self.inspeccion.pk}/claim-report/'
        self.package = f'/api/v1/inspecciones/{self.inspeccion.pk}/paquete-probatorio/'
        self.public = f'/api/v1/informes/{token_pdf(self.inspeccion.pk)}/'
        self.client.force_authenticate(self.admin)
        default_storage.exists('')  # default_storage es perezoso: se fuerza a crear el storage real
        self.storage = storages['default']
        # Los logs no van a Sentry: sin este aviso, nadie se enteraría de una clave de R2 caducada
        patcher = patch('inspecciones.services.almacen.avisar')
        self.notify = patcher.start()
        self.addCleanup(patcher.stop)

    def _assert_503(self, url):
        self.notify.reset_mock()
        with self.assertLogs('inspecciones.services', level='ERROR') as logs:
            response = self.client.get(url)
        self.assertEqual(response.status_code, 503)
        self.assertIn('no responde', response.json()['error'])
        self.notify.assert_called_once_with(
            'El almacén de archivos no responde', inspeccion_id=self.inspeccion.pk)
        return logs.output[0]

    def test_when_the_lookup_fails(self):
        for error in (UNREACHABLE, SERVER_ERROR):
            for url in (self.report, self.package, self.public):
                with self.subTest(url=url, error=type(error).__name__), \
                        patch.object(self.storage, 'exists', side_effect=error):
                    self._assert_503(url)

    def test_when_the_pdf_download_fails(self):
        for url in (self.report, self.package, self.public):
            with self.subTest(url=url), \
                    patch.object(self.storage, 'open', return_value=LazyFile(UNREACHABLE)):
                self._assert_503(url)

    def test_when_only_the_photos_fail(self):
        with patch.object(type(self.fotos[0].foto), 'open', side_effect=UNREACHABLE):
            self._assert_503(self.package)

    def test_the_log_tells_a_denied_permission_from_an_outage_without_the_url(self):
        with patch.object(self.storage, 'exists', side_effect=DENIED):
            self.assertIn('ClientError 403', self._assert_503(self.report))
        with patch.object(self.storage, 'exists', side_effect=UNREACHABLE):
            log = self._assert_503(self.report)
        self.assertIn('EndpointConnectionError', log)
        self.assertNotIn('r2.example.com', log)

    def test_the_report_is_not_generated_again(self):
        with patch.object(self.storage, 'exists', side_effect=UNREACHABLE), \
                patch('inspecciones.tasks.generar_pdf_async') as task:
            self._assert_503(self.report)
        task.delay.assert_not_called()
        self.inspeccion.refresh_from_db()
        self.assertEqual(self.inspeccion.pdf_estado, Inspeccion.PdfEstado.LISTO)

    def test_a_pdf_deleted_between_lookup_and_download_is_missing_not_down(self):
        for case in ({'side_effect': FileNotFoundError}, {'return_value': LazyFile(MISSING)}):
            with self.subTest(case=case), patch.object(self.storage, 'open', **case):
                self.assertEqual(self.client.get(self.public).status_code, 404)
        self.notify.assert_not_called()

    def test_another_client_still_gets_404(self):
        other = User.objects.create_user(username='admin_otro', password='x', role=User.Role.ADMIN)
        self.client.force_authenticate(other)
        with patch.object(self.storage, 'exists', side_effect=UNREACHABLE):
            for url in (self.report, self.package):
                with self.subTest(url=url):
                    self.assertEqual(self.client.get(url).status_code, 404)
