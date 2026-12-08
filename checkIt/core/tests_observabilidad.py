"""
Sentry sin datos personales: un error real de una vista de Django, con usuario,
cookies, cabeceras, cuerpo y parámetros, llega a Sentry sin ninguno de esos valores,
ni en el error ni en las trazas.
"""
import http.server
import io
import json
import logging
import threading
import os
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch
from wsgiref.util import setup_testing_defaults

import psycopg
import requests
import sentry_sdk
from psycopg import errors as errores_pg
from django.core.signals import request_finished, request_started
from django.core.wsgi import get_wsgi_application
from django.db import OperationalError as OperationalErrorDjango, close_old_connections
from django.http import HttpResponse
from django.test import TestCase, override_settings
from django.urls import path
from django.views.decorators.csrf import csrf_exempt
from sentry_sdk.transport import Transport

from core.celery import app as app_celery
from users.models import User

from .observabilidad import (
    FALLOS_DE_BD_TOLERADOS, INTERVALO_AVISOS_SEG, RUTAS_SIN_TRAZAS, _muestreador, _sin_valores_sql, _span_sin_rutas_salientes, avisar,
    configurar_sentry, opciones_sentry,
)
from .salud import RUTA_CELERY, RUTA_WEB

DSN_FALSO = 'https://clave@o1.ingest.de.sentry.io/1'
SECRETOS = (
    'usuaria-sentry', 'usuaria@example.com', '203.0.113.7', 'token-secreto-bearer',
    'cookie-secreta', 'consulta-secreta', 'descripcion-privada', 'variable-local-secreta',
    'correo-buscado-secreto', 'token-del-webhook', 'firma-del-webhook', 'texto-del-log',
    'mensaje-del-error',
)


class _Webhook(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):
        pass


def _armar(*partes):
    """Los secretos se arman al ejecutarse: así no salen en el código fuente de la traza."""
    return '-'.join(partes)


@csrf_exempt
def vista_que_falla(request):
    request.webhook = request.META['checkit.webhook']
    # Se arma al ejecutarse para que no salga en el código fuente que acompaña a la traza
    dato_privado = '-'.join(['variable', 'local', 'secreta'])  # noqa: F841  (el SDK no debe enviarla)
    # Consultas con valores privados: la de la sesión (request.user) y una búsqueda
    request.user.is_authenticated
    User.objects.filter(email='-'.join(['correo', 'buscado', 'secreto'])).exists()
    # Un webhook de un cliente: el token suele ir en la ruta
    requests.post(
        f"{request.webhook}/hooks/{_armar('token', 'del', 'webhook')}?f={_armar('firma', 'del', 'webhook')}",
        json={}, timeout=5,
    )
    logging.getLogger('integraciones').warning('Aviso: %s', _armar('texto', 'del', 'log'))
    raise RuntimeError(f"Prueba de Sentry: {_armar('mensaje', 'del', 'error')}")


def vista_sana(request):
    return HttpResponse('ok')


urlpatterns = [path('falla/', vista_que_falla), path('sana/', vista_sana)]


class TransporteEnMemoria(Transport):
    def __init__(self, options=None):
        super().__init__(options)
        self.sobres = []

    def capture_envelope(self, envelope):
        self.sobres.append(envelope)

    def eventos(self):
        return [sobre.get_event() for sobre in self.sobres if sobre.get_event() is not None]

    def tipos(self):
        return {item.type for sobre in self.sobres for item in sobre.items}

    def texto(self):
        """Todo lo que saldría hacia Sentry (errores, trazas, sesiones), tal cual."""
        return '\n'.join(item.get_bytes().decode('utf-8', 'replace') for sobre in self.sobres for item in sobre.items)


