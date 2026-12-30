"""Ajustes de Django solo para las pruebas de extremo a extremo (ver server.py)."""
import os
from pathlib import Path

_DIR = Path(os.environ['E2E_DIR'])

# Antes de importar los ajustes reales y pisando lo que hubiera en el entorno o en un .env:
# nada de producción puede entrar aquí
os.environ.update({
    'SECRET_KEY': 'e2e-solo-para-pruebas',
    'DEBUG': 'True',
    'AWS_STORAGE_BUCKET_NAME': '',
    'REDIS_URL': '',
    'SENTRY_DSN': '',
    'TSA_URL': os.environ['E2E_TSA_URL'],
    'TSA_CERT': str(_DIR / 'tsa.crt'),
    'TSA_USUARIO': '',
    'TSA_PASSWORD': '',
    'TSA_CERT_CLIENTE': '',
    'TSA_CLAVE_CLIENTE': '',
    'TSA_POLITICA': '',
    'TSA_MANIFIESTO_URL': '',
    'PDF_SIGNING_KEY_PATH': str(_DIR / 'certs' / 'signing.key'),
    'PDF_SIGNING_CERT_PATH': str(_DIR / 'certs' / 'signing.crt'),
    # Repetir el recorrido muchas veces seguidas no debe toparse con los límites de acceso
    'AUTH_LOGIN_THROTTLE_RATE': '1000/min',
    'AUTH_USUARIO_THROTTLE_RATE': '1000/min',
    'VERIFICACION_THROTTLE_RATE': '1000/min',
})
os.environ.pop('DB_HOST', None)

from core.settings import *  # noqa: E402,F401,F403

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': _DIR / 'e2e.sqlite3',
        'OPTIONS': {'timeout': 20},
    },
}
MEDIA_ROOT = _DIR / 'media'
# Sin Redis ni worker: cada tarea se ejecuta al encolarla
CELERY_TASK_ALWAYS_EAGER = True
CELERY_BROKER_URL = 'memory://'
CELERY_RESULT_BACKEND = 'cache+memory://'
