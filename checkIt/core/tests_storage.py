"""El almacén S3/R2 no carga los archivos enteros en memoria: la instancia tiene 512 MB."""
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from django.conf import settings
from django.test import SimpleTestCase

from core.storage import SharedModelS3Storage

# En otro proceso: los ajustes solo montan S3 si hay bucket al arrancar
_SCRIPT = """
import json, django
django.setup()
from django.core.files.storage import default_storage as s
print(json.dumps([type(s._wrapped).__name__ if s.bucket_name else '', s.max_memory_size, s.transfer_config.use_threads,
    s.connection.meta.client.meta.config.connect_timeout, s.connection.meta.client.meta.config.read_timeout,
    s.connection.meta.client.meta.config.retries, s.transfer_config.num_download_attempts, s.url('foto.jpg')]))
"""

_DOWNLOAD = """
import django
django.setup()
from django.core.files.storage import default_storage as s
print(len(s.open('foto.jpg').read()))
"""

# Cuatro hilos que estrenan el almacén a la vez, como los de la web
_MODELS = """
import json, threading, django
django.setup()
from botocore.loaders import JSONFileLoader
from django.core.files.storage import default_storage as s
loaded, clients, real = [], [], JSONFileLoader.load_file
def load_file(self, path):
    data = real(self, path)
    if data and '/s3/' in path and path.endswith('service-2'):  # sin sus complementos, que no pesan
        loaded.append(path)
    return data
JSONFileLoader.load_file = load_file
s.bucket_name  # crea el almacén: si no, cada hilo estrenaría el suyo
start = threading.Barrier(4)
def use():
    start.wait()
    clients.append(s.connection.meta.client)
threads = [threading.Thread(target=use) for _ in range(4)]
[t.start() for t in threads]
[t.join() for t in threads]
print(json.dumps([len(loaded), len(set(map(id, clients)))]))
"""


class _CutsTheFirstDownload(BaseHTTPRequestHandler):
    """Un bucket que corta la primera descarga a los 400 bytes de 1000."""

    def _headers(self):
        self.send_response(200)
        self.send_header('Content-Length', '1000')
        self.send_header('ETag', '"x"')
        self.end_headers()

    do_HEAD = _headers

    def do_GET(self):
        self.server.downloads += 1
        self._headers()
        self.wfile.write(bytes(400 if self.server.downloads == 1 else 1000))
        self.close_connection = True

    def log_message(self, *args):
        pass


class S3SettingsTest(SimpleTestCase):
    def _run(self, script, **changes):
        env = {
            **os.environ, 'DJANGO_SETTINGS_MODULE': 'core.settings', 'SECRET_KEY': 'test',
            'AWS_STORAGE_BUCKET_NAME': 'pruebas', 'AWS_ACCESS_KEY_ID': 'x', 'AWS_SECRET_ACCESS_KEY': 'x',
            'SENTRY_DSN': '', **changes,
        }
        return subprocess.run(
            [sys.executable, '-W', 'ignore', '-c', script],
            cwd=settings.BASE_DIR, env=env, capture_output=True, text=True, timeout=60, check=True,
        ).stdout.splitlines()[-1]

    def _settings(self):
        name, *values = json.loads(self._run(_SCRIPT))
        self.assertEqual(name, 'SharedModelS3Storage')
        return values

    def test_large_files_go_to_disk_and_upload_one_part_at_a_time(self):
        in_memory, threads, *_ = self._settings()
        # 0 quiere decir «sin límite»: nunca pasaría a disco
        self.assertTrue(0 < in_memory <= 5 * 1024 * 1024)
        self.assertFalse(threads)

    def test_threads_share_the_s3_definition_but_not_the_client(self):
        # Cada copia ocupa unos 12 MB. La conexión sigue siendo de cada hilo
        self.assertEqual(json.loads(self._run(_MODELS)), [1, 4])

    def test_the_session_uses_the_credentials_of_the_settings(self):
        # Sin ellas, boto3 buscaría otras en el entorno sin avisar
        storage = SharedModelS3Storage(access_key='clave', secret_key='secreto', security_token='token')
        self.assertEqual(
            tuple(storage._create_session().get_credentials().get_frozen_credentials())[:3],
            ('clave', 'secreto', 'token'),
        )

    def test_a_silent_bucket_does_not_hold_the_request_for_minutes(self):
        *_, connect, read, retries, downloads, url = self._settings()
        # Los de la librería: 60 s cada uno y 5 intentos, que al descargar se repiten otras 5 veces
        self.assertLessEqual((connect + read) * retries['total_max_attempts'] * downloads, 60)
        self.assertIn('X-Amz-Algorithm=AWS4-HMAC-SHA256', url)  # la firma que admite R2

    def test_a_download_cut_halfway_is_tried_again(self):
        # Los reintentos de cada petición acaban al llegar las cabeceras: esto es aparte
        bucket = ThreadingHTTPServer(('127.0.0.1', 0), _CutsTheFirstDownload)
        bucket.downloads = 0
        threading.Thread(target=bucket.serve_forever, daemon=True).start()
        self.addCleanup(bucket.server_close)
        self.addCleanup(bucket.shutdown)
        size = self._run(_DOWNLOAD, AWS_S3_ENDPOINT_URL=f'http://127.0.0.1:{bucket.server_port}')
        self.assertEqual((size, bucket.downloads), ('1000', 2))
