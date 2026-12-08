"""
Sentry (región UE): errores y una muestra de trazas del backend y de Celery, sin datos
personales ni contenido de las inspecciones. Solo se activa si hay SENTRY_DSN.

El SDK 3 recoge por defecto el usuario, los cuerpos, las cookies, las cabeceras, los
parámetros y las variables locales; aquí se apaga todo explícitamente. Lo que queda: el
tipo del error (sin su mensaje), la traza con el código fuente, la URL sin parámetros, el
método, el Content-Type, las consultas SQL parametrizadas (sin valores) y, de las peticiones
salientes, solo el host. Los logs de la aplicación no se envían.

Sentry deduce la ciudad de la IP que envía el evento aunque no la guarde: la quita la regla
de limpieza avanzada de cada proyecto ([Remove] [Anything] from [$user.geo.**]), no el SDK.
"""
import logging
import re
import threading
import time
from urllib.parse import urlsplit

import sentry_sdk
from celery.signals import task_success
from sentry_sdk.integrations.celery import CeleryIntegration
from sentry_sdk.integrations.django import DjangoIntegration
from sentry_sdk.integrations.logging import LoggingIntegration

logger = logging.getLogger(__name__)

SIN_DATOS_PERSONALES = {
    'user_info': False,
    'cookies': {'mode': 'off'},
    # Solo el Content-Type: Authorization, X-Forwarded-For (IP), Cookie… se filtran
    'http_headers': {'request': {'mode': 'allowlist', 'terms': ['content-type']}},
    'http_bodies': [],
    'url_query_params': {'mode': 'off'},
    'stack_frame_variables': False,
    # La doc dice que los valores de las consultas nunca se envían, pero el SDK 3.0.2 los
    # pone en las migas y en las trazas como db.params (usuario, email, hash, sesión).
    # Esta es la defensa que cuenta (sin ella salen en las trazas); el filtro de migas es
    # solo un segundo seguro para los errores
    'database_query_data': False,
    # Argumentos de las tareas de Celery (son PKs, pero no hacen falta)
    'queues': False,
    'graphql': {'document': False, 'variables': False},
    'gen_ai': {'inputs': False, 'outputs': False},
    'mcp': {'inputs': False, 'outputs': False},
}


def _solo_origen(url):
    """https://hooks.example/T0K3N?x=1 → https://hooks.example: la ruta de un webhook suele
    llevar su token, y la URL la escribe el cliente."""
    if not isinstance(url, str):
        return url
    partes = urlsplit(url)
    return f'{partes.scheme}://{partes.hostname}' + (f':{partes.port}' if partes.port else '')


def _sin_valores_sql(miga, _pista):
    """Ninguna miga sale con valores de una consulta SQL (segundo seguro) ni con la ruta de
    una petición saliente."""
    datos = miga.get('data')
    if isinstance(datos, dict):
        datos.pop('db.params', None)
        if miga.get('category') == 'httplib':
            for clave in ('url', 'url.full'):
                if clave in datos:
                    datos[clave] = _solo_origen(datos[clave])
    return miga


def _sin_mensajes(evento, _pista):
    """Del error se envían el tipo y la traza, no el mensaje: puede llevar datos (un
    IntegrityError de Postgres incluye los valores repetidos; una ValidationError, lo escrito)."""
    for excepcion in (evento.get('exception') or {}).get('values') or []:
        excepcion.pop('value', None)
    return evento


# SQLSTATE de Postgres que significan «la BD no responde», no «la consulta está mal»: la clase
# 08 (conexión) y el servidor que se apaga, se ha caído o aún no acepta conexiones
_SQLSTATE_SIN_CONEXION = ('57P01', '57P02', '57P03')


def _es_caida_de_conexion(excepcion):
    """La OperationalError de Django que envuelve un fallo de conexión de psycopg. Sin
    SQLSTATE: psycopg no llegó a hablar con el servidor (conexión rechazada o cortada; el
    «the database system is shutting down» al conectar también llega así)."""
    from django.db import OperationalError

    if not isinstance(excepcion, OperationalError):
        return False
    import psycopg

    causa = excepcion.__cause__
    if not isinstance(causa, psycopg.OperationalError):
        return False
    sqlstate = causa.sqlstate
    return sqlstate is None or sqlstate.startswith('08') or sqlstate in _SQLSTATE_SIN_CONEXION


def _es_tarea_periodica(evento):
    from django.conf import settings

    if (evento.get('transaction_info') or {}).get('source') != 'task':
        return False
    programadas = getattr(settings, 'CELERY_BEAT_SCHEDULE', None) or {}
    return evento.get('transaction') in {entrada.get('task') for entrada in programadas.values()}


