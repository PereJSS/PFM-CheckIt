"""El completado sella un manifiesto v3 (ADR-008): qué tipo y qué referencia lleva, y que lo
generado de verdad lo entienden verificar.py, el verificador público y el acta."""
import hashlib
import json

from django.test import TestCase
from django.utils import timezone

from propiedades.models import Propiedad
from users.models import User

from . import tests_paquete
from .models import Inspeccion
from .services.manifiesto import construir_manifiesto, diferencias_con_lo_sellado, reabrir_manifiesto
from .services.verificacion import buscar
from .services.verificador_paquete import inspection_data
from .tests_check_in_out import _TwoClients

COMPLETED = Inspeccion.Estado.COMPLETADA


class SealedInspectionTest(_TwoClients, TestCase):
    def _complete(self, inspection, seal=True):
        inspection.estado = COMPLETED
        inspection.save(update_fields=['estado'])
        if seal:
            Inspeccion.objects.filter(pk=inspection.pk).update(
                manifiesto_tsa_token=b'token', manifiesto_tsa_timestamp=timezone.now(),
            )
        inspection.refresh_from_db()
        return inspection

    def _new(self, **fields):
        return self._inspection(done=False, **fields)

    def _photo(self, inspection, n=1):
        return inspection.evidencias.create(
            foto=f'evidencias/{n}.jpg', hash_sha256=hashlib.sha256(bytes([n])).hexdigest(), estancia='Salón',
        )

    def _sealed(self, inspection):
        self.assertEqual(inspection.manifiesto['version'], 3)
        return {k: v for k, v in inspection_data(inspection.manifiesto).items() if k != 'sal'}

    def _base(self, **kwargs):
        base = self._new()
        self._photo(base)
        return self._complete(base, **kwargs)

    def test_every_kind_is_sealed(self):
        for kind in (None, 'CHECK_IN', 'CHECK_OUT'):
            with self.subTest(kind):
                done = self._complete(self._new(kind=kind))
                self.assertEqual(self._sealed(done), {
                    'inspeccion': done.pk, 'propiedad': self.flat.pk, 'kind': kind, 'baseline': None,
                })

    def test_empty_kind_is_sealed_as_null(self):
        # Solo posible desde la shell: la API y el admin guardan NULL
        self.assertIsNone(self._sealed(self._complete(self._new(kind='')))['kind'])

    def test_check_out_seals_the_root_of_its_baseline(self):
        base = self._base()
        done = self._complete(self._new(kind='CHECK_OUT', baseline=base))
        self.assertEqual(self._sealed(done)['baseline'], {'inspeccion': base.pk, 'raiz': base.manifiesto_raiz})

    def test_the_root_is_the_current_one_and_not_the_one_in_memory(self):
        base = self._base()
        target = self._new(kind='CHECK_OUT', baseline=base)
        target.baseline.manifiesto_raiz  # deja la referencia cargada en la instancia
        reabrir_manifiesto(base.pk)
        # Directo: congelar_manifiesto vuelve a leer la inspección, y no llegaría la de memoria
        sealed = inspection_data(construir_manifiesto(target))
        self.assertEqual(sealed['baseline'], {'inspeccion': base.pk, 'raiz': None})

    def test_without_a_usable_root_it_is_null_and_completing_works(self):
        unsealed, moved = self._base(seal=False), self._base()
        Inspeccion.objects.filter(pk=moved.pk).update(propiedad=self.flat2)
        # v1 sin fotos: su raíz es la del árbol vacío, igual para todas
        empty = self._base()
        Inspeccion.objects.filter(pk=empty.pk).update(manifiesto_raiz=hashlib.sha256(b'').hexdigest())
        never = self._inspection()  # completada sin manifiesto
        malformed = self._base()  # verificar.py rechazaría la hoja entera
        Inspeccion.objects.filter(pk=malformed.pk).update(manifiesto_raiz='C' * 64)
        for label, base in (('unsealed', unsealed), ('moved', moved), ('empty', empty), ('no manifest', never),
                            ('malformed', malformed)):
            with self.subTest(label):
                done = self._complete(self._new(kind='CHECK_OUT', baseline=base))
                self.assertEqual(self._sealed(done)['baseline'], {'inspeccion': base.pk, 'raiz': None})

    def test_impossible_baselines_do_not_block_completing(self):
        target = self._new(kind='CHECK_OUT')
        later = self._base()
        Inspeccion.objects.filter(pk=target.pk).update(baseline=later)
        check_in = self._new(kind='CHECK_IN', baseline=self._base())
        for label, inspection in (('later', target), ('check in', check_in)):
            with self.subTest(label), self.assertLogs('inspecciones.services.manifiesto', level='ERROR'):
                self.assertIsNone(self._sealed(self._complete(inspection))['baseline'])

    def test_leaves_go_photos_inspection_checklist(self):
        done = self._new()
        self._photo(done, 1)
        self._photo(done, 2)
        self._complete(done)
        self.assertEqual([leaf['tipo'] for leaf in done.manifiesto['hojas']], ['foto', 'foto', 'inspeccion'])

    def test_no_names_nor_addresses(self):
        done = self._complete(self._new(kind='CHECK_OUT', baseline=self._base()))
        text = json.dumps(done.manifiesto, ensure_ascii=False)
        for private in (self.flat.nombre, self.flat.direccion, self.operario.username, self.admin.username):
            self.assertNotIn(private, text)

    def test_differences_after_sealing(self):
        base = self._base()
        done = self._complete(self._new(kind='CHECK_OUT', baseline=base))
        self.assertEqual(diferencias_con_lo_sellado(done), [])
        other = self._base()
        for label, change, text in (
            ('kind', {'kind': 'CHECK_IN'}, 'el tipo de inspección'),
            ('other baseline', {'baseline': other}, 'la inspección de referencia'),
            ('removed baseline', {'baseline': None}, 'la inspección de referencia'),
            ('flat', {'propiedad': self.flat2}, 'la propiedad'),
        ):
            with self.subTest(label):
                Inspeccion.objects.filter(pk=done.pk).update(**change)
                done = Inspeccion.objects.get(pk=done.pk)
                self.assertEqual(diferencias_con_lo_sellado(done), [text])
                Inspeccion.objects.filter(pk=done.pk).update(kind='CHECK_OUT', baseline=base, propiedad=self.flat)

    def test_reopening_or_deleting_the_baseline_is_not_a_difference(self):
        base = self._base()
        done = self._complete(self._new(kind='CHECK_OUT', baseline=base))
        root = base.manifiesto_raiz
        reabrir_manifiesto(base.pk)
        self.assertEqual(diferencias_con_lo_sellado(Inspeccion.objects.get(pk=done.pk)), [])
        # La raíz sellada sigue estando entre las archivadas de la referencia
        self.assertEqual(Inspeccion.objects.get(pk=base.pk).manifiestos_anteriores[-1]['raiz'], root)
        Inspeccion.objects.get(pk=base.pk).delete()
        done = Inspeccion.objects.get(pk=done.pk)
        self.assertIsNone(done.baseline_id)
        self.assertEqual(diferencias_con_lo_sellado(done), [])
        self.assertEqual(self._sealed(done)['baseline'], {'inspeccion': base.pk, 'raiz': root})

    def test_public_verifier_finds_a_photo(self):
        done = self._new(kind='CHECK_OUT', baseline=self._base())
        photo = self._photo(done, 3)
        self._complete(done)
        answer = buscar(done.clave_verificacion, photo.hash_sha256)
        self.assertNotIn('CHECK_OUT', json.dumps(answer, default=str))
        self.assertIsNotNone(answer)


