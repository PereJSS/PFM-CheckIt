"""El cifrado rápido de contraseñas es solo para los tests: fuera de ellos sería inseguro."""
import os
import subprocess
import sys

from django.conf import settings
from django.contrib.auth.hashers import identify_hasher, make_password
from django.test import SimpleTestCase

# En otro proceso: los ajustes miran si se ha arrancado con «manage.py test»
_SCRIPT = """
import sys, django
sys.argv = ['manage.py', *sys.argv[1:]]
django.setup()
from django.contrib.auth.hashers import identify_hasher, make_password
print(identify_hasher(make_password('x')).algorithm)
"""


class PasswordHashingTest(SimpleTestCase):
    def _algorithm(self, *args):
        env = {**os.environ, 'DJANGO_SETTINGS_MODULE': 'core.settings', 'SECRET_KEY': 'x', 'SENTRY_DSN': ''}
        return subprocess.run(
            [sys.executable, '-W', 'ignore', '-c', _SCRIPT, *args],
            cwd=settings.BASE_DIR, env=env, capture_output=True, text=True, timeout=60, check=True,
        ).stdout.split()[-1]

    def test_outside_the_tests_passwords_use_the_slow_algorithm(self):
        for args in ((), ('runserver',), ('createsuperuser',)):
            with self.subTest(args=args):
                self.assertEqual(self._algorithm(*args), 'pbkdf2_sha256')

    def test_the_suite_uses_the_fast_one(self):
        self.assertEqual(identify_hasher(make_password('x')).algorithm, 'md5')
