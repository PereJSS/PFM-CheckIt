"""Seudonimizar a un operario dado de baja: se borran sus datos y sus inspecciones siguen enteras."""
from io import StringIO

from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.management import CommandError, call_command
from django.test import TestCase
from rest_framework_simplejwt.token_blacklist.models import OutstandingToken
from rest_framework_simplejwt.tokens import RefreshToken

from inspecciones.models import Evidencia, Inspeccion
from inspecciones.services.manifiesto import construir_manifiesto
from propiedades.models import Propiedad

from .models import User


class PseudonymizeOperatorTest(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user('jefa', 'jefa@example.com', 'x', role=User.Role.ADMIN)
        self.op = User.objects.create_user(
            'ana.perez', 'ana@example.com', 'Clave-123!', first_name='Ana', last_name='Pérez',
            role=User.Role.OPERARIO, administrador=self.admin, is_active=False,
        )
        propiedad = Propiedad.objects.create(owner=self.admin, nombre='Piso', direccion='C')
        self.insp = Inspeccion.objects.create(
            propiedad=propiedad, operario=self.op, estado='COMPLETADA', pdf_estado=Inspeccion.PdfEstado.LISTO,
        )

    def _run(self, *args, pk=None):
        out = StringIO()
        call_command('pseudonymize_operator', str(pk or self.op.pk), *args, stdout=out)
        return out.getvalue()

    def test_borra_sus_datos_y_conserva_la_autoria(self):
        self._run('--confirm')
        self.op.refresh_from_db()
        self.insp.refresh_from_db()
        self.assertEqual(self.op.username, f'operario-{self.op.pk}')
        self.assertEqual((self.op.email, self.op.first_name, self.op.last_name), ('', '', ''))
        self.assertFalse(self.op.has_usable_password())
        self.assertIsNone(self.op.last_login)
        self.assertFalse(self.op.is_active)
        self.assertEqual(self.op.administrador, self.admin)
        self.assertEqual(self.insp.operario, self.op)

    def test_sin_confirmar_no_cambia_nada_y_avisa_de_los_pdf(self):
        out = self._run()
        self.op.refresh_from_db()
        self.assertEqual(self.op.email, 'ana@example.com')
        self.assertIn('--confirm', out)
        self.assertIn('1 PDF', out)

    def test_borra_sus_tokens_pero_no_los_de_otros(self):
        RefreshToken.for_user(self.op)
        RefreshToken.for_user(self.admin)
        self._run('--confirm')
        self.assertEqual(list(OutstandingToken.objects.values_list('user_id', flat=True)), [self.admin.pk])

    def test_quita_el_usuario_del_historial_del_admin(self):
        evidencia = Evidencia(inspeccion=self.insp)
        evidencia.fecha_captura = self.insp.fecha_creacion
        ajeno = 'Propiedad ana.perez reformada'
        for obj, texto in ((self.insp, str(self.insp)), (evidencia, str(evidencia)), (self.op, str(self.op)), (self.insp, ajeno)):
            LogEntry.objects.create(
                user=self.admin, content_type=ContentType.objects.get_for_model(obj), object_id='1',
                object_repr=texto[:200], action_flag=CHANGE,
            )
        self._run('--confirm')
        textos = list(LogEntry.objects.order_by('pk').values_list('object_repr', flat=True))
        for texto in textos[:3]:
            self.assertNotIn('ana.perez', texto)
            self.assertIn(f'operario-{self.op.pk}', texto)
        self.assertEqual(textos[3], ajeno)  # solo donde el texto nombra al operario

    def test_no_toca_a_otro_operario_con_un_nombre_parecido(self):
        ajenos = [f'{antes}{despues}' for antes in ('Inspección 1 - Piso asignada a ', '') for despues in (
            'mariana.perez - Operario', 'ana.perez2 - Operario', 'mariana.perez - Estado: Pendiente', 'ana.perez2 - Estado: Pendiente',
        )]
        for texto in ajenos:
            LogEntry.objects.create(user=self.admin, object_id='1', object_repr=texto, action_flag=CHANGE)
        self._run('--confirm')
        self.assertEqual(list(LogEntry.objects.order_by('pk').values_list('object_repr', flat=True)), ajenos)

    def test_el_manifiesto_no_lleva_datos_del_operario(self):
        # Si algún día los llevara, seudonimizar no bastaría: lo sellado no se puede cambiar
        Evidencia.objects.create(inspeccion=self.insp, hash_sha256='a' * 64, descripcion='Grieta')
        texto = str(construir_manifiesto(self.insp))
        self.assertIn('Grieta', texto)
        for dato in (self.op.username, self.op.email, self.op.first_name, self.op.last_name):
            self.assertNotIn(dato, texto)

    def test_rechaza_a_quien_no_es_un_operario_de_baja(self):
        activo = User.objects.create_user('activo', 'a@example.com', 'x', role=User.Role.OPERARIO, administrador=self.admin)
        self.admin.is_active = False
        self.admin.save()
        for pk in (activo.pk, self.admin.pk, 99999):
            with self.subTest(pk=pk), self.assertRaises(CommandError):
                self._run('--confirm', pk=pk)
        self.assertEqual(User.objects.get(pk=activo.pk).email, 'a@example.com')
        self.assertEqual(User.objects.get(pk=self.admin.pk).username, 'jefa')

    def test_repetirlo_no_falla(self):
        self._run('--confirm')
        self._run('--confirm')
        self.assertEqual(User.objects.get(pk=self.op.pk).username, f'operario-{self.op.pk}')

    def test_si_el_seudonimo_esta_ocupado_usa_otro(self):
        User.objects.create_user(f'operario-{self.op.pk}', password='x', role=User.Role.OPERARIO)
        self._run('--confirm')
        self.op.refresh_from_db()
        self.assertRegex(self.op.username, rf'^operario-{self.op.pk}-[0-9a-f]{{8}}$')