class GeneratedPackageV3Test(tests_paquete._ConPaqueteExtraido, TestCase):
    """Un v3 tal como lo genera el completado, con fotos y checklist reales."""

    version_manifiesto = None

    def _antes_de_congelar(self):
        tests_paquete.PaqueteGeneradoV2Test._antes_de_congelar(self)
        # Id menor que el de la inspección, que ya existe
        self.base_pk = self.inspeccion.pk - 1
        Inspeccion.objects.filter(pk=self.base_pk).delete()
        Inspeccion.objects.create(pk=self.base_pk, propiedad=self.prop)
        Inspeccion.objects.filter(pk=self.base_pk).update(
            estado=COMPLETED, manifiesto_raiz='c' * 64, manifiesto_tsa_token=b'token',
        )
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(kind='CHECK_OUT', baseline_id=self.base_pk)

    def _crear_expediente(self, n=2):
        # Gasta un id: el de la referencia tiene que ser positivo
        owner = User.objects.create_user(username='id_owner', password='Pass1234!', role=User.Role.ADMIN)
        flat = Propiedad.objects.create(owner=owner, nombre='Otra', direccion='Otra')
        Inspeccion.objects.create(propiedad=flat)
        super()._crear_expediente(n)

    def test_verifies_and_says_what_it_is(self):
        result = self._verificar()
        self.assertEqual((result.returncode, result.stderr), (0, ''), result.stdout)
        self.assertIn('versión 3', result.stdout)
        self.assertIn(f'inspección de salida, comparada con la {self.base_pk} (raíz {"c" * 64})', result.stdout)
        self.assertIn('checklist sellado', result.stdout)
        with open(self._ruta('expediente.json')) as f:
            shown = json.load(f)['inspeccion']
        self.assertEqual(
            (shown['kind'], shown['baseline'], shown['propiedad_id']),
            ('CHECK_OUT', {'inspeccion': self.base_pk, 'raiz': 'c' * 64}, self.prop.pk),
        )
