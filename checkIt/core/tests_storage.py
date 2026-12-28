"""El almacén S3/R2 no carga los archivos enteros en memoria: la instancia tiene 512 MB."""
import json
import os
import subprocess
import sys

from django.conf import settings
from django.test import SimpleTestCase

# En otro proceso: los ajustes solo montan S3 si hay bucket al arrancar
_SCRIPT = """
import json, django
django.setup()
from django.core.files.storage import default_storage as s
print(json.dumps([type(s._wrapped).__name__ if s.bucket_name else '', s.max_memory_size, s.transfer_config.use_threads]))
"""


class S3MemoryTest(SimpleTestCase):
    def test_large_files_go_to_disk_and_upload_one_part_at_a_time(self):
        env = {
            **os.environ, 'DJANGO_SETTINGS_MODULE': 'core.settings', 'SECRET_KEY': 'test',
            'AWS_STORAGE_BUCKET_NAME': 'pruebas', 'AWS_ACCESS_KEY_ID': 'x', 'AWS_SECRET_ACCESS_KEY': 'x',
            'SENTRY_DSN': '',
        }
        out = subprocess.run(
            [sys.executable, '-W', 'ignore', '-c', _SCRIPT],
            cwd=settings.BASE_DIR, env=env, capture_output=True, text=True, timeout=60, check=True,
        ).stdout
        name, in_memory, threads = json.loads(out.splitlines()[-1])
        self.assertEqual(name, 'S3Storage')
        # 0 quiere decir «sin límite»: nunca pasaría a disco
        self.assertTrue(0 < in_memory <= 5 * 1024 * 1024)
        self.assertFalse(threads)
