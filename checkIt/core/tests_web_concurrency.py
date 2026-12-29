"""La web atiende varias peticiones a la vez sin que varias fotos a la vez agoten la memoria."""
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import SimpleTestCase, TestCase

from core import images
from core.celery import app as celery_app
from core.tests_images import jpeg_with_repeated_scans
from users import branding

# /slow no termina hasta que alguien pide /fast, o a los 20 s
_APP = """
import os, threading
fast = threading.Event()

def application(environ, start_response):
    if environ['PATH_INFO'] == '/slow':
        body = b'a tiempo' if fast.wait(20) else b'bloqueada'
    else:
        fast.set()
        body = os.environ.get('MALLOC_ARENA_MAX', '').encode()
    start_response('200 OK', [('Content-Length', str(len(body)))])
    return [body]
"""


class StartCommandTest(SimpleTestCase):
    def test_a_slow_request_does_not_block_the_others(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        (folder / 'web_app.py').write_text(_APP)
        # El comando real de start.sh, con otra aplicación
        script = (Path(settings.BASE_DIR) / 'start.sh').read_text()
        command = re.search(r'^CMD_WEB=\$\{CHECKIT_CMD_WEB:-(.+)\}$', script, re.M)[1]
        command = command.replace('gunicorn core.wsgi', f'{shlex.quote(sys.executable)} -m gunicorn web_app')
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        # Sin las variables que cambiarían el comando, salvo la que Render puede fijar
        env = {k: v for k, v in os.environ.items() if k not in ('GUNICORN_CMD_ARGS', 'MALLOC_ARENA_MAX')}
        env['WEB_CONCURRENCY'] = '3'
        web = subprocess.Popen(
            [*shlex.split(command), '--bind', f'127.0.0.1:{port}'], cwd=folder, env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.addCleanup(web.wait)
        self.addCleanup(web.terminate)
        limit = time.monotonic() + 20
        while time.monotonic() < limit:
            try:
                socket.create_connection(('127.0.0.1', port), 1).close()
                break
            except OSError:
                time.sleep(0.1)

        def get(path):
            with urllib.request.urlopen(f'http://127.0.0.1:{port}{path}', timeout=30) as response:
                return response.read()

        slow = []
        thread = threading.Thread(target=lambda: slow.append(get('/slow')))
        thread.start()
        time.sleep(0.5)
        arenas = get('/fast')
        thread.join(30)
        self.assertEqual(slow, [b'a tiempo'])
        # Con una sola, los hilos no gastan más memoria que antes
        self.assertEqual(arenas, b'1')
        # Los candados de las fotos y del login solo valen dentro de un proceso
        workers = Path(f'/proc/{web.pid}/task/{web.pid}/children')
        if workers.exists():
            self.assertEqual(len(workers.read_text().split()), 1)


class OnePhotoAtATimeTest(SimpleTestCase):
    """Decodificar una foto puede pedir 150 MB: cuatro a la vez no caben en la instancia."""

    def _most_at_once(self, decode, owner, name):
        """Cuántos hilos coinciden dentro de `owner.name`."""
        running, most, real = [], [], getattr(owner, name)

        def slow(*args, **kwargs):
            running.append(1)
            most.append(len(running))
            time.sleep(0.1)
            try:
                return real(*args, **kwargs)
            finally:
                running.pop()

        errors = []

        def run():
            try:
                decode()
            except Exception as exc:
                errors.append(exc)

        with patch.object(owner, name, slow):
            threads = [threading.Thread(target=run) for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(10)
        self.assertEqual((errors, len(most)), ([], 4))
        return max(most)

    def test_photos_wait_for_each_other(self):
        data = jpeg_with_repeated_scans(1)
        self.assertEqual(self._most_at_once(lambda: images.load_photo(data), images.Image, 'open'), 1)

    def test_logos_wait_too(self):
        # Hasta el final: al reducirlo y al guardarlo, el original sigue en memoria
        data = jpeg_with_repeated_scans(1)
        for owner, name in ((branding.Image, 'open'), (branding.Image.Image, 'thumbnail'), (branding, '_encode')):
            with self.subTest(step=name):
                self.assertEqual(self._most_at_once(
                    lambda: branding.process_logo(SimpleUploadedFile('l.jpg', data)), owner, name,
                ), 1)

    def test_a_broken_photo_does_not_block_the_next_one(self):
        with self.assertRaises(images.InvalidPhoto):
            images.load_photo(b'no es una foto')
        self.assertTrue(images.decode_lock.acquire(timeout=1))
        images.decode_lock.release()


class WorkerSettingsTest(TestCase):
    def test_celery_reserves_one_task_at_a_time(self):
        self.assertEqual(celery_app.conf.worker_prefetch_multiplier, 1)

    def test_connections_are_reused_checked_and_give_up_soon(self):
        if connection.vendor != 'postgresql':
            self.skipTest('Solo se configura con PostgreSQL')
        self.assertGreater(connection.settings_dict['CONN_MAX_AGE'], 0)
        self.assertTrue(connection.settings_dict['CONN_HEALTH_CHECKS'])
        self.assertLessEqual(connection.settings_dict['OPTIONS']['connect_timeout'], 10)