@override_settings(ROOT_URLCONF='core.tests_observabilidad', ALLOWED_HOSTS=['testserver'])
class SentrySinDatosPersonalesTest(TestCase):
    """Por la aplicación WSGI de verdad: el cliente de pruebas de Django no pasa por el
    manejador que instrumenta Sentry y no genera trazas."""

    def setUp(self):
        self.transporte = TransporteEnMemoria()
        # Todas las trazas: también se comprueba lo que va en ellas
        self.assertTrue(configurar_sentry(DSN_FALSO, muestreo_trazas=1.0, transport=self.transporte))
        self.addCleanup(_sin_sentry)
        self.app = get_wsgi_application()
        # Como el cliente de pruebas de Django: el WSGI real cierra la conexión al empezar y al
        # acabar cada petición, y dentro de la transacción del test eso la rompe (en Postgres)
        for senal in (request_started, request_finished):
            senal.disconnect(close_old_connections)
            self.addCleanup(senal.connect, close_old_connections)
        webhook = http.server.HTTPServer(('127.0.0.1', 0), _Webhook)
        threading.Thread(target=webhook.serve_forever, daemon=True).start()
        self.addCleanup(webhook.server_close)
        self.addCleanup(webhook.shutdown)
        self.webhook = f'http://127.0.0.1:{webhook.server_port}'

    def _llamar(self, ruta, cuerpo=b'', cookie=''):
        entorno = {}
        setup_testing_defaults(entorno)
        entorno.update({
            'REQUEST_METHOD': 'POST' if cuerpo else 'GET', 'PATH_INFO': ruta,
            'QUERY_STRING': 'q=consulta-secreta', 'HTTP_HOST': 'testserver',
            'HTTP_X_FORWARDED_FOR': '203.0.113.7', 'HTTP_AUTHORIZATION': 'Bearer token-secreto-bearer',
            'HTTP_COOKIE': f'preferencia=cookie-secreta; {cookie}', 'CONTENT_TYPE': 'application/json',
            'CONTENT_LENGTH': str(len(cuerpo)), 'wsgi.input': io.BytesIO(cuerpo),
        })
        # La vista lee de aquí a qué webhook llamar
        entorno['checkit.webhook'] = self.webhook
        estados = []
        with self.assertLogs('django.request', level='ERROR') if ruta == '/falla/' else nullcontext():
            b''.join(self.app(entorno, lambda estado, *args: estados.append(estado)))
        sentry_sdk.flush()
        return estados[0]

    def test_un_error_llega_sin_datos_personales(self):
        usuaria = User.objects.create_user(
            username='usuaria-sentry', email='usuaria@example.com', password='x', role=User.Role.ADMIN,
        )
        self.client.force_login(usuaria)
        sesion = f"sessionid={self.client.cookies['sessionid'].value}"
        cuerpo = json.dumps({'descripcion': 'descripcion-privada'}).encode()
        with self.assertLogs('integraciones', level='WARNING'):
            self.assertEqual(self._llamar('/falla/', cuerpo, cookie=sesion), '500 Internal Server Error')

        eventos = self.transporte.eventos()
        self.assertEqual(len(eventos), 1)
        # El tipo sí; el mensaje no (puede llevar datos)
        self.assertEqual(eventos[0]['exception']['values'][-1]['type'], 'RuntimeError')
        self.assertNotIn('value', eventos[0]['exception']['values'][-1])
        # La petición al webhook se ve, pero solo con el host
        self.assertIn(f'POST {self.webhook}"', texto := self.transporte.texto())
        self.assertFalse(eventos[0].get('user'))
        self.assertIn('span', self.transporte.tipos())  # también se revisa la traza
        for secreto in SECRETOS + (self.client.cookies['sessionid'].value,):
            self.assertNotIn(secreto, texto)
        # El SDK 3.0.2 mete los valores de las consultas SQL en las migas (db.params)
        self.assertNotIn('db.params', texto)

    def test_las_rutas_de_salud_no_generan_trazas(self):
        # Render y el monitor las llaman cada pocos segundos: gastarían la cuota de trazas
        for ruta in (RUTA_WEB, RUTA_CELERY):
            self._llamar(ruta)
        # Solo quedan los recuentos de sesiones (peticiones por minuto, sin datos)
        self.assertEqual(self.transporte.tipos(), {'sessions'})
        # El resto de peticiones sí (aquí el muestreo es del 100 %)
        self._llamar('/sana/')
        self.assertIn('span', self.transporte.tipos())

    def test_una_peticion_sin_error_no_envia_eventos_ni_datos(self):
        self.assertEqual(self._llamar('/sana/'), '200 OK')
        self.assertEqual(self.transporte.eventos(), [])
        texto = self.transporte.texto()
        for secreto in SECRETOS:
            self.assertNotIn(secreto, texto)


def _sin_sentry():
    """Cierra el cliente del test y deja uno sin DSN: el resto de la suite no envía nada.
    No set_client(None): la caché de Django sigue parcheada por la integración, y con un
    cliente sin ella el parche del SDK 3.0.2 llama a cache.get() con sus propios argumentos
    (TypeError en cada throttle de los tests siguientes)."""
    sentry_sdk.get_client().close()
    sentry_sdk.init()


