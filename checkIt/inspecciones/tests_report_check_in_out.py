"""Tipo y referencia en el acta (ADR-008): qué se compara, con qué raíz y qué no se puede afirmar."""
import datetime

from django.test import TestCase

from propiedades.models import Propiedad

from .models import Inspeccion
from .services import pdf_generator
from .services.manifiesto import reabrir_manifiesto
from .tests_report_design import _text, _WithInspection

UNSEALED_ROOT = 'solo se sella su número'
OLD_FORMAT = 'no llevan sellados su número ni su propiedad'
SEALED_AT = datetime.datetime(2026, 12, 1, 9, 30, tzinfo=datetime.timezone.utc)


class ReportCheckInOutTest(_WithInspection, TestCase):
    def setUp(self):
        super().setUp()
        # La referencia, primero: tiene que ser anterior
        self.base = self.insp
        self.insp = Inspeccion.objects.create(propiedad=self.prop)

    def _seal_base(self, **fields):
        target, self.insp = self.insp, self.base
        self._photo()
        self._freeze()
        Inspeccion.objects.filter(pk=self.base.pk).update(**{
            'manifiesto_tsa_token': b'token', 'manifiesto_tsa_timestamp': SEALED_AT, **fields,
        })
        self.base.refresh_from_db()
        self.insp = target

    def _check_out(self, **fields):
        fields = {'kind': 'CHECK_OUT', 'baseline': self.base, **fields}
        Inspeccion.objects.filter(pk=self.insp.pk).update(**fields)
        self._photo()
        self._freeze()
        return self._report()

    def _report(self):
        return ' '.join(_text(self._story()).split())

    def test_kind_goes_in_the_summary(self):
        for kind, label in (('CHECK_IN', 'Entrada'), ('CHECK_OUT', 'Salida')):
            with self.subTest(kind):
                Inspeccion.objects.filter(pk=self.insp.pk).update(kind=kind)
                self.assertIn(f'Tipo de inspección {label}', self._report())

    def test_unspecified_kind_adds_nothing(self):
        self._freeze()
        text = self._report()
        for absent in ('Tipo de inspección', 'Se compara con', 'Inspección de referencia'):
            self.assertNotIn(absent, text)

    def test_check_out_shows_the_sealed_baseline(self):
        self._seal_base()
        text = self._check_out()
        self.assertIn(f'Se compara con Acta RPT-{self.base.pk:06d}', text)
        self.assertIn('Inspección de referencia', text)
        self.assertIn(self.base.manifiesto_raiz, text)
        self.assertIn(f'Sello de su raíz {pdf_generator._datetime(SEALED_AT)}', text)
        for absent in (UNSEALED_ROOT, OLD_FORMAT, 'se reabrió', 'ya no está'):
            self.assertNotIn(absent, text)

    def test_check_out_without_baseline_says_so(self):
        text = self._check_out(baseline=None)
        self.assertIn('Se compara con Ninguna', text)
        self.assertNotIn('Inspección de referencia', text)

    def test_before_completing_nothing_is_said_to_be_sealed(self):
        self._seal_base()
        Inspeccion.objects.filter(pk=self.insp.pk).update(kind='CHECK_OUT', baseline=self.base)
        text = self._report()
        self.assertIn(f'Se compara con Acta RPT-{self.base.pk:06d}', text)
        self.assertNotIn('Inspección de referencia', text)
        self.assertNotIn(self.base.manifiesto_raiz, text)

    def test_baseline_without_a_seal_is_explained(self):
        self._seal_base(manifiesto_tsa_token=None, manifiesto_tsa_timestamp=None)
        text = self._check_out()
        self.assertIn(UNSEALED_ROOT, text)
        self.assertNotIn(self.base.manifiesto_raiz, text)

    def test_reopened_baseline_keeps_its_time_and_says_so(self):
        self._seal_base()
        self._check_out()
        reabrir_manifiesto(self.base.pk)
        text = self._report()
        self.assertIn(self.base.manifiesto_raiz, text)
        self.assertIn(f'Sello de su raíz {pdf_generator._datetime(SEALED_AT)}', text)
        self.assertIn('se reabrió', text)
        self.assertNotIn('ya no coincide', text)
        # CheckIt no sabe si alguien comparó nada: solo qué referencia tenía puesta
        self.assertNotIn('se comparó', text)

    def test_deleted_baseline_is_still_named(self):
        self._seal_base()
        self._check_out()
        pk, root = self.base.pk, self.base.manifiesto_raiz
        Inspeccion.objects.get(pk=pk).delete()
        text = self._report()
        self.assertIn(f'Se compara con Acta RPT-{pk:06d}', text)
        self.assertIn(root, text)
        self.assertIn('ya no está disponible', text)
        self.assertNotIn('ya no coincide', text)

    def test_old_format_baseline_warns_what_its_root_does_not_prove(self):
        self._seal_base()
        manifest = self.base.manifiesto
        for version in (1, 2, 99):  # la 99 no se puede leer: el acta se genera igual
            with self.subTest(version):
                manifest['version'] = version
                Inspeccion.objects.filter(pk=self.base.pk).update(manifiesto=manifest)
                text = self._check_out()
                self.assertIn(OLD_FORMAT, text)
                Inspeccion.objects.filter(pk=self.insp.pk).update(manifiesto=None, manifiesto_raiz=None)

    def test_changed_kind_shows_the_current_one_and_warns(self):
        self._seal_base()
        self._check_out()
        Inspeccion.objects.filter(pk=self.insp.pk).update(kind='CHECK_IN')
        with self.assertLogs('inspecciones.services.pdf_generator', level='ERROR'):
            text = self._report()
        self.assertIn('Tipo de inspección Entrada', text)
        self.assertIn('ya no coincide con lo sellado', text)
        self.assertIn('el tipo de inspección', text)

    def test_stored_manifest_that_does_not_give_its_root(self):
        self._seal_base()
        self._check_out()
        self.insp.refresh_from_db()
        manifest = self.insp.manifiesto
        leaf = next(h for h in manifest['hojas'] if h['tipo'] == 'inspeccion')
        leaf['metadatos'].update(kind='CHECK_IN', baseline=None)
        Inspeccion.objects.filter(pk=self.insp.pk).update(manifiesto=manifest, kind='CHECK_IN', baseline=None)
        with self.assertLogs('inspecciones.services.pdf_generator', level='ERROR'):
            text = self._report()
        self.assertIn('ya no coincide con lo sellado', text)
        self.assertIn('el manifiesto guardado no da su raíz', text)

    def test_nothing_from_another_client(self):
        self._seal_base()
        self._check_out()
        stranger = type(self.admin).objects.create_user(username='otro', password='x', role='ADMINISTRADOR')
        flat = Propiedad.objects.create(owner=stranger, nombre='Ajena', direccion='Ajena')
        Inspeccion.objects.filter(pk=self.base.pk).update(propiedad=flat)
        text = self._report()
        self.assertNotIn(pdf_generator._datetime(SEALED_AT), text)
        self.assertIn('ya no está disponible', text)

    def test_it_renders(self):
        self._seal_base()
        self._check_out()
        content = self._render()
        self.assertTrue(content.startswith(b'%PDF'))