# Fallos de conexión seguidos de una misma tarea periódica que se callan. El mantenimiento del
# 8 dic tumbó dos latidos (cada 2 min); si una tarea sigue sin conexión pasado esto (p. ej. la
# pierde siempre a mitad de ejecución mientras el latido va bien), el monitor no lo vería: avisa
FALLOS_DE_BD_TOLERADOS = 3
_caidas_seguidas = {}  # tarea -> fallos de conexión seguidos en este proceso
_cerrojo_caidas = threading.Lock()


def _caida_tolerada(tarea):
    with _cerrojo_caidas:
        _caidas_seguidas[tarea] = _caidas_seguidas.get(tarea, 0) + 1
        return _caidas_seguidas[tarea] <= FALLOS_DE_BD_TOLERADOS


@task_success.connect
def _tarea_sin_caida(sender=None, **_kwargs):
    """Una tarea que termina bien vuelve a empezar la cuenta."""
    with _cerrojo_caidas:
        _caidas_seguidas.pop(getattr(sender, 'name', None), None)


def _sin_caidas_de_bd_en_tareas_periodicas(evento, pista):
    """El mantenimiento programado de Render Postgres corta la BD unos minutos y cada tarea
    periódica que cae en el hueco abría una incidencia con su correo. Esas no se envían: el
    beat las repite en minutos y, si la caída dura, la detecta el monitor de /healthz/celery
    (el latido comprueba la BD). Eso vale también para lo que no es mantenimiento (una
    DATABASE_URL mala, conexiones agotadas): el latido cae igual y avisa el monitor, no cada
    tarea. Tras FALLOS_DE_BD_TOLERADOS seguidos de la misma tarea, avisa igual. Los fallos de
    la web y de las tareas a demanda sí llegan.
    Si el filtro falla, el evento sale: mejor un aviso de más que uno perdido."""
    try:
        excepcion = ((pista or {}).get('exc_info') or (None, None, None))[1]
        if (_es_caida_de_conexion(excepcion) and _es_tarea_periodica(evento)
                and _caida_tolerada(evento['transaction'])):
            return None
    except Exception:
        logger.warning('No se pudo filtrar una caída de la BD; el evento sale igual', exc_info=True)
    return evento


def _antes_de_enviar(evento, pista):
    evento = _sin_caidas_de_bd_en_tareas_periodicas(evento, pista)
    return None if evento is None else _sin_mensajes(evento, pista)


def _valor(atributo):
    return atributo.get('value') if isinstance(atributo, dict) else atributo


def _span_sin_rutas_salientes(span, _pista=None):
    """Las peticiones salientes (webhooks, R2) solo con el host: ni la ruta ni los parámetros."""
    atributos = span.get('attributes') or {}
    if _valor(atributos.get('sentry.op')) != 'http.client':
        return span
    for clave, atributo in list(atributos.items()):
        if 'query' in clave:
            del atributos[clave]
        elif 'url' in clave:
            if isinstance(atributo, dict):
                atributo['value'] = _solo_origen(atributo.get('value'))
            else:
                atributos[clave] = _solo_origen(atributo)
    metodo, _, url = span.get('name', '').partition(' ')
    span['name'] = f'{metodo} {_solo_origen(url)}' if url else metodo
    return span


# Las de core/salud.py (importarlo desde settings cargaría django.http antes de tiempo).
# Render y el monitor externo las llaman cada pocos segundos: eran la mayoría de las
# trazas y gastaban la cuota del plan gratuito
RUTAS_SIN_TRAZAS = ('/healthz', '/healthz/celery')


def _muestreador(muestreo):
    def muestrear(contexto):
        # Viene en las peticiones web (WSGI; con ASGI habría que mirar otra clave); las tareas
        # de Celery no lo tienen. Las rutas de salud se descartan aunque quien llama pida traza
        if (contexto.get('wsgi_environ') or {}).get('PATH_INFO') in RUTAS_SIN_TRAZAS:
            return 0
        # Si quien llama ya decidió (cabecera sentry-trace), se sigue su decisión: lo que
        # hace el SDK sin traces_sampler
        padre = contexto.get('parent_sampled')
        if padre is not None:
            return float(padre)
        return muestreo
    return muestrear


