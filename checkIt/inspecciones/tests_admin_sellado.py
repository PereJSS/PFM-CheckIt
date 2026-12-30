"""ADR-005, punto 6: con la inspección completada, lo sellado no se toca desde el admin.

Lo declarado de cada foto (estancia, descripción, punto, capturada_en) va dentro del
manifiesto v2: editarlo o borrar la foto después rompería la verificación sin dejar rastro
en CheckIt. El checklist (PuntoInspeccion) ni siquiera está en el admin.
"""
from unittest.mock import patch

from django.contrib import admin
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from propiedades.models import Propiedad
from users.models import User

from propiedades.models import PlantillaChecklist

from .admin import EvidenciaAdmin
from .models import ChecklistInspeccion, Evidencia, Inspeccion, PuntoInspeccion
from .services.checklist import instanciar_checklist
from .tests import _make_image


class AdminSelladoTest(TestCase):
    def setUp(self):
        self.root = User.objects.create_superuser(username='root', password='Pass1234!', email='r@example.com')
        self.client.force_login(self.root)
        prop = Propiedad.objects.create(owner=self.root, nombre='P', direccion='C')
        self.completada = Inspeccion.objects.create(propiedad=prop)
        self.abierta = Inspeccion.objects.create(propiedad=prop)
        self.sellada = Evidencia.objects.create(
            inspeccion=self.completada, foto='evidencias/x.jpg', hash_sha256='a' * 64, estancia='Cocina',
        )
        self.libre = Evidencia.objects.create(inspeccion=self.abierta, foto='evidencias/y.jpg', hash_sha256='b' * 64)
        # update(): sin la señal, que congelaría el manifiesto (no hace falta aquí)
        Inspeccion.objects.filter(pk=self.completada.pk).update(estado=Inspeccion.Estado.COMPLETADA)

    def _url(self, accion, evidencia):
        return reverse(f'admin:inspecciones_evidencia_{accion}', args=[evidencia.pk])

    def test_evidencia_de_una_inspeccion_completada_se_ve_en_solo_lectura(self):
        respuesta = self.client.get(self._url('change', self.sellada))
        self.assertEqual(respuesta.status_code, 200)
        self.assertFalse(respuesta.context['has_change_permission'])
        self.assertFalse(respuesta.context['has_delete_permission'])

    def test_no_se_puede_cambiar_por_post(self):
        respuesta = self.client.post(self._url('change', self.sellada), {
            'inspeccion': self.completada.pk, 'estancia': 'Baño', 'hash_sha256': 'a' * 64,
        })
        self.assertEqual(respuesta.status_code, 403)
        self.sellada.refresh_from_db()
        self.assertEqual(self.sellada.estancia, 'Cocina')

    def test_moving_a_photo_locks_both_inspections_in_a_fixed_order(self):
        # Dos cambios cruzados (de A a B y de B a A) se quedarían esperando el uno al otro
        with CaptureQueriesContext(connection) as queries, transaction.atomic():
            EvidenciaAdmin._bloquear_abiertas(self.abierta.pk)
        locking = next(q['sql'] for q in queries if q['sql'].startswith('SELECT'))
        self.assertIn('ORDER BY "inspecciones_inspeccion"."id" ASC', locking)

    def test_no_se_puede_borrar(self):
        respuesta = self.client.post(self._url('delete', self.sellada), {'post': 'yes'})
        self.assertEqual(respuesta.status_code, 403)
        self.assertTrue(Evidencia.objects.filter(pk=self.sellada.pk).exists())

    def test_el_borrado_masivo_tampoco_la_borra(self):
        respuesta = self.client.post(reverse('admin:inspecciones_evidencia_changelist'), {
            'action': 'delete_selected', '_selected_action': [self.sellada.pk, self.libre.pk], 'post': 'yes',
        })
        # Django no borra nada si falta permiso sobre alguna de las seleccionadas
        self.assertEqual(respuesta.status_code, 403)
        self.assertEqual(Evidencia.objects.filter(pk__in=[self.sellada.pk, self.libre.pk]).count(), 2)

    def test_el_borrado_masivo_de_abiertas_si_funciona(self):
        respuesta = self.client.post(reverse('admin:inspecciones_evidencia_changelist'), {
            'action': 'delete_selected', '_selected_action': [self.libre.pk], 'post': 'yes',
        })
        self.assertEqual(respuesta.status_code, 302)
        self.assertFalse(Evidencia.objects.filter(pk=self.libre.pk).exists())

    def test_la_de_una_inspeccion_abierta_sigue_editable(self):
        respuesta = self.client.get(self._url('change', self.libre))
        self.assertTrue(respuesta.context['has_change_permission'])
        self.assertTrue(respuesta.context['has_delete_permission'])
        respuesta = self.client.post(self._url('change', self.libre), {
            'inspeccion': self.abierta.pk, 'estancia': 'Salón', 'hash_sha256': 'b' * 64,
            'capturada_en_0': '', 'capturada_en_1': '', 'tsa_timestamp_0': '', 'tsa_timestamp_1': '',
        })
        self.assertEqual(respuesta.status_code, 302, getattr(respuesta, 'context', None) and
                         respuesta.context['adminform'].form.errors)
        self.libre.refresh_from_db()
        self.assertEqual(self.libre.estancia, 'Salón')

    def _peticion(self):
        peticion = RequestFactory().post('/')
        peticion.user = self.root
        return peticion

    def test_si_se_completa_entre_el_formulario_y_el_guardado_no_entra(self):
        # El formulario se validó con la inspección abierta; al guardar ya está completada
        modelo_admin = admin.site._registry[Evidencia]
        Inspeccion.objects.filter(pk=self.abierta.pk).update(estado=Inspeccion.Estado.COMPLETADA)
        self.libre.estancia = 'Tarde'
        with self.assertRaises(PermissionDenied):
            modelo_admin.save_model(self._peticion(), self.libre, None, True)
        with self.assertRaises(PermissionDenied):
            modelo_admin.delete_model(self._peticion(), self.libre)
        with self.assertRaises(PermissionDenied):
            modelo_admin.delete_queryset(self._peticion(), Evidencia.objects.filter(pk=self.libre.pk))
        self.libre.refresh_from_db()
        self.assertIsNone(self.libre.estancia)

    def _formulario(self, inspeccion, instancia=None):
        modelo_admin = admin.site._registry[Evidencia]
        peticion = RequestFactory().get('/')
        peticion.user = self.root
        Formulario = modelo_admin.get_form(peticion, instancia)
        return Formulario(
            data={'inspeccion': inspeccion.pk, 'hash_sha256': 'c' * 64},
            files={'foto': _make_image()}, instance=instancia,
        )

    def test_no_se_anaden_evidencias_a_una_inspeccion_completada(self):
        formulario = self._formulario(self.completada)
        self.assertFalse(formulario.is_valid())
        self.assertIn('inspeccion', formulario.errors)

    def test_no_se_mueve_una_evidencia_a_una_inspeccion_completada(self):
        formulario = self._formulario(self.completada, instancia=self.libre)
        self.assertFalse(formulario.is_valid())
        self.assertIn('inspeccion', formulario.errors)

    def test_en_una_inspeccion_abierta_el_formulario_vale(self):
        formulario = self._formulario(self.abierta)
        self.assertTrue(formulario.is_valid(), formulario.errors)

    def test_la_inspeccion_completada_entera_si_se_puede_borrar(self):
        # Acto explícito y visible (el verificador pasa a dar 404), no un retoque silencioso
        # de lo sellado. La política de borrado la fijará la tarea de retención (E2)
        respuesta = self.client.post(
            reverse('admin:inspecciones_inspeccion_delete', args=[self.completada.pk]), {'post': 'yes'},
        )
        self.assertEqual(respuesta.status_code, 302)
        self.assertFalse(Inspeccion.objects.filter(pk=self.completada.pk).exists())
        self.assertFalse(Evidencia.objects.filter(pk=self.sellada.pk).exists())

    def test_la_inspeccion_completada_con_checklist_tambien_se_puede_borrar(self):
        plantilla = PlantillaChecklist.objects.create(owner=self.root, nombre='Piso', estructura={
            'estancias': [{'nombre': 'Cocina', 'puntos': [{'texto': 'Horno'}]}],
        })
        instanciar_checklist(self.completada, plantilla)
        respuesta = self.client.post(
            reverse('admin:inspecciones_inspeccion_delete', args=[self.completada.pk]), {'post': 'yes'},
        )
        self.assertEqual(respuesta.status_code, 302)
        self.assertFalse(Inspeccion.objects.filter(pk=self.completada.pk).exists())
        self.assertFalse(ChecklistInspeccion.objects.filter(inspeccion_id=self.completada.pk).exists())

    def test_completar_desde_el_admin_lo_que_no_cabe_da_error_y_no_500(self):
        Evidencia.objects.filter(pk=self.libre.pk).update(descripcion='x' * 200)
        modelo_admin = admin.site._registry[Inspeccion]
        peticion = self._peticion()
        Formulario = modelo_admin.get_form(peticion, self.abierta)
        datos = {campo: getattr(self.abierta, campo + '_id', getattr(self.abierta, campo, None))
                 for campo in Formulario.base_fields}
        datos = {k: v for k, v in datos.items() if v is not None}
        datos['estado'] = Inspeccion.Estado.COMPLETADA
        with patch('inspecciones.services.verificador_paquete.MAX_BYTES_HOJA', 100):
            formulario = Formulario(data=datos, instance=self.abierta)
            self.assertFalse(formulario.is_valid())
        self.assertIn('demasiado largos', str(formulario.errors['estado']))

    def test_sin_permiso_de_borrar_evidencias_no_se_borra_la_inspeccion(self):
        staff = User.objects.create_user(username='staff', password='Pass1234!', is_staff=True)
        staff.user_permissions.add(*Permission.objects.filter(codename__in=(
            'view_inspeccion', 'delete_inspeccion', 'view_evidencia',
        )))
        self.client.force_login(staff)
        respuesta = self.client.post(
            reverse('admin:inspecciones_inspeccion_delete', args=[self.completada.pk]), {'post': 'yes'},
        )
        # Por la evidencia sellada, no porque falte el permiso de la inspección
        self.assertEqual(respuesta.status_code, 403)
        self.assertTrue(Inspeccion.objects.filter(pk=self.completada.pk).exists())

    def test_el_checklist_no_se_edita_desde_el_admin(self):
        self.assertFalse(admin.site.is_registered(PuntoInspeccion))
        checklist_admin = admin.site._registry[ChecklistInspeccion]
        self.assertFalse(checklist_admin.has_change_permission(None))
        self.assertFalse(checklist_admin.has_delete_permission(None))
