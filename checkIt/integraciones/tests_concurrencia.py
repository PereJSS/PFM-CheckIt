"""
Concurrencia real del outbox de webhooks: hilos con su propia conexión a PostgreSQL.
SQLite no tiene bloqueos de fila (select_for_update no hace nada), así que allí se saltan;
corren en el job «PostgreSQL 18» del CI.

No dependen del azar: un hilo se para con el bloqueo tomado, se espera a que Postgres
confirme que el otro está esperando por él y solo entonces se le deja seguir. La excepción
es el de muchos eventos a la vez, una prueba de carga sin puntos de parada.
"""
import threading
import time
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.admin.models import DELETION, LogEntry
from django.contrib.messages import get_messages
from django.db import DEFAULT_DB_ALIAS, connection, transaction
from django.test import TransactionTestCase
from django.urls import reverse

from inspecciones.models import Inspeccion
from propiedades.models import Propiedad
from users.models import User

from . import salientes
from .models import EntregaWebhook, EventoSaliente, WebhookDestino
from .signals import BorradoOcupado, _bloquear_con_tope

PLAZO = 15  # segundos; solo se agota si algo va mal


class Despacho(threading.Thread):
    """despachar_evento en un hilo, con su propia conexión."""

    def __init__(self, evento, salida=None):
        super().__init__(daemon=True)
        self.evento = evento
        self.salida = salida
        self.pid = None
        self.conectado = threading.Event()
        self.entregas = None
        self.error = None

    def run(self):
        try:
            with connection.cursor() as cursor:
                # Un bloqueo inesperado falla aquí en vez de colgar la suite
                cursor.execute(f"SET lock_timeout = '{PLAZO}s'")
                cursor.execute('SELECT pg_backend_pid()')
                self.pid = cursor.fetchone()[0]
            self.conectado.set()
            if self.salida is not None and not self.salida.wait(PLAZO):
                raise TimeoutError('Nadie dio la salida')
            self.entregas = salientes.despachar_evento(self.evento.pk)
        except BaseException as exc:
            self.error = exc
        finally:
            # Sin cerrarla, Postgres no deja borrar la base de datos de pruebas
            connection.close()
            # Si falló al conectar, que el test lo vea ya y no al agotar el plazo
            self.conectado.set()


class Borrado(threading.Thread):
    """Borra un destino en un hilo, con su propia conexión: con destino.delete() como la
    API y el admin, con queryset.delete() como el borrado masivo del admin, o en cascada
    al borrar su usuario."""

    def __init__(self, destino, modo='instancia'):
        super().__init__(daemon=True)
        self.destino = destino
        self.modo = modo
        self.salida = threading.Event()
        self.pid = None
        self.conectado = threading.Event()
        self.error = None

    def run(self):
        try:
            with connection.cursor() as cursor:
                cursor.execute(f"SET lock_timeout = '{PLAZO}s'")
                cursor.execute('SELECT pg_backend_pid()')
                self.pid = cursor.fetchone()[0]
            self.conectado.set()
            if not self.salida.wait(PLAZO):
                raise TimeoutError('Nadie dio la salida')
            if self.modo == 'masivo':
                WebhookDestino.objects.filter(pk=self.destino.pk).delete()
            elif self.modo == 'usuario':
                User.objects.get(pk=self.destino.owner_id).delete()
            else:
                WebhookDestino.objects.get(pk=self.destino.pk).delete()
        except BaseException as exc:
            self.error = exc
        finally:
            connection.close()
            self.conectado.set()


class BorradoInspeccion(threading.Thread):
    """Borra una inspección en un hilo, con su propia conexión: como la API y el admin, o en
    cascada al borrar su propiedad."""

    def __init__(self, inspeccion, modo='instancia'):
        super().__init__(daemon=True)
        self.inspeccion = inspeccion
        self.modo = modo
        self.salida = threading.Event()
        self.pid = None
        self.conectado = threading.Event()
        self.error = None

    def run(self):
        try:
            with connection.cursor() as cursor:
                cursor.execute(f"SET lock_timeout = '{PLAZO}s'")
                cursor.execute('SELECT pg_backend_pid()')
                self.pid = cursor.fetchone()[0]
            self.conectado.set()
            if not self.salida.wait(PLAZO):
                raise TimeoutError('Nadie dio la salida')
            if self.modo == 'propiedad':
                Propiedad.objects.get(pk=self.inspeccion.propiedad_id).delete()
            else:
                Inspeccion.objects.get(pk=self.inspeccion.pk).delete()
        except BaseException as exc:
            self.error = exc
        finally:
            connection.close()
            self.conectado.set()


