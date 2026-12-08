"""BorradoOcupado en el admin de Django: aviso y vuelta atrás, sin borrar nada ni dejar
en el historial un borrado que no pasó. Antes salía un 500.

La espera real al despacho se prueba en tests_concurrencia; aquí se simula con un parche.
"""
from unittest.mock import patch

from django.contrib.admin.models import DELETION, LogEntry
from django.contrib.messages import get_messages
from django.test import TransactionTestCase
from django.urls import reverse

from inspecciones.models import Inspeccion
from propiedades.models import Propiedad
from users.models import User

from .models import WebhookDestino
from .signals import BorradoOcupado


class AdminBorradoOcupadoTest(TransactionTestCase):
    """Transaccional: sin transacción exterior, como en producción; así se ve si queda
    escrito en el historial un borrado que no se hizo."""

    def setUp(self):
        self.root = User.objects.create_superuser(username='root', password='Pass1234!', email='r@example.com')
        self.client.force_login(self.root)
        self.prop = Propiedad.objects.create(owner=self.root, nombre='P', direccion='C')
        self.inspeccion = Inspeccion.objects.create(propiedad=self.prop)
        self.destino = WebhookDestino.objects.create(owner=self.root, url='https://a.example.com/hook')

    def _ocupado(self):
        parche = patch('integraciones.signals._bloquear_con_tope', side_effect=BorradoOcupado(5))
        parche.start()
        self.addCleanup(parche.stop)

    def _assert_aviso(self, respuesta, vuelta):
        self.assertEqual(respuesta.status_code, 302)
        self.assertEqual(respuesta['Location'], vuelta)
        avisos = [str(m) for m in get_messages(respuesta.wsgi_request)]
        self.assertEqual(avisos, [str(BorradoOcupado.default_detail)])
        self.assertFalse(LogEntry.objects.filter(action_flag=DELETION).exists())

    def test_borrar_un_destino_desde_su_ficha(self):
        self._ocupado()
        url = reverse('admin:integraciones_webhookdestino_delete', args=[self.destino.pk])
        self._assert_aviso(self.client.post(url, {'post': 'yes'}), url)
        self.assertTrue(WebhookDestino.objects.filter(pk=self.destino.pk).exists())

    def test_borrar_inspecciones_desde_el_listado(self):
        self._ocupado()
        url = reverse('admin:inspecciones_inspeccion_changelist')
        respuesta = self.client.post(url, {
            'action': 'delete_selected', '_selected_action': [self.inspeccion.pk], 'post': 'yes',
        })
        self._assert_aviso(respuesta, url)
        self.assertTrue(Inspeccion.objects.filter(pk=self.inspeccion.pk).exists())

    def test_borrar_una_propiedad_con_inspecciones(self):
        self._ocupado()
        url = reverse('admin:propiedades_propiedad_delete', args=[self.prop.pk])
        self._assert_aviso(self.client.post(url, {'post': 'yes'}), url)
        self.assertTrue(Inspeccion.objects.filter(pk=self.inspeccion.pk).exists())

    def test_sin_despacho_el_borrado_sigue_funcionando(self):
        url = reverse('admin:inspecciones_inspeccion_changelist')
        respuesta = self.client.post(url, {
            'action': 'delete_selected', '_selected_action': [self.inspeccion.pk], 'post': 'yes',
        })
        self.assertEqual(respuesta.status_code, 302)
        self.assertFalse(Inspeccion.objects.filter(pk=self.inspeccion.pk).exists())
        self.assertTrue(LogEntry.objects.filter(action_flag=DELETION).exists())

    def test_otros_errores_no_se_tapan(self):
        parche = patch('integraciones.signals._bloquear_con_tope', side_effect=RuntimeError('otro'))
        parche.start()
        self.addCleanup(parche.stop)
        url = reverse('admin:integraciones_webhookdestino_delete', args=[self.destino.pk])
        with self.assertRaises(RuntimeError):
            self.client.post(url, {'post': 'yes'})
        self.assertTrue(WebhookDestino.objects.filter(pk=self.destino.pk).exists())
