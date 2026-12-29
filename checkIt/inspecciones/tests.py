import hashlib
import os
import re
import tempfile
from datetime import datetime, timedelta
from io import BytesIO
from unittest.mock import patch, MagicMock

from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.storage import InMemoryStorage, default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from PIL import Image
from rest_framework import status
from rest_framework.test import APITestCase

from propiedades.models import Propiedad
from users.models import User
from .models import Evidencia, Inspeccion


def _make_image(name='test.jpg'):
    buf = BytesIO()
    Image.new('RGB', (100, 100), color=(100, 150, 200)).save(buf, format='JPEG')
    buf.seek(0)
    return SimpleUploadedFile(name, buf.read(), content_type='image/jpeg')


# ---------------------------------------------------------------------------
# Model tests
# ---------------------------------------------------------------------------

class InspeccionModelTest(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username='admin', password='Pass1234!', role=User.Role.ADMIN
        )
        self.operario = User.objects.create_user(
            username='op', password='Pass1234!', role=User.Role.OPERARIO
        )
        self.prop = Propiedad.objects.create(
            owner=self.admin, nombre='Prop', direccion='Calle 1'
        )
        self.inspeccion = Inspeccion.objects.create(
            propiedad=self.prop, operario=self.operario
        )

    def test_default_estado_is_pendiente(self):
        self.assertEqual(self.inspeccion.estado, Inspeccion.Estado.PENDIENTE)

    def test_estado_display_pendiente(self):
        self.assertEqual(self.inspeccion.estado_display(), 'Pendiente')

    def test_str_contains_inspeccion(self):
        self.assertIn('Inspección', str(self.inspeccion))


class EvidenciaModelTest(TestCase):
    def setUp(self):
        admin = User.objects.create_user(
            username='admin', password='Pass1234!', role=User.Role.ADMIN
        )
        op = User.objects.create_user(
            username='op', password='Pass1234!', role=User.Role.OPERARIO
        )
        prop = Propiedad.objects.create(owner=admin, nombre='P', direccion='C')
        self.inspeccion = Inspeccion.objects.create(propiedad=prop, operario=op)
        self.evidencia = Evidencia.objects.create(
            inspeccion=self.inspeccion,
            foto=SimpleUploadedFile('t.jpg', b'img', content_type='image/jpeg'),
        )

    def test_str_contains_evidencia_text(self):
        self.assertIn('Evidencia', str(self.evidencia))


# ---------------------------------------------------------------------------
# InspeccionViewSet tests
# ---------------------------------------------------------------------------