class ConfiguracionTest(TestCase):
    def test_sin_dsn_no_se_activa(self):
        with patch('core.observabilidad.sentry_sdk.init') as init:
            self.assertFalse(configurar_sentry(''))
            self.assertFalse(configurar_sentry(None))
        init.assert_not_called()

    def test_entorno_version_y_muestreo(self):
        opciones = opciones_sentry(entorno='production', version='abc123', muestreo_trazas=0.1)
        self.assertEqual((opciones['environment'], opciones['release'], opciones['traces_sample_rate']),
                         ('production', 'abc123', 0.1))
        self.assertEqual(opciones['max_request_body_size'], 'never')
        datos = opciones['data_collection']
        self.assertIs(datos['user_info'], False)
        self.assertIs(datos['stack_frame_variables'], False)
        self.assertEqual(datos['http_bodies'], [])
        self.assertEqual(datos['cookies'], {'mode': 'off'})
        self.assertEqual(datos['url_query_params'], {'mode': 'off'})

    def test_sin_dsn_o_con_espacios_no_se_activa(self):
        with patch('core.observabilidad.sentry_sdk.init') as init:
            self.assertFalse(configurar_sentry('   '))
        init.assert_not_called()

    def test_si_sentry_falla_al_iniciar_la_aplicacion_sigue(self):
        with patch('core.observabilidad.sentry_sdk.init', side_effect=TypeError("Unknown option 'x'")), \
                self.assertLogs('core.observabilidad', level='ERROR'):
            self.assertFalse(configurar_sentry(DSN_FALSO))
        with self.assertLogs('core.observabilidad', level='ERROR'):
            self.assertFalse(configurar_sentry(DSN_FALSO, muestreo_trazas='diez'))
        for fuera_de_rango in ('5', '-0.1', 'nan'):
            with self.subTest(muestreo=fuera_de_rango), self.assertLogs('core.observabilidad', level='ERROR'):
                self.assertFalse(configurar_sentry(DSN_FALSO, muestreo_trazas=fuera_de_rango))
        # El DSN y no is_active(): el cliente sin DSN que deja _sin_sentry cuenta como activo
        self.assertIsNone(sentry_sdk.get_client().dsn)

    def test_el_muestreo_descarta_las_rutas_de_salud_y_respeta_al_padre(self):
        # Las rutas son las del middleware de salud (no se importa: settings carga este módulo)
        self.assertEqual(set(RUTAS_SIN_TRAZAS), {RUTA_WEB, RUTA_CELERY})
        muestrear = _muestreador(0.1)
        self.assertEqual(muestrear({'wsgi_environ': {'PATH_INFO': '/healthz'}, 'parent_sampled': True}), 0)
        self.assertEqual(muestrear({'wsgi_environ': {'PATH_INFO': '/api/v1/'}, 'parent_sampled': None}), 0.1)
        # Sin petición (tareas de Celery): el muestreo normal
        self.assertEqual(muestrear({'parent_sampled': None}), 0.1)
        # Si quien llama ya decidió (cabecera sentry-trace), se sigue su decisión
        self.assertEqual(muestrear({'wsgi_environ': {'PATH_INFO': '/api/v1/'}, 'parent_sampled': False}), 0)
        self.assertEqual(muestrear({'wsgi_environ': {'PATH_INFO': '/api/v1/'}, 'parent_sampled': True}), 1)

    def test_las_migas_no_llevan_valores_sql(self):
        miga = {'category': 'query', 'data': {'db.params': ['secreto'], 'db.paramstyle': 'format'}}
        self.assertEqual(_sin_valores_sql(miga, None), {'category': 'query', 'data': {'db.paramstyle': 'format'}})
        self.assertEqual(_sin_valores_sql({'message': 'x'}, None), {'message': 'x'})
        saliente = {'category': 'httplib', 'data': {'url': 'https://hooks.example:8443/T0K3N', 'method': 'POST'}}
        self.assertEqual(_sin_valores_sql(saliente, None)['data'], {'url': 'https://hooks.example:8443', 'method': 'POST'})

    def test_los_spans_salientes_solo_llevan_el_host(self):
        span = {'name': 'POST https://hooks.example/T0K3N', 'attributes': {
            'sentry.op': {'value': 'http.client', 'type': 'string'},
            'url.full': {'value': 'https://hooks.example/T0K3N', 'type': 'string'},
            'http.query': 'x=1',
        }}
        self.assertEqual(_span_sin_rutas_salientes(span), {'name': 'POST https://hooks.example', 'attributes': {
            'sentry.op': {'value': 'http.client', 'type': 'string'},
            'url.full': {'value': 'https://hooks.example', 'type': 'string'},
        }})
        # Los de las peticiones entrantes no se tocan (la ruta es una plantilla de Django)
        entrante = {'name': '/api/v1/inspecciones/<int:pk>/', 'attributes': {'sentry.op': 'http.server'}}
        self.assertEqual(_span_sin_rutas_salientes(dict(entrante)), entrante)