class Pausa:
    """Punto de parada: el hilo avisa de que ha llegado y espera a que le dejen seguir."""

    def __init__(self):
        self.alcanzada = threading.Event()
        self.seguir = threading.Event()

    def parar(self):
        self.alcanzada.set()
        if not self.seguir.wait(PLAZO):
            raise TimeoutError('Nadie reanudó el hilo')


@skipUnless(connection.vendor == 'postgresql', 'Necesita bloqueos de fila reales (PostgreSQL)')
class DespachoConcurrenteTest(TransactionTestCase):
    def setUp(self):
        self.admin = User.objects.create_user(username='admin_conc', password='x', role=User.Role.ADMIN)
        propiedad = Propiedad.objects.create(owner=self.admin, nombre='P', direccion='C')
        self.inspeccion = Inspeccion.objects.create(propiedad=propiedad)
        self.destino = self._destino('a')
        encolar = patch('integraciones.salientes.encolar_entrega')
        self.mock_encolar = encolar.start()
        self.addCleanup(encolar.stop)
        self.pausas, self.hilos = [], []

    def _destino(self, nombre):
        return WebhookDestino.objects.create(owner=self.admin, url=f'https://{nombre}.example.com/hook')

    def _evento(self):
        return EventoSaliente.objects.create(
            owner=self.admin, tipo='inspeccion.completada', inspeccion=self.inspeccion, datos={'inspeccion_id': 1},
        )

    def _interceptar_secuencia(self, antes=None, despues=None):
        """Ejecuta `antes`/`despues` alrededor de cada _siguiente_secuencia. Antes, el hilo
        tiene bloqueado su evento; después, también el destino."""
        original = salientes._siguiente_secuencia

        def envoltorio(destino_id):
            if antes:
                antes()
            numero = original(destino_id)
            if despues:
                despues()
            return numero
        parche = patch('integraciones.salientes._siguiente_secuencia', envoltorio)
        parche.start()
        self.addCleanup(parche.stop)

    def _pausa(self):
        pausa = Pausa()
        self.pausas.append(pausa)
        return pausa

    def _soltar_hilos(self):
        # Si el test falla a medias, un hilo vivo impediría borrar la base de datos de
        # pruebas y ese error taparía el fallo de verdad
        for pausa in self.pausas:
            pausa.seguir.set()
        for hilo in self.hilos:
            if hilo.salida is not None:
                hilo.salida.set()
        for hilo in self.hilos:
            hilo.join(PLAZO * 2)

    def _lanzar(self, *hilos):
        for hilo in hilos:
            hilo.start()
            self.hilos.append(hilo)
        # Se registra el último: corre antes de retirar los parches
        self.addCleanup(self._soltar_hilos)
        for hilo in hilos:
            self.assertTrue(hilo.conectado.wait(PLAZO), 'El hilo no conectó a tiempo')
            self.assertIsNotNone(hilo.pid, f'El hilo no conectó: {hilo.error!r}')

    def _esperar_pausa(self, pausa):
        self.assertTrue(pausa.alcanzada.wait(PLAZO), 'El hilo no llegó al punto de parada')

    def _esperar_bloqueado(self, hilo, por):
        """Espera a que Postgres diga que `hilo` está esperando un bloqueo de `por`."""
        limite = time.monotonic() + PLAZO
        while time.monotonic() < limite and hilo.is_alive():
            with connection.cursor() as cursor:
                cursor.execute('SELECT pg_blocking_pids(%s)', [hilo.pid])
                if por.pid in cursor.fetchone()[0]:
                    return
            time.sleep(0.02)
        self.fail(
            'El segundo despacho no esperó al primero: '
            + ('sigue en marcha sin bloquearse' if hilo.is_alive()
               else f'terminó con entregas={hilo.entregas!r}, error={hilo.error!r}')
        )

    def _terminar(self, *hilos):
        for hilo in hilos:
            hilo.join(PLAZO * 2)
            self.assertFalse(hilo.is_alive(), 'El hilo no terminó')
            self.assertIsNone(hilo.error, f'Error en el hilo: {hilo.error!r}')

    def _secuencias(self, destino):
        entregas = list(EntregaWebhook.objects.filter(destino=destino).order_by('secuencia'))
        for entrega in entregas:
            self.assertEqual(entrega.payload['secuencia'], entrega.secuencia)
        destino.refresh_from_db()
        self.assertEqual(destino.ultima_secuencia, len(entregas))
        return [e.secuencia for e in entregas]

    def _assert_despachados(self, *eventos, error=''):
        for evento in eventos:
            evento.refresh_from_db()
            self.assertEqual((evento.estado, evento.intentos, evento.error), ('DESPACHADO', 0, error))

    def test_el_mismo_evento_a_la_vez_se_reparte_una_vez(self):
        # En línea y por el barrido: el segundo espera y ve el evento ya despachado
        evento = self._evento()
        primero, segundo = Despacho(evento), Despacho(evento)
        pausa = self._pausa()
        self._interceptar_secuencia(
            antes=lambda: pausa.parar() if threading.current_thread() is primero else None)
        # Sin el bloqueo del evento, la restricción única evita el duplicado pero el
        # despacho acaba en IntegrityError: por eso se exige también que no haya errores
        with self.assertNoLogs('integraciones.salientes', level='ERROR'):
            self._lanzar(primero)
            self._esperar_pausa(pausa)
            self._lanzar(segundo)
            self._esperar_bloqueado(segundo, por=primero)
            pausa.seguir.set()
            self._terminar(primero, segundo)

        self.assertEqual(len(primero.entregas), 1)
        self.assertEqual(segundo.entregas, [])
        self.assertEqual(self._secuencias(self.destino), [1])
        self._assert_despachados(evento)
        self.mock_encolar.assert_called_once_with(primero.entregas[0].pk)

    def test_dos_eventos_del_mismo_destino_no_comparten_numero(self):
        primero, segundo = Despacho(self._evento()), Despacho(self._evento())
        pausa = self._pausa()
        self._interceptar_secuencia(
            despues=lambda: pausa.parar() if threading.current_thread() is primero else None)
        with self.assertNoLogs('integraciones.salientes', level='ERROR'):
            self._lanzar(primero)
            self._esperar_pausa(pausa)
            self._lanzar(segundo)
            self._esperar_bloqueado(segundo, por=primero)
            pausa.seguir.set()
            self._terminar(primero, segundo)

        self.assertEqual([primero.entregas[0].secuencia, segundo.entregas[0].secuencia], [1, 2])
        self.assertEqual(self._secuencias(self.destino), [1, 2])
        self._assert_despachados(primero.evento, segundo.evento)

    def test_muchos_eventos_a_la_vez_numeran_sin_huecos_ni_repetidos(self):
        otro = self._destino('b')
        salida = threading.Event()
        hilos = [Despacho(self._evento(), salida) for _ in range(8)]
        with self.assertNoLogs('integraciones.salientes', level='ERROR'):
            self._lanzar(*hilos)
            salida.set()
            self._terminar(*hilos)

        for destino in (self.destino, otro):
            self.assertEqual(self._secuencias(destino), list(range(1, 9)))
        self._assert_despachados(*(h.evento for h in hilos))
        # Por pk y no con call_count, que no es atómico entre hilos
        self.assertCountEqual(
            [llamada.args[0] for llamada in self.mock_encolar.call_args_list],
            EntregaWebhook.objects.values_list('pk', flat=True))

    def test_con_varios_destinos_no_hay_interbloqueo(self):
        otro = self._destino('b')
        otro_admin = User.objects.create_user(username='admin_conc2', password='x', role=User.Role.ADMIN)
        primero, segundo = Despacho(self._evento()), Despacho(self._evento())
        destinos_leidos, primer_destino = self._pausa(), self._pausa()

        def una_vez(pausa):
            if threading.current_thread() is primero and not pausa.alcanzada.is_set():
                pausa.parar()
        self._interceptar_secuencia(
            antes=lambda: una_vez(destinos_leidos), despues=lambda: una_vez(primer_destino))
        with self.assertNoLogs('integraciones.salientes', level='ERROR'):
            self._lanzar(primero)
            self._esperar_pausa(destinos_leidos)
            # Cambiar una columna indexada (y devolverla) recoloca la fila detrás de la otra: sin
            # order_by('pk') el segundo despacho leería los destinos al revés y cada uno esperaría
            # al otro. Con una columna sin índice no vale: el índice sigue apuntando a
            # la posición original (HOT)
            fila = WebhookDestino.objects.filter(pk=self.destino.pk)
            fila.update(owner=otro_admin)
            fila.update(owner=self.admin)
            self.assertEqual(
                list(WebhookDestino.objects.filter(owner=self.admin).order_by().values_list('pk', flat=True)),
                [otro.pk, self.destino.pk], 'El test ya no desordena los destinos: no probaría nada')
            destinos_leidos.seguir.set()
            self._esperar_pausa(primer_destino)
            self._lanzar(segundo)
            self._esperar_bloqueado(segundo, por=primero)
            primer_destino.seguir.set()
            self._terminar(primero, segundo)

        for destino in (self.destino, otro):
            self.assertEqual(self._secuencias(destino), [1, 2])
        self._assert_despachados(primero.evento, segundo.evento)

    def test_un_despacho_que_falla_devuelve_su_numero_al_que_espera(self):
        primero, segundo = Despacho(self._evento()), Despacho(self._evento())
        pausa = self._pausa()

        def fallar():
            if threading.current_thread() is primero:
                pausa.parar()
                raise RuntimeError('fallo tras tomar el número')
        self._interceptar_secuencia(despues=fallar)
        with self.assertLogs('integraciones.salientes', level='ERROR') as logs:
            self._lanzar(primero)
            self._esperar_pausa(pausa)
            self._lanzar(segundo)
            self._esperar_bloqueado(segundo, por=primero)
            pausa.seguir.set()
            self._terminar(primero, segundo)

        self.assertEqual(len(logs.records), 1)
        self.assertEqual(primero.entregas, [])
        self.assertEqual(self._secuencias(self.destino), [1])
        self._assert_despachados(segundo.evento)
        primero.evento.refresh_from_db()
        self.assertEqual((primero.evento.estado, primero.evento.intentos), ('PENDIENTE', 1))

        # El barrido lo reintenta y recibe el siguiente número: el PMS no ve ningún hueco
        self.assertEqual(len(salientes.despachar_evento(primero.evento.pk)), 1)
        self.assertEqual(self._secuencias(self.destino), [1, 2])
        primero.evento.refresh_from_db()
        self.assertEqual(primero.evento.estado, 'DESPACHADO')

    def test_destino_borrado_por_otra_conexion_no_afecta_a_los_demas(self):
        otro = self._destino('b')
        despacho = Despacho(self._evento())
        pausa = self._pausa()
        self._interceptar_secuencia(antes=lambda: None if pausa.alcanzada.is_set() else pausa.parar())
        with self.assertNoLogs('integraciones.salientes', level='ERROR'):
            self._lanzar(despacho)
            self._esperar_pausa(pausa)
            # Ya ha leído los dos destinos, pero aún no ha bloqueado ninguno
            self.destino.delete()
            pausa.seguir.set()
            self._terminar(despacho)

        self.assertEqual([e.destino_id for e in despacho.entregas], [otro.pk])
        self.assertEqual(self._secuencias(otro), [1])
        self._assert_despachados(despacho.evento, error='1 destino borrado durante el despacho: se omitió.')

    def test_borrar_un_destino_que_el_despacho_tiene_bloqueado_no_falla(self):
        self._borrar_destino_bloqueado('instancia')

    def test_el_borrado_masivo_de_un_destino_bloqueado_no_falla(self):
        self._borrar_destino_bloqueado('masivo')

    def test_borrar_el_usuario_de_un_destino_bloqueado_no_falla(self):
        self._borrar_destino_bloqueado('usuario')

    def _borrar_destino_bloqueado(self, modo):
        # El despacho ya tomó el número (destino bloqueado) pero aún no creó la entrega;
        # el borrado espera el bloqueo y, al seguir, debe llevarse también esa entrega
        despacho = Despacho(self._evento())
        pausa = self._pausa()
        self._interceptar_secuencia(despues=pausa.parar)
        borrado = Borrado(self.destino, modo=modo)
        self._lanzar(despacho)
        self._esperar_pausa(pausa)
        self._lanzar(borrado)
        borrado.salida.set()
        self._esperar_bloqueado(borrado, por=despacho)
        pausa.seguir.set()
        self._terminar(despacho, borrado)

        self.assertEqual(len(despacho.entregas), 1)
        self.assertFalse(WebhookDestino.objects.filter(pk=self.destino.pk).exists())
        self.assertFalse(EntregaWebhook.objects.exists())
        if modo == 'usuario':
            # Su outbox se va con él
            self.assertFalse(EventoSaliente.objects.exists())
        else:
            self._assert_despachados(despacho.evento)

    def test_borrar_la_inspeccion_durante_el_despacho_no_falla(self):
        self._borrar_inspeccion_en_despacho('instancia')

    def test_borrar_la_propiedad_durante_el_despacho_no_falla(self):
        self._borrar_inspeccion_en_despacho('propiedad')

    def _borrar_inspeccion_en_despacho(self, modo):
        # El despacho tiene bloqueado su evento y ya tomó el número del destino, pero aún no
        # creó la entrega (que apunta a la inspección). Django pone a NULL la inspección de
        # entregas y eventos antes de borrarla: si mira las entregas antes de esperar al
        # evento, la entrega recién confirmada rompería la clave ajena al borrar
        despacho = Despacho(self._evento())
        pausa = self._pausa()
        self._interceptar_secuencia(despues=pausa.parar)
        borrado = BorradoInspeccion(self.inspeccion, modo=modo)
        self._lanzar(despacho)
        self._esperar_pausa(pausa)
        self._lanzar(borrado)
        borrado.salida.set()
        self._esperar_bloqueado(borrado, por=despacho)
        pausa.seguir.set()
        self._terminar(despacho, borrado)

        self.assertEqual(len(despacho.entregas), 1)
        self.assertFalse(Inspeccion.objects.filter(pk=self.inspeccion.pk).exists())
        # La entrega y el evento se quedan, sin inspección: el cliente ya tiene su copia
        entrega = EntregaWebhook.objects.get()
        self.assertIsNone(entrega.inspeccion_id)
        self._assert_despachados(despacho.evento)
        despacho.evento.refresh_from_db()
        self.assertIsNone(despacho.evento.inspeccion_id)

    def test_borrar_el_usuario_antes_de_que_el_despacho_tome_el_destino_no_interbloquea(self):
        # El despacho bloquea evento → destino. Si el borrado del usuario bloqueara el destino
        # y luego esperara al evento, se cruzarían y Postgres abortaría a uno de los dos
        despacho = Despacho(self._evento())
        pausa = self._pausa()
        self._interceptar_secuencia(antes=pausa.parar)
        borrado = Borrado(self.destino, modo='usuario')
        self._lanzar(despacho)
        self._esperar_pausa(pausa)
        self._lanzar(borrado)
        borrado.salida.set()
        self._esperar_bloqueado(borrado, por=despacho)
        pausa.seguir.set()
        self._terminar(despacho, borrado)

        self.assertEqual(len(despacho.entregas), 1)
        self.assertFalse(User.objects.filter(pk=self.admin.pk).exists())
        self.assertFalse(EntregaWebhook.objects.exists())
        self.assertFalse(EventoSaliente.objects.exists())

    def test_si_el_despacho_tarda_demasiado_el_borrado_del_destino_se_rinde(self):
        self._borrado_que_se_rinde(Borrado(self.destino), WebhookDestino.objects.filter(pk=self.destino.pk))

    def test_si_el_despacho_tarda_demasiado_el_borrado_de_la_inspeccion_se_rinde(self):
        self._borrado_que_se_rinde(
            BorradoInspeccion(self.inspeccion), Inspeccion.objects.filter(pk=self.inspeccion.pk),
        )

    def _borrado_que_se_rinde(self, borrado, lo_borrado):
        # Un despacho colgado (aquí, parado con el evento y el destino bloqueados) no deja
        # esperando al borrado sin límite: pasado el tope se rinde sin borrar nada y la API
        # responde 503 con Retry-After. El despacho termina después sin problemas
        espera = patch('integraciones.signals.ESPERA_BORRADO_SEG', 0.3)
        espera.start()
        self.addCleanup(espera.stop)
        despacho = Despacho(self._evento())
        pausa = self._pausa()
        self._interceptar_secuencia(despues=pausa.parar)
        self._lanzar(despacho)
        self._esperar_pausa(pausa)
        self._lanzar(borrado)
        borrado.salida.set()
        borrado.join(PLAZO)
        self.assertFalse(borrado.is_alive(), 'El borrado siguió esperando pasado el tope')
        self.assertIsInstance(borrado.error, BorradoOcupado)
        pausa.seguir.set()
        self._terminar(despacho)

        self.assertTrue(lo_borrado.exists())
        self.assertEqual(len(despacho.entregas), 1)
        self._assert_despachados(despacho.evento)

    def test_el_tope_no_cambia_el_lock_timeout_del_resto_de_la_transaccion(self):
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SET LOCAL lock_timeout = '7s'")
            _bloquear_con_tope(DEFAULT_DB_ALIAS, WebhookDestino.objects.filter(pk=self.destino.pk), 'destino')
            cursor.execute('SHOW lock_timeout')
            self.assertEqual(cursor.fetchone()[0], '7s')

    # --- Admin de Django con bloqueos reales (tests_admin_borrado lo simula con un parche) ---

    def _admin_con_despacho_colgado(self):
        """Un superusuario en el cliente de pruebas y un despacho real parado con el evento y
        el destino bloqueados; el tope de espera del borrado, bajado para no esperar 5 s."""
        root = User.objects.create_superuser(username='root_conc', password='x', email='root@example.com')
        self.client.force_login(root)
        espera = patch('integraciones.signals.ESPERA_BORRADO_SEG', 0.3)
        espera.start()
        self.addCleanup(espera.stop)
        despacho = Despacho(self._evento())
        pausa = self._pausa()
        self._interceptar_secuencia(despues=pausa.parar)
        self._lanzar(despacho)
        self._esperar_pausa(pausa)
        return despacho, pausa

    def _assert_aviso_del_admin(self, respuesta, vuelta):
        self.assertEqual(respuesta.status_code, 302)
        self.assertEqual(respuesta['Location'], vuelta)
        avisos = [str(m) for m in get_messages(respuesta.wsgi_request)]
        self.assertEqual(avisos, [str(BorradoOcupado.default_detail)])
        # En la misma transacción que el borrado: si quedara, el historial diría que se borró
        self.assertFalse(LogEntry.objects.filter(action_flag=DELETION).exists())

    def test_el_admin_avisa_si_el_destino_esta_en_un_despacho_y_luego_lo_borra(self):
        despacho, pausa = self._admin_con_despacho_colgado()
        url = reverse('admin:integraciones_webhookdestino_delete', args=[self.destino.pk])

        self._assert_aviso_del_admin(self.client.post(url, {'post': 'yes'}), url)
        self.assertTrue(WebhookDestino.objects.filter(pk=self.destino.pk).exists())

        pausa.seguir.set()
        self._terminar(despacho)
        self._assert_despachados(despacho.evento)
        # La conexión del admin no quedó rota: al repetirlo, borra y lo anota una vez
        self.assertEqual(self.client.post(url, {'post': 'yes'}).status_code, 302)
        self.assertFalse(WebhookDestino.objects.filter(pk=self.destino.pk).exists())
        self.assertEqual(LogEntry.objects.filter(action_flag=DELETION).count(), 1)

    def test_el_admin_avisa_si_borra_en_bloque_una_inspeccion_en_un_despacho(self):
        despacho, pausa = self._admin_con_despacho_colgado()
        url = reverse('admin:inspecciones_inspeccion_changelist')
        datos = {'action': 'delete_selected', '_selected_action': [self.inspeccion.pk], 'post': 'yes'}

        self._assert_aviso_del_admin(self.client.post(url, datos), url)
        self.assertTrue(Inspeccion.objects.filter(pk=self.inspeccion.pk).exists())

        pausa.seguir.set()
        self._terminar(despacho)
        self.assertEqual(self.client.post(url, datos).status_code, 302)
        self.assertFalse(Inspeccion.objects.filter(pk=self.inspeccion.pk).exists())
        self.assertEqual(LogEntry.objects.filter(action_flag=DELETION).count(), 1)