class InspeccionViewSetTest(APITestCase):
    URL = '/api/v1/inspecciones/'

    def setUp(self):
        self.admin1 = User.objects.create_user(
            username='admin1', password='Pass1234!', role=User.Role.ADMIN
        )
        self.admin2 = User.objects.create_user(
            username='admin2', password='Pass1234!', role=User.Role.ADMIN
        )
        self.op1 = User.objects.create_user(
            username='op1', password='Pass1234!', role=User.Role.OPERARIO, administrador=self.admin1,
        )
        self.op2 = User.objects.create_user(
            username='op2', password='Pass1234!', role=User.Role.OPERARIO, administrador=self.admin2,
        )
        self.prop1 = Propiedad.objects.create(
            owner=self.admin1, nombre='Prop1', direccion='C1'
        )
        self.prop2 = Propiedad.objects.create(
            owner=self.admin2, nombre='Prop2', direccion='C2'
        )
        self.insp1 = Inspeccion.objects.create(propiedad=self.prop1, operario=self.op1)
        self.insp2 = Inspeccion.objects.create(propiedad=self.prop2, operario=self.op2)

    # --- Create ---

    def test_admin_creates_inspection(self):
        self.client.force_authenticate(user=self.admin1)
        response = self.client.post(self.URL, {
            'propiedad': self.prop1.pk, 'operario': self.op1.pk
        })
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    def test_operario_cannot_create_inspection(self):
        self.client.force_authenticate(user=self.op1)
        response = self.client.post(self.URL, {
            'propiedad': self.prop1.pk, 'operario': self.op1.pk
        })
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_admin_cannot_create_for_other_admins_property(self):
        self.client.force_authenticate(user=self.admin1)
        response = self.client.post(self.URL, {
            'propiedad': self.prop2.pk, 'operario': self.op1.pk
        })
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_admin_cannot_assign_another_admin_as_operario(self):
        self.client.force_authenticate(user=self.admin1)
        response = self.client.post(self.URL, {
            'propiedad': self.prop1.pk, 'operario': self.admin2.pk
        })
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_admin_no_puede_asignar_un_operario_de_otro_cliente_al_crear(self):
        self.client.force_authenticate(user=self.admin1)
        response = self.client.post(self.URL, {'propiedad': self.prop1.pk, 'operario': self.op2.pk})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Inspeccion.objects.filter(operario=self.op2, propiedad=self.prop1).exists())

    def test_admin_no_puede_reasignar_a_un_operario_de_otro_cliente(self):
        self.client.force_authenticate(user=self.admin1)
        response = self.client.patch(f'{self.URL}{self.insp1.pk}/', {'operario': self.op2.pk})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.insp1.refresh_from_db()
        self.assertEqual(self.insp1.operario, self.op1)

    def test_admin_no_puede_asignar_un_operario_sin_administrador(self):
        huerfano = User.objects.create_user(username='huerfano', password='x', role=User.Role.OPERARIO)
        self.client.force_authenticate(user=self.admin1)
        response = self.client.post(self.URL, {'propiedad': self.prop1.pk, 'operario': huerfano.pk})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    # --- Operarios dados de baja (6 nov): no se les asigna nada nuevo ---

    def _baja(self, operario):
        User.objects.filter(pk=operario.pk).update(is_active=False)

    def test_no_se_crea_una_inspeccion_para_un_operario_dado_de_baja(self):
        self._baja(self.op1)
        self.client.force_authenticate(user=self.admin1)
        response = self.client.post(self.URL, {'propiedad': self.prop1.pk, 'operario': self.op1.pk}, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_no_se_reasigna_a_un_operario_dado_de_baja(self):
        otro = User.objects.create_user(
            username='op1b', password='x', role=User.Role.OPERARIO, administrador=self.admin1, is_active=False
        )
        self.client.force_authenticate(user=self.admin1)
        response = self.client.patch(f'{self.URL}{self.insp1.pk}/', {'operario': otro.pk}, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.insp1.refresh_from_db()
        self.assertEqual(self.insp1.operario, self.op1)

    def test_la_inspeccion_de_un_operario_dado_de_baja_sigue_editable(self):
        self._baja(self.op1)
        self.client.force_authenticate(user=self.admin1)
        url = f'{self.URL}{self.insp1.pk}/'
        self.assertEqual(self.client.patch(url, {'estado': 'EN_PROGRESO'}, format='json').status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.patch(url, {'operario': self.op1.pk}, format='json').status_code, status.HTTP_200_OK)

    # --- Inspecciones cruzadas (datos anteriores al 5 nov): hay que reasignarlas para editarlas ---

    def _cruzada(self, operario):
        Inspeccion.objects.filter(pk=self.insp1.pk).update(operario=operario)
        self.client.force_authenticate(user=self.admin1)
        return f'{self.URL}{self.insp1.pk}/'

    def test_reenviar_el_mismo_operario_sin_administrador_da_400(self):
        huerfano = User.objects.create_user(username='huerfano', password='x', role=User.Role.OPERARIO)
        url = self._cruzada(huerfano)
        response = self.client.patch(url, {'operario': huerfano.pk}, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_editar_una_inspeccion_con_operario_de_otro_cliente_da_400(self):
        url = self._cruzada(self.op2)
        response = self.client.patch(url, {'estado': 'EN_PROGRESO'}, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('reasígnala', response.data['error'])
        self.insp1.refresh_from_db()
        self.assertEqual(self.insp1.estado, Inspeccion.Estado.PENDIENTE)
        self.assertEqual(self.insp1.operario, self.op2)

    def test_put_con_operario_de_otro_cliente_tambien_da_400(self):
        url = self._cruzada(self.op2)
        response = self.client.put(url, {'propiedad': self.prop1.pk, 'operario': self.op2.pk}, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_reasignar_a_un_operario_propio_arregla_la_cruzada(self):
        url = self._cruzada(self.op2)
        response = self.client.patch(url, {'operario': self.op1.pk, 'estado': 'EN_PROGRESO'}, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.insp1.refresh_from_db()
        self.assertEqual(self.insp1.operario, self.op1)
        self.assertEqual(self.insp1.estado, Inspeccion.Estado.EN_PROGRESO)

    def test_quitar_el_operario_ajeno_esta_permitido(self):
        url = self._cruzada(self.op2)
        response = self.client.patch(url, {'operario': None}, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.insp1.refresh_from_db()
        self.assertIsNone(self.insp1.operario)

    def test_inspeccion_sin_operario_sigue_editable(self):
        """Las que crea un PMS llegan sin operario: el administrador las asigna después."""
        url = self._cruzada(None)
        response = self.client.patch(url, {'estado': 'EN_PROGRESO'}, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_el_operario_ajeno_aun_puede_completarla(self):
        Inspeccion.objects.filter(pk=self.insp1.pk).update(operario=self.op2)
        self.client.force_authenticate(user=self.op2)
        response = self.client.patch(f'{self.URL}{self.insp1.pk}/', {'estado': 'COMPLETADA'}, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    # --- List ---

    def test_admin_sees_only_own_inspections(self):
        self.client.force_authenticate(user=self.admin1)
        response = self.client.get(self.URL)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]['id'], self.insp1.pk)

    def test_operario_sees_only_assigned_inspections(self):
        self.client.force_authenticate(user=self.op1)
        response = self.client.get(self.URL)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]['id'], self.insp1.pk)

    def test_unauthenticated_returns_401(self):
        response = self.client.get(self.URL)
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    # --- Partial update ---

    def test_operario_marks_inspection_completada(self):
        self.client.force_authenticate(user=self.op1)
        response = self.client.patch(
            f'{self.URL}{self.insp1.pk}/', {'estado': 'COMPLETADA'}
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.insp1.refresh_from_db()
        self.assertEqual(self.insp1.estado, Inspeccion.Estado.COMPLETADA)

    def test_operario_cannot_change_fields_other_than_estado(self):
        self.client.force_authenticate(user=self.op1)
        response = self.client.patch(
            f'{self.URL}{self.insp1.pk}/', {'propiedad': self.prop2.pk}
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_operario_cannot_set_estado_to_pendiente(self):
        self.client.force_authenticate(user=self.op1)
        response = self.client.patch(
            f'{self.URL}{self.insp1.pk}/', {'estado': 'PENDIENTE'}
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_operario_cannot_update_other_operarios_inspection(self):
        self.client.force_authenticate(user=self.op1)
        response = self.client.patch(
            f'{self.URL}{self.insp2.pk}/', {'estado': 'COMPLETADA'}
        )
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_admin_updates_own_inspection(self):
        self.client.force_authenticate(user=self.admin1)
        response = self.client.patch(
            f'{self.URL}{self.insp1.pk}/', {'operario': self.op1.pk}
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_admin_cannot_update_other_admins_inspection(self):
        self.client.force_authenticate(user=self.admin1)
        response = self.client.patch(
            f'{self.URL}{self.insp2.pk}/', {'estado': 'COMPLETADA'}
        )
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    # --- Delete ---

    def test_admin_deletes_own_inspection(self):
        self.client.force_authenticate(user=self.admin1)
        response = self.client.delete(f'{self.URL}{self.insp1.pk}/')
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)

    def test_admin_cannot_delete_other_admins_inspection(self):
        self.client.force_authenticate(user=self.admin1)
        response = self.client.delete(f'{self.URL}{self.insp2.pk}/')
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_operario_cannot_delete_inspection(self):
        self.client.force_authenticate(user=self.op1)
        response = self.client.delete(f'{self.URL}{self.insp1.pk}/')
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)


# ---------------------------------------------------------------------------
# Evidence upload tests
# ---------------------------------------------------------------------------

class UploadEvidenceTest(APITestCase):
    def setUp(self):
        cache.clear()  # el límite de subidas por usuario cuenta en caché
        self.admin = User.objects.create_user(
            username='admin', password='Pass1234!', role=User.Role.ADMIN
        )
        self.op = User.objects.create_user(
            username='op', password='Pass1234!', role=User.Role.OPERARIO, administrador=self.admin
        )
        self.other_op = User.objects.create_user(
            username='op2', password='Pass1234!', role=User.Role.OPERARIO
        )
        self.prop = Propiedad.objects.create(
            owner=self.admin, nombre='Prop', direccion='C1'
        )
        self.insp = Inspeccion.objects.create(propiedad=self.prop, operario=self.op)

    def _url(self, pk):
        return f'/api/v1/inspecciones/{pk}/evidencias/'

    @patch('inspecciones.views.solicitar_sello_tiempo', return_value=None)
    def test_admin_dueno_sube_a_una_inspeccion_de_su_operario(self, _mock_tsa):
        self.client.force_authenticate(user=self.admin)
        response = self.client.post(self._url(self.insp.pk), {'foto': _make_image()}, format='multipart')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    @patch('inspecciones.views.solicitar_sello_tiempo', return_value=None)
    def test_admin_no_sube_a_una_cruzada_sin_reasignarla(self, _mock_tsa):
        Inspeccion.objects.filter(pk=self.insp.pk).update(operario=self.other_op)
        self.client.force_authenticate(user=self.admin)
        response = self.client.post(self._url(self.insp.pk), {'foto': _make_image()}, format='multipart')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('reasígnala', response.data['error'])
        self.assertEqual(Evidencia.objects.count(), 0)

    @patch('inspecciones.views.solicitar_sello_tiempo', return_value=None)
    def test_el_operario_de_una_cruzada_aun_sube_fotos(self, _mock_tsa):
        Inspeccion.objects.filter(pk=self.insp.pk).update(operario=self.other_op)
        self.client.force_authenticate(user=self.other_op)
        response = self.client.post(self._url(self.insp.pk), {'foto': _make_image()}, format='multipart')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    @patch('inspecciones.views.solicitar_sello_tiempo', return_value=None)
    def test_assigned_operario_uploads_evidence(self, _mock_tsa):
        self.client.force_authenticate(user=self.op)
        response = self.client.post(
            self._url(self.insp.pk),
            {'foto': _make_image(), 'descripcion': 'Pared dañada'},
            format='multipart',
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(Evidencia.objects.count(), 1)

    @override_settings(STORAGES={'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'}})
    @patch('inspecciones.views.solicitar_sello_tiempo', return_value=None)
    def test_la_foto_se_guarda_con_un_nombre_del_servidor_y_no_del_cliente(self, _mock_tsa):
        """La extensión sale del content_type validado: el nombre del cliente no se valida."""
        self.client.force_authenticate(user=self.op)
        for del_cliente in ('IMG 0001 cocina.JPG', 'pagina.html', 'x.exe', 'sin_extension', 'a' * 40 + '.' + 'b' * 80):
            with self.subTest(del_cliente=del_cliente):
                respuesta = self.client.post(
                    self._url(self.insp.pk), {'foto': _make_image(del_cliente), 'descripcion': del_cliente},
                    format='multipart',
                )
                self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)
                nombre = Evidencia.objects.latest('pk').foto.name
                self.assertRegex(nombre, rf'^evidencias/{self.insp.pk}/[0-9a-f]{{32}}\.jpg$')

    def test_sin_content_type_solo_se_acepta_una_extension_de_imagen_conocida(self):
        from .models import ruta_evidencia
        evidencia = Evidencia(inspeccion=self.insp)
        casos = {'foto.JPEG': '.jpg', 'foto.png': '.png', 'foto.html': '', 'foto': ''}
        for del_cliente, extension in casos.items():
            with self.subTest(del_cliente=del_cliente):
                self.assertRegex(
                    ruta_evidencia(evidencia, del_cliente),
                    rf'^evidencias/{self.insp.pk}/[0-9a-f]{{32}}{re.escape(extension)}$',
                )

    def test_sin_inspeccion_no_se_inventa_una_ruta(self):
        from .models import ruta_evidencia
        with self.assertRaises(ValueError):
            ruta_evidencia(Evidencia(), 'foto.jpg')

    @override_settings(STORAGES={'default': {'BACKEND': 'inspecciones.tests.StorageWorm'}})
    @patch('inspecciones.views.solicitar_sello_tiempo', return_value=None)
    def test_dos_fotos_con_el_mismo_nombre_no_chocan_en_un_bucket_bloqueado(self, _mock_tsa):
        """En R2 con WORM, escribir sobre un nombre existente da 409: el nombre no puede
        depender de exists() (HEAD y PUT no son atómicos) ni del que manda el cliente."""
        self.client.force_authenticate(user=self.op)
        with patch.object(StorageWorm, 'get_available_name', side_effect=lambda nombre, max_length=None: nombre):
            for descripcion in ('una', 'otra'):  # idénticas serían un reenvío
                respuesta = self.client.post(
                    self._url(self.insp.pk), {'foto': _make_image(), 'descripcion': descripcion}, format='multipart',
                )
                self.assertEqual(respuesta.status_code, status.HTTP_201_CREATED)
        nombres = set(Evidencia.objects.values_list('foto', flat=True))
        self.assertEqual(len(nombres), 2)

    @patch('inspecciones.views.solicitar_sello_tiempo', return_value=None)
    def test_hash_stored_and_tsa_called_when_hash_provided(self, mock_tsa):
        self.client.force_authenticate(user=self.op)
        foto = _make_image()
        test_hash = hashlib.sha256(foto.read()).hexdigest()
        foto.seek(0)
        response = self.client.post(
            self._url(self.insp.pk),
            {'foto': foto, 'hash_sha256': test_hash.upper()},
            format='multipart',
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        evidencia = Evidencia.objects.first()
        self.assertEqual(evidencia.hash_sha256, test_hash)
        mock_tsa.assert_called_once_with(test_hash)

    @patch('inspecciones.views.solicitar_sello_tiempo', return_value=None)
    def test_hash_que_no_coincide_con_la_foto_se_rechaza(self, mock_tsa):
        self.client.force_authenticate(user=self.op)
        response = self.client.post(
            self._url(self.insp.pk),
            {'foto': _make_image(), 'hash_sha256': 'a' * 64},
            format='multipart',
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Evidencia.objects.exists())
        mock_tsa.assert_not_called()

    @patch('inspecciones.views.solicitar_sello_tiempo', return_value=None)
    def test_hash_enviado_como_archivo_da_400(self, mock_tsa):
        self.client.force_authenticate(user=self.op)
        response = self.client.post(
            self._url(self.insp.pk),
            {'foto': _make_image(), 'hash_sha256': SimpleUploadedFile('h.txt', b'a' * 64)},
            format='multipart',
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        mock_tsa.assert_not_called()

    @patch('inspecciones.views.solicitar_sello_tiempo', return_value=None)
    def test_sin_hash_el_servidor_lo_calcula_y_lo_sella(self, mock_tsa):
        self.client.force_authenticate(user=self.op)
        foto = _make_image()
        esperado = hashlib.sha256(foto.read()).hexdigest()
        foto.seek(0)
        self.client.post(self._url(self.insp.pk), {'foto': foto}, format='multipart')
        self.assertEqual(Evidencia.objects.get().hash_sha256, esperado)
        mock_tsa.assert_called_once_with(esperado)

    @patch('inspecciones.views.solicitar_sello_tiempo', return_value=None)
    def test_la_foto_guardada_es_la_del_hash(self, _):
        self.client.force_authenticate(user=self.op)
        self.client.post(self._url(self.insp.pk), {'foto': _make_image()}, format='multipart')
        evidencia = Evidencia.objects.get()
        with evidencia.foto.open('rb') as f:
            self.assertEqual(hashlib.sha256(f.read()).hexdigest(), evidencia.hash_sha256)

    def test_invalid_mime_type_rejected(self):
        self.client.force_authenticate(user=self.op)
        fake_pdf = SimpleUploadedFile('doc.pdf', b'%PDF-fake', content_type='application/pdf')
        response = self.client.post(
            self._url(self.insp.pk), {'foto': fake_pdf}, format='multipart'
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_file_too_large_rejected(self):
        self.client.force_authenticate(user=self.op)
        big = SimpleUploadedFile('big.jpg', b'x' * (9 * 1024 * 1024), content_type='image/jpeg')
        response = self.client.post(
            self._url(self.insp.pk), {'foto': big}, format='multipart'
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_missing_foto_returns_400(self):
        self.client.force_authenticate(user=self.op)
        response = self.client.post(
            self._url(self.insp.pk), {'descripcion': 'No image'}, format='multipart'
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_unassigned_operario_cannot_upload(self):
        # Returns 404 (not 403) — IDOR prevention: don't reveal the object exists
        self.client.force_authenticate(user=self.other_op)
        response = self.client.post(
            self._url(self.insp.pk), {'foto': _make_image()}, format='multipart'
        )
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_unauthenticated_cannot_upload(self):
        response = self.client.post(
            self._url(self.insp.pk), {'foto': _make_image()}, format='multipart'
        )
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)


# ---------------------------------------------------------------------------
# Claim report tests
# ---------------------------------------------------------------------------

class ClaimReportTest(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username='admin', password='Pass1234!', role=User.Role.ADMIN
        )
        self.other_admin = User.objects.create_user(
            username='admin2', password='Pass1234!', role=User.Role.ADMIN
        )
        self.op = User.objects.create_user(
            username='op', password='Pass1234!', role=User.Role.OPERARIO
        )
        self.prop = Propiedad.objects.create(
            owner=self.admin, nombre='Prop', direccion='C1'
        )
        self.insp = Inspeccion.objects.create(propiedad=self.prop, operario=self.op)

    def _url(self, pk):
        return f'/api/v1/inspecciones/{pk}/claim-report/'

    @patch('inspecciones.tasks.generar_pdf_async')
    def test_claim_report_triggers_task_returns_202(self, mock_task):
        mock_task.delay.return_value = MagicMock(id='test-task-id')
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(self._url(self.insp.pk))
        self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED)
        self.assertEqual(response.data['task_id'], 'test-task-id')
        mock_task.delay.assert_called_once_with(self.insp.pk)

    def test_claim_report_returns_file_when_listo(self):
        self.insp.pdf_estado = Inspeccion.PdfEstado.LISTO
        self.insp.pdf_ruta = default_storage.save('informes/prueba.pdf', ContentFile(b'%PDF-1.4 signed'))
        self.insp.save()
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(self._url(self.insp.pk))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(b''.join(response.streaming_content), b'%PDF-1.4 signed')

    @patch('inspecciones.tasks.generar_pdf_async')
    def test_claim_report_regenera_si_el_pdf_ya_no_existe(self, mock_task):
        # Un PDF de antes de pasar a S3 (ruta local de un disco que ya no existe)
        mock_task.delay.return_value = MagicMock(id='t')
        self.insp.pdf_estado = Inspeccion.PdfEstado.LISTO
        self.insp.pdf_ruta = '/tmp/no-existe/Reclamacion_Fianza_1_Firmada.pdf'
        self.insp.save()
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(self._url(self.insp.pk))
        self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED)
        mock_task.delay.assert_called_once_with(self.insp.pk)

    @patch('inspecciones.tasks.generar_pdf_async')
    def test_claim_report_no_pisa_un_listo_de_un_worker_rapido(self, mock_task):
        # El worker termina antes de que la vista vuelva de encolar
        def worker_rapido(pk):
            Inspeccion.objects.filter(pk=pk).update(pdf_estado=Inspeccion.PdfEstado.LISTO)
            return MagicMock(id='t')
        mock_task.delay.side_effect = worker_rapido
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(self._url(self.insp.pk))
        self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED)
        self.insp.refresh_from_db()
        self.assertEqual(self.insp.pdf_estado, Inspeccion.PdfEstado.LISTO)

    @patch('inspecciones.tasks.generar_pdf_async')
    def test_claim_report_no_encola_si_otra_peticion_ya_reservo(self, mock_task):
        mock_task.delay.return_value = MagicMock(id='t')
        self.insp.pdf_estado = Inspeccion.PdfEstado.LISTO
        self.insp.pdf_ruta = '/tmp/no-existe/Reclamacion_Fianza_1_Firmada.pdf'
        self.insp.save()

        # Otra petición pasa a GENERANDO entre la lectura y la reserva
        def otra_peticion_gana(inspeccion):
            Inspeccion.objects.filter(pk=inspeccion.pk).update(pdf_estado=Inspeccion.PdfEstado.GENERANDO)
            return None
        self.client.force_authenticate(user=self.admin)
        with patch('inspecciones.services.almacen.abrir_pdf', side_effect=otra_peticion_gana):
            response = self.client.get(self._url(self.insp.pk))
        self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED)
        self.assertNotIn('task_id', response.data)
        self.assertEqual(response.data['estado'], Inspeccion.PdfEstado.GENERANDO)
        mock_task.delay.assert_not_called()
        self.insp.refresh_from_db()
        self.assertEqual(self.insp.pdf_estado, Inspeccion.PdfEstado.GENERANDO)

    @patch('inspecciones.tasks.generar_pdf_async')
    def test_claim_report_sin_broker_devuelve_503_y_no_queda_generando(self, mock_task):
        mock_task.delay.side_effect = ConnectionError('broker caído')
        self.client.force_authenticate(user=self.admin)
        with self.assertLogs('inspecciones.views', level='WARNING'):
            response = self.client.get(self._url(self.insp.pk))
        self.assertEqual(response.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.insp.refresh_from_db()
        self.assertEqual(self.insp.pdf_estado, Inspeccion.PdfEstado.PENDIENTE)

    @patch('inspecciones.tasks.generar_pdf_async')
    def test_claim_report_sin_broker_vuelve_a_error(self, mock_task):
        mock_task.delay.side_effect = ConnectionError('broker caído')
        self.insp.pdf_estado = Inspeccion.PdfEstado.ERROR
        self.insp.save()
        self.client.force_authenticate(user=self.admin)
        with self.assertLogs('inspecciones.views', level='WARNING'):
            response = self.client.get(self._url(self.insp.pk))
        self.assertEqual(response.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.insp.refresh_from_db()
        self.assertEqual(self.insp.pdf_estado, Inspeccion.PdfEstado.ERROR)

    def test_claim_report_returns_202_when_generando(self):
        self.insp.pdf_estado = Inspeccion.PdfEstado.GENERANDO
        self.insp.pdf_generando_desde = timezone.now() - timedelta(minutes=1)
        self.insp.save()
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(self._url(self.insp.pk))
        self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED)
        self.assertNotIn('task_id', response.data)

    @patch('inspecciones.tasks.generar_pdf_async')
    def test_claim_report_reencola_un_generando_caducado(self, mock_task):
        # El worker murió (SIGKILL, time_limit, reinicio) sin pasar por el except
        mock_task.delay.return_value = MagicMock(id='t')
        self.insp.pdf_estado = Inspeccion.PdfEstado.GENERANDO
        self.insp.pdf_generando_desde = timezone.now() - timedelta(minutes=30)
        self.insp.save()
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(self._url(self.insp.pk))
        self.assertEqual(response.data['task_id'], 't')
        mock_task.delay.assert_called_once_with(self.insp.pk)
        self.insp.refresh_from_db()
        self.assertGreater(self.insp.pdf_generando_desde, timezone.now() - timedelta(minutes=1))

    @patch('inspecciones.tasks.generar_pdf_async')
    def test_claim_report_reencola_un_generando_sin_fecha(self, mock_task):
        # Filas de antes de pdf_generando_desde
        mock_task.delay.return_value = MagicMock(id='t')
        Inspeccion.objects.filter(pk=self.insp.pk).update(pdf_estado=Inspeccion.PdfEstado.GENERANDO)
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(self._url(self.insp.pk))
        self.assertEqual(response.data['task_id'], 't')
        mock_task.delay.assert_called_once_with(self.insp.pk)

    @patch('inspecciones.tasks.generar_pdf_async')
    def test_claim_report_sin_broker_restaura_la_fecha_anterior(self, mock_task):
        mock_task.delay.side_effect = ConnectionError('broker caído')
        desde = timezone.now() - timedelta(minutes=30)
        self.insp.pdf_estado = Inspeccion.PdfEstado.GENERANDO
        self.insp.pdf_generando_desde = desde
        self.insp.save()
        self.client.force_authenticate(user=self.admin)
        with self.assertLogs('inspecciones.views', level='WARNING'):
            response = self.client.get(self._url(self.insp.pk))
        self.assertEqual(response.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.insp.refresh_from_db()
        # Sigue caducado: la próxima petición puede volver a intentarlo
        self.assertEqual(self.insp.pdf_generando_desde, desde)

    def test_other_admin_cannot_download_report(self):
        self.client.force_authenticate(user=self.other_admin)
        response = self.client.get(self._url(self.insp.pk))
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_operario_cannot_download_report(self):
        self.client.force_authenticate(user=self.op)
        response = self.client.get(self._url(self.insp.pk))
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_unauthenticated_cannot_download_report(self):
        response = self.client.get(self._url(self.insp.pk))
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)


# ---------------------------------------------------------------------------
# Claim report status tests
# ---------------------------------------------------------------------------

class ClaimReportStatusTest(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username='admin', password='Pass1234!', role=User.Role.ADMIN
        )
        self.other_admin = User.objects.create_user(
            username='admin2', password='Pass1234!', role=User.Role.ADMIN
        )
        self.op = User.objects.create_user(
            username='op', password='Pass1234!', role=User.Role.OPERARIO
        )
        self.prop = Propiedad.objects.create(
            owner=self.admin, nombre='Prop', direccion='C1'
        )
        self.insp = Inspeccion.objects.create(propiedad=self.prop, operario=self.op)

    def _url(self, pk):
        return f'/api/v1/inspecciones/{pk}/claim-report-status/'

    def test_status_pendiente_by_default(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(self._url(self.insp.pk))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['estado'], Inspeccion.PdfEstado.PENDIENTE)
        self.assertFalse(response.data['pdf_listo'])

    def test_status_listo_when_pdf_ready(self):
        self.insp.pdf_estado = Inspeccion.PdfEstado.LISTO
        self.insp.save()
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(self._url(self.insp.pk))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data['pdf_listo'])

    def test_a_foreign_report_looks_like_a_missing_one(self):
        # Un 403 diría qué números de inspección existen
        stranger = User.objects.create_user(username='op2', password='Pass1234!', role=User.Role.OPERARIO)
        for user in (self.other_admin, stranger):
            self.client.force_authenticate(user=user)
            for action in ('claim-report', 'claim-report-status'):
                with self.subTest(user=user.username, action=action):
                    foreign, missing = (
                        self.client.get(f'/api/v1/inspecciones/{pk}/{action}/') for pk in (self.insp.pk, 999999)
                    )
                    self.assertEqual(foreign.status_code, status.HTTP_404_NOT_FOUND)
                    self.assertEqual(foreign.data, missing.data)

    def test_the_assigned_operario_gets_403(self):
        self.client.force_authenticate(user=self.op)
        for action in ('claim-report', 'claim-report-status'):
            response = self.client.get(f'/api/v1/inspecciones/{self.insp.pk}/{action}/')
            self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN, action)

    def test_status_unauthenticated_gets_401(self):
        response = self.client.get(self._url(self.insp.pk))
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)


# ---------------------------------------------------------------------------
# Audit token tests
# ---------------------------------------------------------------------------

class AuditTokenTest(TestCase):
    def setUp(self):
        admin = User.objects.create_user(
            username='admin', password='Pass1234!', role=User.Role.ADMIN
        )
        op = User.objects.create_user(
            username='op', password='Pass1234!', role=User.Role.OPERARIO
        )
        prop = Propiedad.objects.create(owner=admin, nombre='P', direccion='C')
        insp = Inspeccion.objects.create(propiedad=prop, operario=op)
        self.evidencia = Evidencia.objects.create(
            inspeccion=insp,
            foto=SimpleUploadedFile('t.jpg', b'img', content_type='image/jpeg'),
            hash_sha256='a' * 64,
        )

    def test_valid_token_matches_correct_id(self):
        from inspecciones.views import _build_audit_token, _token_matches_evidence
        token = _build_audit_token(self.evidencia.pk)
        self.assertTrue(_token_matches_evidence(token, self.evidencia.pk))

    def test_token_does_not_match_wrong_id(self):
        from inspecciones.views import _build_audit_token, _token_matches_evidence
        token = _build_audit_token(self.evidencia.pk)
        self.assertFalse(_token_matches_evidence(token, self.evidencia.pk + 999))

    def test_malformed_token_does_not_match(self):
        from inspecciones.views import _token_matches_evidence
        self.assertFalse(_token_matches_evidence('bad.token.data', self.evidencia.pk))

    def test_none_token_does_not_match(self):
        from inspecciones.views import _token_matches_evidence
        self.assertFalse(_token_matches_evidence(None, self.evidencia.pk))


# ---------------------------------------------------------------------------
# TSA service tests
# ---------------------------------------------------------------------------

class TSAServiceTest(TestCase):
    @patch('inspecciones.services.tsa.requests.post')
    def test_returns_none_on_network_error(self, mock_post):
        mock_post.side_effect = Exception('Network error')
        from inspecciones.services.tsa import solicitar_sello_tiempo
        self.assertIsNone(solicitar_sello_tiempo('a' * 64))

    @patch('inspecciones.services.tsa.requests.post')
    def test_returns_none_on_non_200_response(self, mock_post):
        mock_resp = MagicMock()
        mock_resp.status_code = 503
        mock_resp.text = 'Service Unavailable'
        mock_post.return_value = mock_resp
        from inspecciones.services.tsa import solicitar_sello_tiempo
        self.assertIsNone(solicitar_sello_tiempo('a' * 64))

    @patch('inspecciones.services.tsa.requests.post')
    def test_returns_none_when_no_hash_and_network_fails(self, mock_post):
        mock_post.side_effect = Exception('No connection')
        from inspecciones.services.tsa import solicitar_sello_tiempo
        self.assertIsNone(solicitar_sello_tiempo(None))

    @patch('inspecciones.services.tsa.requests.post')
    def test_default_timeout_is_3_seconds(self, mock_post):
        mock_post.side_effect = Exception('Network error')
        from inspecciones.services.tsa import solicitar_sello_tiempo
        solicitar_sello_tiempo('a' * 64)
        self.assertEqual(mock_post.call_args.kwargs['timeout'], 3.0)

    @patch('inspecciones.services.tsa.requests.post')
    def test_custom_timeout_from_settings(self, mock_post):
        mock_post.side_effect = Exception('Network error')
        from inspecciones.services.tsa import solicitar_sello_tiempo
        with self.settings(TSA_TIMEOUT='2.5'):
            solicitar_sello_tiempo('a' * 64)
        self.assertEqual(mock_post.call_args.kwargs['timeout'], 2.5)

    @patch('inspecciones.services.tsa.requests.post')
    def test_invalid_timeouts_fall_back_to_3_seconds_with_warning(self, mock_post):
        mock_post.side_effect = Exception('Network error')
        from inspecciones.services.tsa import solicitar_sello_tiempo
        for valor in ('abc', '10s', '0', '-1', 'nan', 'inf'):
            with self.subTest(valor=valor), self.settings(TSA_TIMEOUT=valor):
                with self.assertLogs('inspecciones.services.tsa', level='WARNING') as logs:
                    solicitar_sello_tiempo('a' * 64)
                self.assertEqual(mock_post.call_args.kwargs['timeout'], 3.0)
                self.assertIn('TSA_TIMEOUT no válido', logs.output[0])

    @patch('inspecciones.services.tsa.requests.post')
    def test_timeout_logged_as_warning_not_error(self, mock_post):
        import requests
        mock_post.side_effect = requests.exceptions.Timeout('read timed out')
        from inspecciones.services.tsa import solicitar_sello_tiempo
        with self.assertLogs('inspecciones.services.tsa', level='WARNING') as logs:
            self.assertIsNone(solicitar_sello_tiempo('a' * 64))
        self.assertTrue(all(r.levelname == 'WARNING' for r in logs.records))


# ---------------------------------------------------------------------------
# Re-sellado periódico de evidencias pendientes (TSA)
# ---------------------------------------------------------------------------

@override_settings(TSA_RESELLO_PAUSA_SEG=0)
class ResellarEvidenciasPendientesTest(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.admin = User.objects.create_user(
            username='admin_resello', password='x', role='ADMIN',
        )
        self.operario = User.objects.create_user(
            username='op_resello', password='x', role='OPERARIO',
        )
        propiedad = Propiedad.objects.create(
            owner=self.admin, nombre='P', direccion='Calle 1',
        )
        self.inspeccion = Inspeccion.objects.create(
            propiedad=propiedad, operario=self.operario,
        )

    def _evidencia(self, hash_sha256='a' * 64, tsa_token=None):
        return Evidencia.objects.create(
            inspeccion=self.inspeccion, foto=_make_image(),
            hash_sha256=hash_sha256, tsa_token=tsa_token,
        )

    @patch('inspecciones.tasks.solicitar_sello_tiempo')
    def test_sella_pendientes(self, mock_tsa):
        from django.utils import timezone
        ahora = timezone.now()
        mock_tsa.return_value = {'timestamp': ahora, 'token': b'tok'}
        ev = self._evidencia()
        from .tasks import resellar_evidencias_pendientes
        resellar_evidencias_pendientes()
        ev.refresh_from_db()
        self.assertEqual(bytes(ev.tsa_token), b'tok')
        self.assertEqual(ev.tsa_timestamp, ahora)
        mock_tsa.assert_called_once_with('a' * 64)

    @patch('inspecciones.tasks.solicitar_sello_tiempo')
    def test_ignora_ya_selladas(self, mock_tsa):
        ev = self._evidencia(tsa_token=b'viejo')
        from .tasks import resellar_evidencias_pendientes
        resellar_evidencias_pendientes()
        mock_tsa.assert_not_called()
        ev.refresh_from_db()
        self.assertEqual(bytes(ev.tsa_token), b'viejo')

    @patch('inspecciones.tasks.solicitar_sello_tiempo')
    def test_ignora_sin_hash(self, mock_tsa):
        self._evidencia(hash_sha256=None)
        from .tasks import resellar_evidencias_pendientes
        resellar_evidencias_pendientes()
        mock_tsa.assert_not_called()

    @patch('inspecciones.tasks.solicitar_sello_tiempo')
    def test_continua_si_una_falla(self, mock_tsa):
        from django.utils import timezone
        e1 = self._evidencia(hash_sha256='1' * 64)
        e2 = self._evidencia(hash_sha256='2' * 64)
        e3 = self._evidencia(hash_sha256='3' * 64)
        ahora = timezone.now()

        def fake(h):
            if h == '1' * 64:
                return None
            if h == '2' * 64:
                raise RuntimeError('FreeTSA caído')
            return {'timestamp': ahora, 'token': b'ok'}

        mock_tsa.side_effect = fake
        from .tasks import resellar_evidencias_pendientes
        with self.assertLogs('inspecciones.tasks', level='WARNING'):
            resultado = resellar_evidencias_pendientes()
        for e in (e1, e2, e3):
            e.refresh_from_db()
        self.assertIsNone(e1.tsa_token)
        self.assertIsNone(e2.tsa_token)
        self.assertEqual(bytes(e3.tsa_token), b'ok')
        self.assertEqual(mock_tsa.call_count, 3)
        self.assertEqual(resultado, {'procesadas': 3, 'selladas': 1, 'manifiestos_sellados': 0})

    @patch('inspecciones.tasks.solicitar_sello_tiempo')
    def test_respeta_tamano_de_lote(self, mock_tsa):
        from django.utils import timezone
        mock_tsa.return_value = {'timestamp': timezone.now(), 'token': b'tok'}
        for i in range(5):
            self._evidencia(hash_sha256=str(i) * 64)
        from .tasks import resellar_evidencias_pendientes
        with self.settings(TSA_RESELLO_BATCH_SIZE=2):
            resellar_evidencias_pendientes()
        self.assertEqual(mock_tsa.call_count, 2)
        self.assertEqual(Evidencia.objects.filter(tsa_token__isnull=False).count(), 2)

    @patch('inspecciones.tasks.solicitar_sello_tiempo', return_value=None)
    def test_rota_las_que_fallan(self, mock_tsa):
        # Con lote 2 y tres evidencias que siempre fallan, la segunda pasada
        # empieza por la que no se intentó en la primera
        evs = [self._evidencia(hash_sha256=str(i) * 64) for i in range(3)]
        from .tasks import resellar_evidencias_pendientes
        with self.settings(TSA_RESELLO_BATCH_SIZE=2, TSA_RESELLO_PAUSA_SEG=0, TSA_RESELLO_MAX_FALLOS=10):
            resellar_evidencias_pendientes()
            self.assertEqual([c.args[0] for c in mock_tsa.call_args_list], ['0' * 64, '1' * 64])
            mock_tsa.reset_mock()
            resellar_evidencias_pendientes()
        self.assertEqual(mock_tsa.call_args_list[0].args[0], '2' * 64)
        for ev in evs:
            ev.refresh_from_db()
            self.assertIsNotNone(ev.tsa_ultimo_intento)

    def test_indice_parcial_de_pendientes(self):
        nombres = {i.name for i in Evidencia._meta.indexes}
        self.assertIn('evidencia_tsa_pendiente_idx', nombres)

    def test_beat_schedule_configurado(self):
        from django.conf import settings
        entrada = settings.CELERY_BEAT_SCHEDULE['resellar-evidencias-pendientes']
        self.assertEqual(entrada['task'], 'inspecciones.tasks.resellar_evidencias_pendientes')

    @patch('inspecciones.tasks.solicitar_sello_tiempo')
    def test_soft_time_limit_corta_el_lote(self, mock_tsa):
        from celery.exceptions import SoftTimeLimitExceeded
        self._evidencia(hash_sha256='1' * 64)
        self._evidencia(hash_sha256='2' * 64)
        mock_tsa.side_effect = SoftTimeLimitExceeded()
        from .tasks import resellar_evidencias_pendientes
        with self.assertLogs('inspecciones.tasks', level='WARNING'):
            resultado = resellar_evidencias_pendientes()
        self.assertEqual(mock_tsa.call_count, 1)
        self.assertEqual(resultado['selladas'], 0)

    @patch('inspecciones.tasks.solicitar_sello_tiempo', return_value=None)
    def test_corta_tras_fallos_consecutivos(self, mock_tsa):
        for i in range(6):
            self._evidencia(hash_sha256=str(i) * 64)
        from .tasks import resellar_evidencias_pendientes
        with self.settings(TSA_RESELLO_MAX_FALLOS=2):
            with self.assertLogs('inspecciones.tasks', level='WARNING'):
                resellar_evidencias_pendientes()
        self.assertEqual(mock_tsa.call_count, 2)

    @patch('inspecciones.tasks.solicitar_sello_tiempo')
    def test_no_pisa_sello_existente(self, mock_tsa):
        from django.utils import timezone
        ev = self._evidencia()

        def fake(h):
            # Otro proceso sella la evidencia mientras esperamos a la TSA
            Evidencia.objects.filter(pk=ev.pk).update(tsa_token=b'otro')
            return {'timestamp': timezone.now(), 'token': b'mio'}

        mock_tsa.side_effect = fake
        from .tasks import resellar_evidencias_pendientes
        resultado = resellar_evidencias_pendientes()
        ev.refresh_from_db()
        self.assertEqual(bytes(ev.tsa_token), b'otro')
        self.assertEqual(resultado['selladas'], 0)

    @patch('inspecciones.tasks.solicitar_sello_tiempo')
    def test_evidencia_borrada_a_mitad_de_lote(self, mock_tsa):
        from django.utils import timezone
        e1 = self._evidencia(hash_sha256='1' * 64)
        e2 = self._evidencia(hash_sha256='2' * 64)

        def fake(h):
            if h == '1' * 64:
                e2.delete()
            return {'timestamp': timezone.now(), 'token': b'tok'}

        mock_tsa.side_effect = fake
        from .tasks import resellar_evidencias_pendientes
        resultado = resellar_evidencias_pendientes()
        e1.refresh_from_db()
        self.assertEqual(bytes(e1.tsa_token), b'tok')
        self.assertFalse(Evidencia.objects.filter(pk=e2.pk).exists())
        self.assertEqual(resultado['selladas'], 1)

    @patch('inspecciones.tasks.solicitar_sello_tiempo')
    def test_lock_ocupado_omite_ejecucion(self, mock_tsa):
        from django.core.cache import cache
        from .tasks import resellar_evidencias_pendientes, RESELLO_LOCK_KEY
        self._evidencia()
        cache.add(RESELLO_LOCK_KEY, 1, 60)
        resultado = resellar_evidencias_pendientes()
        mock_tsa.assert_not_called()
        self.assertTrue(resultado['omitida'])
        self.assertIsNotNone(cache.get(RESELLO_LOCK_KEY))  # no libera el lock ajeno

    @patch('inspecciones.tasks.solicitar_sello_tiempo')
    def test_libera_lock_al_terminar(self, mock_tsa):
        from django.core.cache import cache
        from .tasks import resellar_evidencias_pendientes, RESELLO_LOCK_KEY
        resellar_evidencias_pendientes()
        self.assertIsNone(cache.get(RESELLO_LOCK_KEY))

    @patch('inspecciones.tasks.solicitar_sello_tiempo')
    def test_ignora_hash_vacio(self, mock_tsa):
        self._evidencia(hash_sha256='')
        from .tasks import resellar_evidencias_pendientes
        resellar_evidencias_pendientes()
        mock_tsa.assert_not_called()


# ---------------------------------------------------------------------------
# Throttling de los endpoints públicos de auditoría
# ---------------------------------------------------------------------------

from core.testing import limitar


class AuditThrottleTest(APITestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()  # el throttle guarda contadores en caché
        self.addCleanup(cache.clear)
        admin = User.objects.create_user(
            username='admin', password='Pass1234!', role=User.Role.ADMIN
        )
        op = User.objects.create_user(
            username='op', password='Pass1234!', role=User.Role.OPERARIO
        )
        prop = Propiedad.objects.create(owner=admin, nombre='P', direccion='C')
        insp = Inspeccion.objects.create(propiedad=prop, operario=op)
        self.evidencia = Evidencia.objects.create(
            inspeccion=insp,
            foto=SimpleUploadedFile('t.jpg', b'img', content_type='image/jpeg'),
            hash_sha256='a' * 64,
        )

    def test_audit_returns_429_over_rate(self):
        url = '/api/v1/audit/%d/' % self.evidencia.pk
        with limitar(auditoria='2/min'):
            resps = [self.client.get(url) for _ in range(3)]
        codes = [r.status_code for r in resps]
        self.assertNotIn(status.HTTP_429_TOO_MANY_REQUESTS, codes[:2])
        self.assertEqual(codes[2], status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertIn('Retry-After', resps[2])

    def test_audit_spoofed_xff_does_not_bypass(self):
        url = '/api/v1/audit/%d/' % self.evidencia.pk
        with limitar(auditoria='2/min'):
            codes = [
                self.client.get(url, HTTP_X_FORWARDED_FOR='1.2.3.%d, 10.0.0.1' % i).status_code
                for i in range(3)
            ]
        self.assertEqual(codes[2], status.HTTP_429_TOO_MANY_REQUESTS)

    def test_audit_token_returns_429_over_rate(self):
        url = '/api/v1/audit/%d/token/' % self.evidencia.pk
        with limitar(auditoria='2/min'):
            codes = [self.client.get(url).status_code for _ in range(3)]
        self.assertNotIn(status.HTTP_429_TOO_MANY_REQUESTS, codes[:2])
        self.assertEqual(codes[2], status.HTTP_429_TOO_MANY_REQUESTS)

    def test_audit_default_rate_configured(self):
        from rest_framework.settings import api_settings
        self.assertIn('auditoria', api_settings.DEFAULT_THROTTLE_RATES)


class PdfFirmadoUrlTest(APITestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.addCleanup(cache.clear)
        admin = User.objects.create_user(username='admin_pdf', password='x', role=User.Role.ADMIN)
        prop = Propiedad.objects.create(owner=admin, nombre='P', direccion='C')
        self.insp = Inspeccion.objects.create(propiedad=prop)
        self.otra = Inspeccion.objects.create(propiedad=prop)
        self.ruta = default_storage.save('informes/prueba.pdf', ContentFile(b'%PDF-1.7 prueba'))
        for insp in (self.insp, self.otra):
            insp.pdf_estado = Inspeccion.PdfEstado.LISTO
            insp.pdf_ruta = self.ruta
            insp.save(update_fields=['pdf_estado', 'pdf_ruta'])

    def _url(self, inspeccion):
        from .pdf_publico import url_pdf_firmada
        return url_pdf_firmada(inspeccion.pk)

    @override_settings(BACKEND_PUBLIC_URL='https://api.example.com/')
    def test_url_absoluta_descarga_el_pdf_sin_autenticacion(self):
        url = self._url(self.insp)
        self.assertTrue(url.startswith('https://api.example.com/api/v1/informes/'))
        resp = self.client.get(url.removeprefix('https://api.example.com'))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(b''.join(resp.streaming_content), b'%PDF-1.7 prueba')
        self.assertEqual(resp['Content-Type'], 'application/pdf')

    def test_token_manipulado_404(self):
        from .pdf_publico import token_pdf
        token = token_pdf(self.insp.pk)
        # Cambiar el id conservando la firma no sirve para otra inspección
        falso = f'{self.otra.pk}' + token[len(str(self.insp.pk)):]
        self.assertEqual(self.client.get(f'/api/v1/informes/{falso}/').status_code, 404)
        self.assertEqual(self.client.get('/api/v1/informes/basura/').status_code, 404)

    def test_token_de_auditoria_no_vale_para_pdf(self):
        # Salt distinto: un token de otro uso firmado con la misma clave no sirve
        from django.core.signing import TimestampSigner
        ajeno = TimestampSigner(salt='checkit.evidence.audit').sign(str(self.insp.pk))
        self.assertEqual(self.client.get(f'/api/v1/informes/{ajeno}/').status_code, 404)

    def test_caducado_410(self):
        from .pdf_publico import token_pdf
        token = token_pdf(self.insp.pk)
        with override_settings(PDF_URL_CADUCIDAD_HORAS=0):
            with patch('django.core.signing.time.time', return_value=__import__('time').time() + 10):
                resp = self.client.get(f'/api/v1/informes/{token}/')
        self.assertEqual(resp.status_code, 410)

    def test_pdf_no_disponible_404(self):
        from .pdf_publico import token_pdf
        Inspeccion.objects.filter(pk=self.insp.pk).update(pdf_estado=Inspeccion.PdfEstado.ERROR)
        self.assertEqual(self.client.get(f'/api/v1/informes/{token_pdf(self.insp.pk)}/').status_code, 404)

    def test_throttle(self):
        from .pdf_publico import token_pdf
        url = f'/api/v1/informes/{token_pdf(self.insp.pk)}/'
        with limitar(auditoria='2/min'):
            codes = [self.client.get(url).status_code for _ in range(3)]
        self.assertEqual(codes[2], status.HTTP_429_TOO_MANY_REQUESTS)


class ObjetoBloqueado(Exception):
    pass


class StorageWorm(InMemoryStorage):
    """Como un bucket R2 con bucket lock: no se borra ni se sobrescribe nada.
    Ni siquiera hace falta preguntar si existe: el nombre ya es único."""

    def delete(self, name):
        raise ObjetoBloqueado(f'409 ObjectLockedByBucketPolicy: {name}')

    def _save(self, name, content):
        if super().exists(name):
            raise ObjetoBloqueado(f'409 ObjectLockedByBucketPolicy: {name}')
        return super()._save(name, content)


class AlmacenamientoPdfTest(TestCase):
    """El PDF y las fotos pasan por el storage de Django (S3/R2 en producción)."""

    def setUp(self):
        admin = User.objects.create_user(username='admin_alm', password='x', role=User.Role.ADMIN)
        prop = Propiedad.objects.create(owner=admin, nombre='P', direccion='C')
        self.insp = Inspeccion.objects.create(propiedad=prop)

    def _generar(self, contenido=b'%PDF-1.7 firmado'):
        from .tasks import generar_pdf_async

        def firmar(entrada, salida):
            with open(salida, 'wb') as f:
                f.write(contenido)

        # Como claim_report: reserva GENERANDO antes de encolar
        Inspeccion.objects.filter(pk=self.insp.pk).update(pdf_estado=Inspeccion.PdfEstado.GENERANDO)
        with patch('inspecciones.services.pdf_signer.firmar_pdf_reclamacion', side_effect=firmar):
            generar_pdf_async.apply(args=[self.insp.pk]).get()
        self.insp.refresh_from_db()

    def test_la_tarea_guarda_el_pdf_firmado_en_el_storage(self):
        self._generar()
        self.assertEqual(self.insp.pdf_estado, Inspeccion.PdfEstado.LISTO)
        # Cada versión con nombre propio: con el bucket bloqueado (WORM) no se puede reutilizar
        self.assertRegex(
            self.insp.pdf_ruta,
            rf'^informes/{self.insp.pk}/Reclamacion_Fianza_{self.insp.pk}_\d{{8}}T\d{{6}}Z_[0-9a-f]{{8}}_Firmada\.pdf$',
        )
        with default_storage.open(self.insp.pdf_ruta, 'rb') as f:
            self.assertEqual(f.read(), b'%PDF-1.7 firmado')

    def test_no_quedan_ficheros_intermedios_en_disco(self):
        directorio = tempfile.mkdtemp()
        self.addCleanup(os.rmdir, directorio)
        with patch('tempfile.tempdir', directorio):
            self._generar()
        self.assertEqual(os.listdir(directorio), [])

    def test_regenerar_guarda_una_version_nueva_sin_borrar_la_anterior(self):
        self._generar(b'%PDF v1')
        primero = self.insp.pdf_ruta
        self._generar(b'%PDF v2')
        self.assertNotEqual(self.insp.pdf_ruta, primero)
        with default_storage.open(primero, 'rb') as f:
            self.assertEqual(f.read(), b'%PDF v1')
        with default_storage.open(self.insp.pdf_ruta, 'rb') as f:
            self.assertEqual(f.read(), b'%PDF v2')

    @override_settings(STORAGES={'default': {'BACKEND': 'inspecciones.tests.StorageWorm'}})
    def test_regenerar_funciona_con_el_bucket_bloqueado(self):
        """Con el bucket lock de R2, borrar o sobrescribir da 409 ObjectLockedByBucketPolicy."""
        self._generar(b'%PDF v1')
        primero = self.insp.pdf_ruta
        self._generar(b'%PDF v2')
        self.assertEqual(self.insp.pdf_estado, Inspeccion.PdfEstado.LISTO)
        self.assertNotEqual(self.insp.pdf_ruta, primero)
        with default_storage.open(primero, 'rb') as f:
            self.assertEqual(f.read(), b'%PDF v1')

    def test_cada_nombre_es_unico_aunque_coincida_el_segundo_y_va_en_utc(self):
        from .services.almacen import nombre_pdf
        fijo = timezone.datetime(2026, 11, 5, 21, 15, 0, tzinfo=timezone.get_fixed_timezone(60))
        with patch('inspecciones.services.almacen.timezone.now', return_value=fijo):
            nombres = {nombre_pdf(7) for _ in range(50)}
        self.assertEqual(len(nombres), 50)
        for nombre in nombres:
            self.assertRegex(nombre, r'^informes/7/Reclamacion_Fianza_7_20261105T201500Z_[0-9a-f]{8}_Firmada\.pdf$')

    def test_las_fotos_se_leen_del_storage_y_no_de_una_ruta_local(self):
        from .services.pdf_generator import generar_informe_base
        Evidencia.objects.create(inspeccion=self.insp, foto=_make_image(), hash_sha256='a' * 64)
        fd, ruta = tempfile.mkstemp(suffix='.pdf')
        os.close(fd)
        self.addCleanup(os.remove, ruta)
        generar_informe_base(self.insp, ruta)
        with open(ruta, 'rb') as f:
            pdf = f.read()
        self.assertIn(b'/Subtype /Image', pdf)
        self.assertNotIn(b'No se pudo cargar la foto', pdf)


class GenerarPdfReintentoTest(TestCase):
    """Mientras quedan reintentos el PDF sigue GENERANDO: con ERROR, claim_report
    encolaría una segunda tarea en paralelo al reintento."""

    def setUp(self):
        admin = User.objects.create_user(username='admin_reintento', password='x', role=User.Role.ADMIN)
        prop = Propiedad.objects.create(owner=admin, nombre='P', direccion='C')
        self.insp = Inspeccion.objects.create(propiedad=prop)

    def _estado(self):
        self.insp.refresh_from_db()
        return self.insp.pdf_estado

    @patch('inspecciones.services.pdf_generator.generar_informe_base', side_effect=RuntimeError('fallo'))
    def test_fallo_con_reintentos_pendientes_sigue_generando(self, _mock):
        from celery.exceptions import Retry
        from .tasks import generar_pdf_async
        with patch.object(generar_pdf_async, 'retry', side_effect=Retry()):
            generar_pdf_async.apply(args=[self.insp.pk])
        self.assertEqual(self._estado(), Inspeccion.PdfEstado.GENERANDO)
        # Cada intento renueva la fecha: claim_report no lo da por muerto
        self.assertGreater(self.insp.pdf_generando_desde, timezone.now() - timedelta(minutes=1))

    @patch('inspecciones.services.pdf_generator.generar_informe_base', side_effect=RuntimeError('fallo'))
    def test_fallo_sin_reintentos_queda_error(self, _mock):
        from .tasks import generar_pdf_async
        generar_pdf_async.apply(args=[self.insp.pk], retries=generar_pdf_async.max_retries)
        self.assertEqual(self._estado(), Inspeccion.PdfEstado.ERROR)

    @patch('inspecciones.services.pdf_generator.generar_informe_base')
    def test_tarea_duplicada_no_pisa_un_listo(self, mock_base):
        # Otra ejecución (reencolada tras caducar en cola) ya lo dejó LISTO
        Inspeccion.objects.filter(pk=self.insp.pk).update(pdf_estado=Inspeccion.PdfEstado.LISTO, pdf_ruta='x.pdf')
        from .tasks import generar_pdf_async
        generar_pdf_async.apply(args=[self.insp.pk])
        mock_base.assert_not_called()
        self.assertEqual(self._estado(), Inspeccion.PdfEstado.LISTO)


class InterruptedReportTest(TestCase):
    """Si el proceso de la tarea muere, por tiempo o por memoria, el acta se marca desde fuera,
    sin esperar 15 min."""

    def setUp(self):
        admin = User.objects.create_user(username='admin_t', password='x', role=User.Role.ADMIN)
        prop = Propiedad.objects.create(owner=admin, nombre='P', direccion='C')
        self.insp = Inspeccion.objects.create(propiedad=prop)

    def _mark(self, state, started_after_cut):
        from .tasks import mark_interrupted_report
        cut_at = timezone.now()
        Inspeccion.objects.filter(pk=self.insp.pk).update(
            pdf_estado=state, pdf_generando_desde=cut_at + timedelta(seconds=started_after_cut),
        )
        with patch('inspecciones.tasks.avisar') as alert:
            mark_interrupted_report.apply(args=[self.insp.pk, cut_at.isoformat()]).get()
        self.insp.refresh_from_db()
        return self.insp.pdf_estado, alert

    def test_the_interrupted_report_can_be_requested_again_and_is_alerted(self):
        # Sin memoria puede morir a los pocos segundos de empezar
        for started in (-299, -2):
            with self.subTest(started=started), self.assertLogs('inspecciones.tasks', level='ERROR'):
                state, alert = self._mark(Inspeccion.PdfEstado.GENERANDO, started)
                self.assertEqual(state, Inspeccion.PdfEstado.ERROR)
                alert.assert_called_once_with(
                    'Acta interrumpida: el proceso que la generaba murió', inspeccion_id=self.insp.pk,
                )

    def test_a_newer_attempt_or_a_finished_report_is_left_alone(self):
        for state, started in ((Inspeccion.PdfEstado.GENERANDO, 1), (Inspeccion.PdfEstado.LISTO, -299)):
            with self.subTest(state=state):
                after, alert = self._mark(state, started)
                self.assertEqual(after, state)
                alert.assert_not_called()

    def _call(self, handler, *args, **broker):
        from celery.utils.imports import symbol_by_name
        from .tasks import generar_pdf_async, mark_interrupted_report
        cls = symbol_by_name(generar_pdf_async.Request)
        with patch(f'celery.worker.request.Request.{handler}') as base, \
                patch.object(mark_interrupted_report, 'apply_async', **broker) as enqueue:
            # El super() sin argumentos exige una instancia de verdad
            instance = cls.__new__(cls)
            with patch.object(cls, 'args', [self.insp.pk], create=True):
                getattr(instance, handler)(*args)
        base.assert_called_once()
        return enqueue

    def _fail(self, error):
        from billiard.einfo import ExceptionInfo
        try:
            raise error
        except error:
            return self._call('on_failure', ExceptionInfo())  # como lo entrega billiard: envuelto

    def test_only_a_dead_process_marks_the_report(self):
        from billiard.exceptions import WorkerLostError
        # La propia tarea reintenta o anota su error
        self._call('on_timeout', True, 270).assert_not_called()
        self._fail(RuntimeError).assert_not_called()
        for enqueue in (self._call('on_timeout', False, 300), self._fail(WorkerLostError)):
            enqueue.assert_called_once()
            pk, cut_at = enqueue.call_args.kwargs['args']
            self.assertEqual(pk, self.insp.pk)
            self.assertLess(abs(timezone.now() - datetime.fromisoformat(cut_at)), timedelta(seconds=30))
            self.assertIs(enqueue.call_args.kwargs['retry'], False)

    def test_a_broker_down_does_not_break_the_worker(self):
        with self.assertLogs('inspecciones.report_request', level='WARNING'):
            self._call('on_timeout', False, 300, side_effect=ConnectionError())


class CamposPdfSoloLecturaTest(APITestCase):
    """pdf_ruta y pdf_estado solo los escribe el servidor: con pdf_ruta escribible, un
    administrador abría por claim-report cualquier archivo del storage, también de otro cliente."""

    def setUp(self):
        self.admin = User.objects.create_user(username='admin_a', password='Pass1234!', role=User.Role.ADMIN)
        self.otro = User.objects.create_user(username='admin_b', password='Pass1234!', role=User.Role.ADMIN)
        self.operario = User.objects.create_user(
            username='op_a', password='Pass1234!', role=User.Role.OPERARIO, administrador=self.admin,
        )
        self.propiedad = Propiedad.objects.create(owner=self.admin, nombre='A', direccion='C')
        self.insp = Inspeccion.objects.create(propiedad=self.propiedad, operario=self.operario)
        self.ajena = Inspeccion.objects.create(propiedad=Propiedad.objects.create(owner=self.otro, nombre='B', direccion='C'))
        self.client.force_authenticate(user=self.admin)

    def _patch(self, datos):
        return self.client.patch(f'/api/v1/inspecciones/{self.insp.pk}/', datos, format='json')

    def _claim_report(self):
        return self.client.get(f'/api/v1/inspecciones/{self.insp.pk}/claim-report/')

    def test_patch_no_escribe_pdf_ruta_ni_pdf_estado(self):
        response = self._patch({'pdf_ruta': 'informes/ajeno.pdf', 'pdf_estado': Inspeccion.PdfEstado.LISTO})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.insp.refresh_from_db()
        self.assertIsNone(self.insp.pdf_ruta)
        self.assertEqual(self.insp.pdf_estado, Inspeccion.PdfEstado.PENDIENTE)

    def test_post_no_escribe_pdf_ruta_ni_pdf_estado(self):
        response = self.client.post('/api/v1/inspecciones/', {
            'propiedad': self.propiedad.pk, 'operario': self.operario.pk,
            'pdf_ruta': 'informes/ajeno.pdf', 'pdf_estado': Inspeccion.PdfEstado.LISTO,
        }, format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.content)
        creada = Inspeccion.objects.get(pk=response.data['id'])
        self.assertIsNone(creada.pdf_ruta)
        self.assertEqual(creada.pdf_estado, Inspeccion.PdfEstado.PENDIENTE)

    @patch('inspecciones.tasks.generar_pdf_async')
    def test_no_descarga_el_pdf_de_otro_cliente(self, mock_task):
        mock_task.delay.return_value = MagicMock(id='t')
        ruta = default_storage.save(f'informes/Reclamacion_Fianza_{self.ajena.pk}_Firmada.pdf', ContentFile(b'%PDF-ajeno'))
        self._patch({'pdf_ruta': ruta, 'pdf_estado': Inspeccion.PdfEstado.LISTO})
        response = self._claim_report()
        self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED)

    @patch('inspecciones.tasks.generar_pdf_async')
    def test_no_descarga_la_foto_de_otro_cliente(self, mock_task):
        mock_task.delay.return_value = MagicMock(id='t')
        foto = Evidencia.objects.create(inspeccion=self.ajena, foto=_make_image(), hash_sha256='a' * 64).foto.name
        self._patch({'pdf_ruta': foto, 'pdf_estado': Inspeccion.PdfEstado.LISTO})
        response = self._claim_report()
        self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED)

    def test_patch_no_emite_un_pdf_listo_falso(self):
        with patch('integraciones.signals._emitir') as emitir:
            response = self._patch({'pdf_estado': Inspeccion.PdfEstado.LISTO})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        emitir.assert_not_called()

    def test_la_respuesta_sigue_mostrando_pdf_estado(self):
        response = self.client.get(f'/api/v1/inspecciones/{self.insp.pk}/')
        self.assertEqual(response.data['pdf_estado'], Inspeccion.PdfEstado.PENDIENTE)