class AvisoTest(TestCase):
    """avisar(): un fallo que solo dejaba un log llega a Sentry con un mensaje fijo y solo
    los datos permitidos (recuentos, ids internos y tipos de evento)."""

    def setUp(self):
        self.transporte = TransporteEnMemoria()
        self.assertTrue(configurar_sentry(DSN_FALSO, transport=self.transporte))
        self.addCleanup(_sin_sentry)
        # Cada test empieza sin avisos enviados (el limitador es del proceso)
        limitador = patch.dict('core.observabilidad._avisos_enviados', clear=True)
        limitador.start()
        self.addCleanup(limitador.stop)

    def _enviar(self, *args, **kwargs):
        avisar(*args, **kwargs)
        sentry_sdk.flush()
        return self.transporte.eventos()

    def test_llega_con_mensaje_fijo_nivel_error_y_agrupado_por_mensaje(self):
        [evento] = self._enviar('Webhooks descartados', eventos=3,
                                por_tipo={'inspeccion.completada': 2, 'manifiesto.sellado_v2': 1})
        self.assertEqual(evento['level'], 'error')
        self.assertEqual(evento['message'] if 'message' in evento else evento['logentry']['message'],
                         'Webhooks descartados')
        self.assertEqual(evento['fingerprint'], ['checkit-aviso', 'Webhooks descartados'])
        self.assertEqual(evento['contexts']['aviso'], {
            'eventos': 3, 'por_tipo': {'inspeccion.completada': 2, 'manifiesto.sellado_v2': 1}})

    def test_solo_salen_los_datos_permitidos(self):
        # Desde SECRETOS: el aviso lleva la traza con unas líneas de código alrededor de cada
        # llamada, y un literal aquí saldría como código fuente, no como dato
        token, _, texto_log, mensaje_error = SECRETOS[-4:]
        [evento] = self._enviar(
            'Aviso', evento_id=7, destino_id=3, url=f'https://hooks.example/{token}', eventos=texto_log,
            por_tipo={'inspeccion.completada': 1, 'x': mensaje_error, mensaje_error: 2}, inspeccion_id=None,
        )
        self.assertEqual(evento['contexts']['aviso'],
                         {'evento_id': 7, 'destino_id': 3, 'por_tipo': {'inspeccion.completada': 1}})
        texto = self.transporte.texto()
        for secreto in (token, texto_log, mensaje_error):
            self.assertNotIn(secreto, texto)

    def test_cada_aviso_va_en_su_propio_ambito(self):
        self._enviar('Primero', eventos=1)
        [_, segundo] = self._enviar('Segundo')
        self.assertNotIn('aviso', segundo.get('contexts', {}))
        self.assertEqual(segundo['fingerprint'], ['checkit-aviso', 'Segundo'])

    def test_un_aviso_repetido_se_envia_una_vez_por_intervalo_y_cuenta_los_callados(self):
        with patch('core.observabilidad.time.monotonic', return_value=1000.0):
            for _ in range(5):
                avisar('Repetido', evento_id=1)
            avisar('Otro')
        with patch('core.observabilidad.time.monotonic', return_value=1000.0 + INTERVALO_AVISOS_SEG):
            avisar('Repetido', evento_id=2)
        sentry_sdk.flush()
        repetidos = [e for e in self.transporte.eventos() if e['fingerprint'][1] == 'Repetido']
        self.assertEqual([e['contexts']['aviso'] for e in repetidos],
                         [{'evento_id': 1}, {'evento_id': 2, 'suprimidos': 4}])
        self.assertEqual(len(self.transporte.eventos()), 3)

    def test_si_sentry_falla_no_rompe_a_quien_avisa(self):
        with patch('core.observabilidad.sentry_sdk.capture_message', side_effect=RuntimeError('caido')), \
                self.assertLogs('core.observabilidad', level='ERROR'):
            avisar('Aviso', eventos=1)

    def test_sin_sentry_no_hace_nada_ni_gasta_el_turno(self):
        # Como en producción sin SENTRY_DSN: nunca se llama a init(). Solo dentro de este test
        # (ver _sin_sentry); la limpieza deja otra vez un cliente sin DSN
        sentry_sdk.get_client().close()
        sentry_sdk.get_global_scope().set_client(None)
        with patch('core.observabilidad.sentry_sdk.capture_message') as captura:
            avisar('Aviso', eventos=1)
        captura.assert_not_called()
        from core.observabilidad import _avisos_enviados
        self.assertEqual(_avisos_enviados, {})