# Lo único que puede llevar un aviso: recuentos, ids internos y tipos de evento. Lo demás
# (la URL de un webhook, el texto de un error) se descarta aunque quien avisa lo pase
DATOS_DE_AVISO = frozenset({'eventos', 'por_tipo', 'evento_id', 'inspeccion_id', 'destino_id', 'intentos'})
# Como mucho un aviso por mensaje y proceso en este intervalo: el fingerprint los agrupa en una
# incidencia, pero cada envío gasta cuota (5.000 errores al mes) y un fallo sistémico avisaría
# en cada evento. Los que se callan se cuentan en el siguiente como 'suprimidos'
INTERVALO_AVISOS_SEG = 15 * 60
_avisos_enviados = {}  # mensaje -> (instante del último envío, avisos callados desde entonces)
_cerrojo_avisos = threading.Lock()
_TIPO_DE_EVENTO = re.compile(r'[a-z0-9_.]{1,64}')  # inspeccion.completada, pdf.listo…


def _es_recuento(valor):
    return isinstance(valor, int) and not isinstance(valor, bool)


def _datos_de_aviso(datos):
    limpios = {}
    for clave, valor in datos.items():
        if clave not in DATOS_DE_AVISO:
            continue
        if _es_recuento(valor):
            limpios[clave] = valor
        elif isinstance(valor, dict):
            # {tipo de evento: recuento}
            recuentos = {
                tipo: n for tipo, n in valor.items()
                if isinstance(tipo, str) and _TIPO_DE_EVENTO.fullmatch(tipo) and _es_recuento(n)
            }
            if recuentos:
                limpios[clave] = recuentos
    return limpios


def _turno_de_aviso(mensaje):
    """None si hay que callar este aviso; si no, cuántos se callaron desde el último."""
    ahora = time.monotonic()
    with _cerrojo_avisos:
        ultimo, callados = _avisos_enviados.get(mensaje, (None, 0))
        if ultimo is not None and ahora - ultimo < INTERVALO_AVISOS_SEG:
            _avisos_enviados[mensaje] = (ultimo, callados + 1)
            return None
        _avisos_enviados[mensaje] = (ahora, 0)
        return callados


def avisar(mensaje, **datos):
    """Lleva a Sentry un fallo que solo dejaba un log (los logs no se envían): una incidencia
    por mensaje, con los datos de DATOS_DE_AVISO, y no más de uno por INTERVALO_AVISOS_SEG.
    El mensaje tiene que ser fijo, sin valores interpolados: va tal cual y agrupa las
    incidencias. Sin Sentry no hace nada y nunca lanza."""
    try:
        if not sentry_sdk.get_client().is_active():
            return
        callados = _turno_de_aviso(mensaje)
        if callados is None:
            return
        with sentry_sdk.new_scope() as ambito:
            ambito.fingerprint = ['checkit-aviso', mensaje]
            limpios = _datos_de_aviso(datos)
            if callados:
                limpios['suprimidos'] = callados
            if limpios:
                ambito.set_context('aviso', limpios)
            sentry_sdk.capture_message(mensaje, level='error')
    except Exception:
        logger.exception('No se pudo enviar el aviso a Sentry: %s', mensaje)


def opciones_sentry(entorno='production', version=None, muestreo_trazas=0.1):
    muestreo = float(muestreo_trazas)
    # Si no, el SDK descartaría cada traza con un aviso; así configurar_sentry lo avisa una vez
    if not 0 <= muestreo <= 1:
        raise ValueError(f'SENTRY_TRACES_SAMPLE_RATE debe estar entre 0 y 1: {muestreo_trazas!r}')
    return {
        'environment': entorno,
        'release': version or None,
        # Con traces_sampler no decide el muestreo, pero activa las trazas en el SDK
        'traces_sample_rate': muestreo,
        'traces_sampler': _muestreador(muestreo),
        'data_collection': SIN_DATOS_PERSONALES,
        # Doble seguro además de http_bodies=[]
        'max_request_body_size': 'never',
        'before_breadcrumb': _sin_valores_sql,
        'before_send': _antes_de_enviar,
        'before_send_span': _span_sin_rutas_salientes,
        'integrations': [
            DjangoIntegration(), CeleryIntegration(),
            # Los logs llevan el texto formateado: ni eventos, ni migas, ni logs de Sentry
            LoggingIntegration(level=None, event_level=None, breadcrumb_level=None),
        ],
    }


def configurar_sentry(dsn, entorno='production', version=None, muestreo_trazas=0.1, **extra):
    """Inicia Sentry si hay DSN. `extra` es para los tests (transporte en memoria).

    Se llama al importar settings (web, Celery, migrate): un DSN mal escrito o una opción que
    cambie al actualizar el SDK no debe tumbar la aplicación, solo dejarla sin Sentry.
    """
    if not dsn or not dsn.strip():
        return False
    try:
        sentry_sdk.init(dsn=dsn.strip(), **opciones_sentry(entorno, version, muestreo_trazas), **extra)
    except Exception:
        logger.exception('Sentry no se pudo iniciar: la aplicación sigue sin él')
        return False
    return True