class SettingsTest(TestCase):
    """settings.py de verdad, en otro proceso (en la suite, TESTING lo desactiva siempre)."""

    def _cliente_activo(self, **entorno):
        codigo = (
            "import sys; sys.path.insert(0, '.'); import django, sentry_sdk; django.setup(); "
            "print(sentry_sdk.get_client().is_active())"
        )
        base = {k: v for k, v in os.environ.items() if not k.startswith('SENTRY_')}
        base.update({'DJANGO_SETTINGS_MODULE': 'core.settings', 'SECRET_KEY': 'x', **entorno})
        salida = subprocess.run(
            [sys.executable, '-I', '-c', codigo], cwd=Path(__file__).resolve().parent.parent,
            env=base, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(salida.returncode, 0, salida.stderr)
        return salida.stdout.strip().splitlines()[-1]

    def test_sin_dsn_no_se_activa(self):
        self.assertEqual(self._cliente_activo(), 'False')

    def test_con_dsn_se_activa(self):
        # Puerto cerrado en local: aunque intentara enviar algo, no saldría nada
        self.assertEqual(self._cliente_activo(SENTRY_DSN='http://clave@127.0.0.1:9/1'), 'True')

    def test_con_dsn_mal_escrito_la_aplicacion_arranca(self):
        self.assertEqual(self._cliente_activo(SENTRY_DSN='no-es-un-dsn'), 'False')


@app_celery.task(name='core.tests_observabilidad.tarea_que_falla')
def tarea_que_falla(sqlstate=None, conexion=True, falla=True, causa_psycopg=True):
    """Falla como falla el ORM: la OperationalError de Django envuelve la de psycopg."""
    if not falla:
        return 'ok'
    if not causa_psycopg:
        raise OperationalErrorDjango('database is locked')  # SQLite, sin psycopg detrás
    if not conexion:
        raise ValueError('no es de la base de datos')
    causa = errores_pg.lookup(sqlstate)('x') if sqlstate else psycopg.OperationalError('connection refused')
    try:
        raise causa
    except psycopg.Error as exc:
        raise OperationalErrorDjango('x') from exc


PERIODICA = {'prueba': {'task': 'core.tests_observabilidad.tarea_que_falla', 'schedule': 60.0}}


class CaidaDeLaBaseDeDatosTest(TestCase):
    """El mantenimiento programado de Render Postgres corta la BD unos minutos: las tareas
    periódicas que caen en ese hueco fallaban y abrían 4 incidencias con su correo. Una tarea
    periódica que falla porque la BD no responde no avisa (vuelve a ejecutarse en minutos y,
    si la caída dura, la detecta el monitor de /healthz/celery: el latido comprueba la BD).
    Cualquier otro fallo, y los de las tareas a demanda o la web, sí."""

    def setUp(self):
        self.transporte = TransporteEnMemoria()
        self.assertTrue(configurar_sentry(DSN_FALSO, transport=self.transporte))
        self.addCleanup(_sin_sentry)
        # Cada test empieza sin fallos seguidos (el contador es del proceso)
        contador = patch.dict('core.observabilidad._caidas_seguidas', clear=True)
        contador.start()
        self.addCleanup(contador.stop)

    def _ejecutar(self, tarea, *args, **kwargs):
        """Los eventos que deja esta ejecución."""
        antes = len(self.transporte.eventos())
        resultado = tarea.apply(args=args, kwargs=kwargs)
        self.assertTrue(resultado.failed())
        sentry_sdk.flush()
        return self.transporte.eventos()[antes:]

    @override_settings(CELERY_BEAT_SCHEDULE=PERIODICA)
    def test_una_tarea_periodica_sin_conexion_no_avisa(self):
        # Sin código: conexión rechazada; 57P03: «the database system is shutting down»
        # (el de las 06:00 del 8 dic); 57P01: la cerró el administrador; 08006: se perdió
        for sqlstate in (None, '57P03', '57P01', '57P02', '08006', '08001'):
            with self.subTest(sqlstate=sqlstate), patch.dict('core.observabilidad._caidas_seguidas', clear=True):
                self.assertEqual(self._ejecutar(tarea_que_falla, sqlstate), [])

    @override_settings(CELERY_BEAT_SCHEDULE=PERIODICA)
    def test_una_tarea_periodica_con_otro_fallo_avisa(self):
        # 55P03: no se pudo tomar un bloqueo; la BD responde, así que es un fallo de verdad
        [evento] = self._ejecutar(tarea_que_falla, '55P03')
        self.assertEqual(evento['exception']['values'][-1]['type'], 'OperationalError')
        [evento] = self._ejecutar(tarea_que_falla, conexion=False)
        self.assertEqual(evento['exception']['values'][-1]['type'], 'ValueError')

    @override_settings(CELERY_BEAT_SCHEDULE=PERIODICA)
    def test_una_operational_error_sin_psycopg_detras_avisa(self):
        self.assertEqual(len(self._ejecutar(tarea_que_falla, causa_psycopg=False)), 1)

    @override_settings(CELERY_BEAT_SCHEDULE=PERIODICA)
    def test_si_la_misma_tarea_sigue_sin_conexion_avisa(self):
        # Una tarea que pierde la conexión siempre (p. ej. a mitad de ejecución) mientras el
        # latido sigue sano: el monitor no lo vería. Tras FALLOS_DE_BD_TOLERADOS seguidos, avisa
        for _ in range(FALLOS_DE_BD_TOLERADOS):
            self.assertEqual(self._ejecutar(tarea_que_falla, '57P01'), [])
        self.assertEqual(len(self._ejecutar(tarea_que_falla, '57P01')), 1)
        self.assertEqual(len(self._ejecutar(tarea_que_falla, '57P01')), 1)
        # Un éxito pone la cuenta a cero
        self.assertTrue(tarea_que_falla.apply(kwargs={'falla': False}).successful())
        self.assertEqual(self._ejecutar(tarea_que_falla, '57P01'), [])

    @override_settings(CELERY_BEAT_SCHEDULE=PERIODICA)
    def test_la_cuenta_es_de_cada_tarea(self):
        for _ in range(FALLOS_DE_BD_TOLERADOS):
            self._ejecutar(tarea_que_falla, '57P01')
        # Otra tarea periódica que cae a la vez empieza su propia cuenta
        with override_settings(CELERY_BEAT_SCHEDULE={**PERIODICA, 'latido': {'task': 'core.latido'}}), \
                patch('django.db.connection.ensure_connection', side_effect=lambda: tarea_que_falla.run('57P03')):
            from core.celery import latido
            self.assertEqual(self._ejecutar(latido), [])

    @override_settings(CELERY_BEAT_SCHEDULE={})
    def test_una_tarea_a_demanda_sin_conexion_avisa(self):
        # Un PDF o un webhook que se pierde del todo tiene que verse aunque fuera por la BD
        self.assertEqual(len(self._ejecutar(tarea_que_falla, '57P03')), 1)

    def test_el_latido_sin_base_de_datos_no_avisa(self):
        # Con el calendario real de settings: core.latido es la que cae cada 2 minutos
        from core.celery import latido

        def sin_bd():
            tarea_que_falla.run('57P03')

        with patch('django.db.connection.ensure_connection', side_effect=sin_bd):
            self.assertEqual(self._ejecutar(latido), [])

    def test_si_el_filtro_falla_el_evento_sale_igual(self):
        with override_settings(CELERY_BEAT_SCHEDULE=PERIODICA), \
                patch('core.observabilidad._es_caida_de_conexion', side_effect=RuntimeError('roto')):
            self.assertEqual(len(self._ejecutar(tarea_que_falla, '57P03')), 1)

    def test_solo_se_filtran_eventos_de_tareas(self):
        # Un evento de la web con el mismo nombre (imposible hoy: allí es la ruta) no se toca
        from core.observabilidad import _sin_caidas_de_bd_en_tareas_periodicas
        with self.assertRaises(OperationalErrorDjango) as fallo:
            tarea_que_falla.run('57P03')
        exc = fallo.exception
        pista = {'exc_info': (type(exc), exc, exc.__traceback__)}
        for origen, filtrado in (('task', True), ('route', False), (None, False)):
            with self.subTest(origen=origen):
                evento = {'transaction': 'core.latido', 'transaction_info': {'source': origen}}
                self.assertEqual(_sin_caidas_de_bd_en_tareas_periodicas(evento, pista) is None, filtrado)
