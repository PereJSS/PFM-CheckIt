"""
Lectores del manifiesto v3 (ADR-008): como el v2, más una hoja que sella el tipo de la
inspección y la raíz de la inspección con la que se compara. Aquí
se comprueba que todo lo que lee manifiestos lo entiende y que v1 y v2 no cambian; lo que se
sella al completar está en tests_seal_v3.py.
"""
import hashlib
import json

from django.conf import settings
from django.test import SimpleTestCase, TestCase

from propiedades.models import Propiedad
from users.models import User

from . import tests_paquete  # el módulo: importar sus clases de test las repetiría aquí
from .models import Evidencia, Inspeccion
from .services import merkle
from .services.manifiesto import VERSION_MANIFIESTO, diferencias_con_lo_sellado, leer_manifiesto
from .services.verificador_paquete import (
    datos_hoja,
    hojas_del_manifiesto,
    inspection_data,
    json_canonico,
    metadatos_sha256,
)
from .tests_manifiesto_v2 import FOTO, FOTO_2, SAL, SAL_2, hoja_checklist, hoja_foto, manifiesto_v2
from .tests_sellos import _texto
from .tests_verificacion import _Base, _hash

SALT_3 = '0f' * 16
BASELINE_ROOT = 'c' * 64


def inspection_leaf(inspeccion=7, propiedad=4, kind='CHECK_OUT', baseline='default', sal=SALT_3):
    if baseline == 'default':
        baseline = {'inspeccion': 5, 'raiz': BASELINE_ROOT}
    return {'tipo': 'inspeccion', 'metadatos': {
        'inspeccion': inspeccion, 'propiedad': propiedad, 'kind': kind, 'baseline': baseline, 'sal': sal,
    }}


def manifest_v3(leaves=None, **changes):
    if leaves is None:
        leaves = [hoja_foto(), hoja_foto(12, FOTO_2, SAL_2), inspection_leaf(), hoja_checklist()]
    return {**manifiesto_v2(leaves), 'version': 3, **changes}


def manifest_v2_sample():
    return manifiesto_v2([hoja_foto(), hoja_checklist()])


class InspectionLeafTest(SimpleTestCase):
    def test_vector_fijo(self):
        # Bytes exactos: si cambian, dejan de verificarse las raíces v3 ya selladas
        canonical = (
            b'{"baseline":{"inspeccion":5,"raiz":"' + b'c' * 64 + b'"},"inspeccion":7,'
            b'"kind":"CHECK_OUT","propiedad":4,"sal":"' + b'0f' * 16 + b'"}'
        )
        leaf = inspection_leaf()
        self.assertEqual(json_canonico(leaf['metadatos']), canonical)
        self.assertEqual(datos_hoja(leaf, 3), b'\x03' + hashlib.sha256(canonical).digest())
        self.assertIsNone(metadatos_sha256(leaf))

    def test_fotos_y_checklist_tienen_los_mismos_bytes_que_en_v2(self):
        for leaf in (hoja_foto(), hoja_checklist()):
            self.assertEqual(datos_hoja(leaf, 3), datos_hoja(leaf, 2))

    def test_combinaciones_validas(self):
        without_root = {'inspeccion': 5, 'raiz': None}
        for kind, baseline in ((None, None), ('CHECK_IN', None), ('CHECK_OUT', None), ('CHECK_OUT', without_root)):
            with self.subTest(kind=kind, baseline=baseline):
                self.assertEqual(len(datos_hoja(inspection_leaf(kind=kind, baseline=baseline), 3)), 33)

    def test_cada_dato_cambia_la_hoja(self):
        base = datos_hoja(inspection_leaf(), 3)
        for change in ({'inspeccion': 8}, {'propiedad': 9}, {'baseline': None}, {'sal': SAL},
                       {'baseline': {'inspeccion': 6, 'raiz': BASELINE_ROOT}},
                       {'baseline': {'inspeccion': 5, 'raiz': 'd' * 64}}):
            with self.subTest(change=change):
                self.assertNotEqual(datos_hoja(inspection_leaf(**change), 3), base)

    def test_mal_formada_es_un_error(self):
        extra = inspection_leaf()
        extra['metadatos']['otro'] = 1
        missing = inspection_leaf()
        del missing['metadatos']['baseline']
        cases = {
            'campo que no se conoce': extra,
            'sin un campo': missing,
            'sin metadatos': {'tipo': 'inspeccion'},
            'sal corta': inspection_leaf(sal='0f'),
            'tipo que no se conoce': inspection_leaf(kind='OTRO', baseline=None),
            'inspección que no es un entero': inspection_leaf(inspeccion=True),
            'propiedad que no es un entero': inspection_leaf(propiedad='4'),
            'entrada con referencia': inspection_leaf(kind='CHECK_IN'),
            'sin tipo y con referencia': inspection_leaf(kind=None),
            'referencia que no es un objeto': inspection_leaf(baseline=[5, BASELINE_ROOT]),
            'referencia con otro campo': inspection_leaf(baseline={'inspeccion': 5, 'raiz': None, 'x': 1}),
            'referencia sin id': inspection_leaf(baseline={'inspeccion': None, 'raiz': BASELINE_ROOT}),
            'raíz de referencia mal formada': inspection_leaf(baseline={'inspeccion': 5, 'raiz': 'C' * 64}),
            'referencia a sí misma': inspection_leaf(baseline={'inspeccion': 7, 'raiz': BASELINE_ROOT}),
            'referencia posterior': inspection_leaf(baseline={'inspeccion': 8, 'raiz': BASELINE_ROOT}),
            'referencia negativa': inspection_leaf(baseline={'inspeccion': -1, 'raiz': BASELINE_ROOT}),
            # La de un manifiesto sin hojas: es siempre la misma y no prueba nada
            'raíz del árbol vacío': inspection_leaf(baseline={'inspeccion': 5, 'raiz': hashlib.sha256(b'').hexdigest()}),
            'campo sin sellar junto a los metadatos': {**inspection_leaf(), 'kind': 'CHECK_IN'},
        }
        for name, leaf in cases.items():
            with self.subTest(name), self.assertRaises(ValueError):
                datos_hoja(leaf, 3)

    def test_en_v3_ninguna_hoja_admite_campos_sin_sellar(self):
        for leaf in (hoja_foto(), hoja_checklist()):
            extended = {**leaf, 'nota': 'x'}
            datos_hoja(extended, 2)  # en v2 se ignoraban y así sigue
            with self.subTest(leaf['tipo']), self.assertRaises(ValueError):
                datos_hoja(extended, 3)

    def test_en_v2_sigue_siendo_un_tipo_desconocido(self):
        with self.assertRaises(ValueError):
            datos_hoja(inspection_leaf(), 2)


class ManifestV3Test(SimpleTestCase):
    def test_todas_las_hojas_entran_en_el_arbol(self):
        manifest = manifest_v3()
        leaves = hojas_del_manifiesto(manifest)
        self.assertEqual([leaf[0] for leaf in leaves], [1, 1, 3, 2])
        self.assertEqual(leer_manifiesto(manifest), (3, 2))

    def test_sin_checklist_y_sin_fotos(self):
        self.assertEqual(leer_manifiesto(manifest_v3([hoja_foto(), inspection_leaf()])), (3, 1))
        self.assertEqual(leer_manifiesto(manifest_v3([inspection_leaf()])), (3, 0))

    def test_la_hoja_de_inspeccion_es_una_y_va_tras_las_fotos(self):
        photo, inspection, checklist = hoja_foto(), inspection_leaf(), hoja_checklist()
        for leaves in ([photo, checklist], [inspection, photo], [photo, checklist, inspection],
                       [photo, inspection, inspection], []):
            with self.subTest([leaf['tipo'] for leaf in leaves]), self.assertRaises(ValueError):
                hojas_del_manifiesto(manifest_v3(leaves))

    def test_la_inspeccion_del_manifiesto_es_la_sellada(self):
        with self.assertRaises(ValueError):
            hojas_del_manifiesto(manifest_v3(inspeccion=8))

    def test_el_manifiesto_no_admite_campos_que_no_conoce(self):
        with self.assertRaises(ValueError):
            hojas_del_manifiesto(manifest_v3(kind='CHECK_IN'))

    def test_los_datos_generales_son_los_unicos_posibles(self):
        # No entran en la raíz: otro valor parecería sellado sin estarlo
        for changes in ({'algoritmo': 'sha512'}, {'arbol': {'nota': 'x'}}, {'inspeccion': 7.0}):
            with self.subTest(changes), self.assertRaises(ValueError):
                hojas_del_manifiesto(manifest_v3(**changes))
            hojas_del_manifiesto({**manifest_v2_sample(), **changes})  # en v2 no cambia nada

    def test_dos_hojas_de_la_misma_evidencia(self):
        with self.assertRaises(ValueError):
            hojas_del_manifiesto(manifest_v3([hoja_foto(), hoja_foto(sha256=FOTO_2), inspection_leaf()]))

    def test_se_genera_v3(self):
        self.assertEqual(VERSION_MANIFIESTO, 3)


class PublicVerifierV3Test(_Base):
    def test_prueba_de_una_foto_sin_revelar_la_inspeccion(self):
        baseline = self.inspeccion
        self.inspeccion = self._inspeccion()
        ev = self._evidencia(_hash(1))
        manifest = manifest_v3(
            [hoja_foto(ev.pk, _hash(1)), inspection_leaf(self.inspeccion.pk, baseline={
                'inspeccion': baseline.pk, 'raiz': BASELINE_ROOT,
            }), hoja_checklist()], inspeccion=self.inspeccion.pk,
        )
        manifest['raiz'] = merkle.raiz(hojas_del_manifiesto(manifest)).hex()
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(
            estado=Inspeccion.Estado.COMPLETADA, manifiesto=manifest, manifiesto_raiz=manifest['raiz'],
        )
        data = self._consultar(_hash(1))
        self.assertEqual(data['anomalias'], 0)
        m = data['manifiestos'][0]
        self.assertEqual((m['version'], m['indice'], m['total']), (3, 0, 3))
        rebuilt = b'\x01' + bytes.fromhex(_hash(1)) + bytes.fromhex(m['metadatos_sha256'])
        self.assertTrue(merkle.verificar_inclusion(
            rebuilt, 0, 3, [bytes.fromhex(p) for p in m['prueba']], bytes.fromhex(m['raiz']),
        ))
        for private in ('CHECK_OUT', 'baseline', 'propiedad', BASELINE_ROOT, SALT_3):
            self.assertNotIn(private, json.dumps(data))


class _WithV3(tests_paquete._ConExpediente):
    """El expediente v2 de prueba con la hoja de inspección añadida y otra inspección anterior."""

    version_manifiesto = 2
    kind = 'CHECK_OUT'
    baseline_root = BASELINE_ROOT

    def _crear_expediente(self, n=2):
        owner = User.objects.create_user(username='baseline_owner', password='Pass1234!', role=User.Role.ADMIN)
        prop = Propiedad.objects.create(owner=owner, nombre='Otra', direccion='Otra')
        self.baseline_id = Inspeccion.objects.create(propiedad=prop).pk
        super()._crear_expediente(n)

    def _pasar_a_v2(self):
        super()._pasar_a_v2()
        self._to_v3()

    def _to_v3(self):
        pk = self.inspeccion.pk
        manifest = Inspeccion.objects.values_list('manifiesto', flat=True).get(pk=pk)
        photos = [leaf for leaf in manifest['hojas'] if leaf['tipo'] == 'foto']
        baseline = {'inspeccion': self.baseline_id, 'raiz': self.baseline_root} if self.kind == 'CHECK_OUT' else None
        leaf = inspection_leaf(pk, self.prop.pk, self.kind, baseline)
        manifest.update(version=3, hojas=[
            *photos, leaf, *(leaf for leaf in manifest['hojas'] if leaf['tipo'] == 'checklist'),
        ])
        manifest['raiz'] = merkle.raiz(hojas_del_manifiesto(manifest)).hex()
        Inspeccion.objects.filter(pk=pk).update(manifiesto=manifest, manifiesto_raiz=manifest['raiz'])


class _RealV3(_WithV3):
    """Lo sellado son los datos de la BD, con un checklist real: nada difiere de entrada."""

    def _antes_de_congelar(self):
        tests_paquete.PaqueteGeneradoV2Test._antes_de_congelar(self)
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(kind=self.kind, baseline_id=self.baseline_id)

    def _pasar_a_v2(self):
        self._to_v3()


class PackageVerifierV3Test(_WithV3, tests_paquete.PaqueteVerificadorV2Test):
    """Los mismos ataques que contra un v2, más los de la hoja de inspección."""

    def test_paquete_v2_intacto_verifica_tambien_el_checklist(self):
        result = self._verificar()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('versión 3', result.stdout)
        self.assertIn('checklist sellado (hoja 3)', result.stdout)
        self.assertIn(f'inspección de salida, comparada con la {self.baseline_id}', result.stdout)
        self.assertIn(BASELINE_ROOT, result.stdout)

    def test_el_expediente_ensena_lo_sellado(self):
        with open(self._ruta('expediente.json')) as f:
            shown = json.load(f)
        self.assertEqual(shown['inspeccion']['propiedad_id'], self.prop.pk)
        self.assertEqual(shown['inspeccion']['kind'], 'CHECK_OUT')
        self.assertEqual(shown['inspeccion']['baseline'], {'inspeccion': self.baseline_id, 'raiz': BASELINE_ROOT})
        self.assertIn('versión 3', shown['checklist']['nota'])
        self.assertTrue(all(ficha['metadatos_sellados'] for ficha in shown['evidencias']))
        with open(self._ruta('LEEME.txt')) as f:
            readme = f.read()
        self.assertIn('versión 3', readme)
        self.assertIn('No demuestra que no hubiera otra', ' '.join(readme.split()))

    def test_inspeccion_cambiada_en_el_expediente_no_verifica(self):
        for field, value in (('id', 999), ('propiedad_id', 999), ('kind', 'CHECK_IN'), ('baseline', None)):
            with self.subTest(field=field):
                with open(self._ruta('expediente.json')) as f:
                    original = f.read()

                def change(e):
                    e['inspeccion'][field] = value
                self._editar_expediente(change)
                self._falla(f'{field} de la inspección en expediente.json no es lo sellado')
                with open(self._ruta('expediente.json'), 'w') as f:
                    f.write(original)

    def test_referencia_omitida_en_el_expediente_no_verifica(self):
        self._editar_expediente(lambda e: e['inspeccion'].pop('baseline'))
        self._falla('baseline de la inspección en expediente.json no es lo sellado')

    def test_referencia_cambiada_en_el_manifiesto_no_verifica(self):
        def change(m):
            m['hojas'][2]['metadatos']['baseline']['raiz'] = 'd' * 64
        self._editar_manifiesto(change)
        self._falla('raíz recalculada')
        # Y con la raíz rehecha, la que falla es la del sello
        self._editar_manifiesto(lambda m: None, rehacer_raiz=True)
        self._falla('raiz.tst sella')

    def test_numero_con_decimales_en_el_expediente_no_verifica(self):
        def change(e):
            e['inspeccion']['id'] = float(e['inspeccion']['id'])
        self._editar_expediente(change)
        self._falla('RESULTADO: FALLO')


class PackageVerifierV3CheckInTest(_WithV3, tests_paquete.PaqueteVerificadorV2Test):
    kind = 'CHECK_IN'

    def test_paquete_v2_intacto_verifica_tambien_el_checklist(self):
        result = self._verificar()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('inspección de entrada', result.stdout)
        self.assertNotIn('comparada con', result.stdout)


class PackageWithoutBaselineRootTest(_WithV3, tests_paquete._ConPaqueteExtraido, TestCase):
    """Salida cuya referencia estaba reabierta al completarla, y sin checklist."""

    baseline_root = None
    con_checklist = False

    def test_verifica_y_lo_dice(self):
        result = self._verificar()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f'comparada con la {self.baseline_id} (sin raíz con la que comprobarla)', result.stdout)


class OldPackageWithInventedInspectionTest(tests_paquete._ConPaqueteExtraido, TestCase):
    """En v1 y v2 el tipo no se sella: si el expediente lo enseña, alguien lo ha añadido."""

    version_manifiesto = 2
    _editar_expediente = tests_paquete.PaqueteVerificadorV2Test._editar_expediente
    _rehacer_sumas = tests_paquete.PaqueteVerificadorV2Test._rehacer_sumas

    def test_tipo_inventado_no_verifica(self):
        self._editar_expediente(lambda e: e['inspeccion'].update(kind='CHECK_OUT'))
        result = self._verificar()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('kind de la inspección no está en el manifiesto sellado', result.stdout)


    def test_expediente_sin_los_datos_de_la_inspeccion(self):
        for value in (None, 5, [{'kind': 'CHECK_IN'}]):
            self._editar_expediente(lambda e, value=value: e.update(inspeccion=value))
            result = self._verificar()
            with self.subTest(value):
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn('expediente.json no trae los datos de la inspección', result.stdout)

    def test_ficha_con_un_archivo_que_no_es_texto(self):
        self._editar_expediente(lambda e: e['evidencias'][0].update(archivo=5))
        result = self._verificar()
        self.assertEqual((result.returncode, result.stderr), (1, ''))
        self.assertIn('RESULTADO: FALLO', result.stdout)


class ReopenedPackageV3Test(_RealV3, tests_paquete._ConPaqueteExtraido, TestCase):
    """Un v3 sellado, reabierto y vuelto a completar: viaja archivado y todo verifica."""

    setUp = tests_paquete.PaqueteReabiertoV2Test.setUp

    def test_el_v3_archivado_verifica(self):
        result = self._verificar()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        with open(self._ruta('manifiestos_anteriores/01_manifiesto.json')) as f:
            archived = json.load(f)
        self.assertEqual((archived['manifiesto']['version'], archived['raiz']), (3, self.primera))
        self.assertIn(f'manifiestos_anteriores/01_manifiesto.json: raíz {self.primera}', result.stdout)


class V1WithForeignLeafTypeTest(tests_paquete._ConExpediente, TestCase):
    def test_un_campo_tipo_en_un_v1_no_se_toma_por_la_inspeccion(self):
        self._crear_expediente()
        manifest = self.inspeccion.manifiesto
        manifest['hojas'][0]['tipo'] = 'inspeccion'
        self.assertIsNone(inspection_data(manifest))
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(manifiesto=manifest)
        self.inspeccion.refresh_from_db()
        tests_paquete._construir(self.inspeccion).close()  # daba KeyError: un 500


class SealedStateV3Test(_RealV3, TestCase):
    """El acta, el webhook y la reapertura de una inspección sellada con v3."""

    def setUp(self):
        self._crear_expediente()

    def _report(self):
        from .services import pdf_generator as pdf
        styles = pdf._styles()
        return ' '.join(' '.join(_texto(section).split()) for section in (
            pdf._verify_section(self.inspeccion, styles),
            pdf._seccion_checklist(self.inspeccion, styles, {}),
            pdf._seccion_manifiesto(self.inspeccion, styles),
        ))

    def test_el_acta_dice_que_cubre_el_sello(self):
        self.assertEqual(diferencias_con_lo_sellado(self.inspeccion), [])
        text = self._report()
        self.assertIn('las fotos y lo que declaró el operario', text)
        self.assertIn('sellado en la última hoja del manifiesto', text)
        self.assertIn('Sellado en la última hoja del manifiesto', text)
        self.assertIn('También sella el tipo de inspección', text)
        self.assertNotIn('ya no coincide', text)

    def test_solo_v3_dice_que_sella_el_tipo(self):
        from .services.pdf_generator import _manifest_scope
        self.assertNotIn('tipo de inspección', _manifest_scope(1) + _manifest_scope(2) + _manifest_scope(None))

    def test_el_acta_avisa_si_un_dato_cambio_tras_sellar(self):
        Evidencia.objects.filter(pk=self.fotos[0].pk).update(estancia='Otra')
        self.assertEqual(
            diferencias_con_lo_sellado(self.inspeccion), [f'estancia de la evidencia {self.fotos[0].pk}'],
        )
        with self.assertLogs('inspecciones.services.pdf_generator', level='ERROR'):
            self.assertIn('ya no coincide con lo sellado', self._report())

    def test_manifiesto_de_otra_inspeccion_o_propiedad(self):
        self.inspeccion.propiedad_id += 1
        self.assertEqual(diferencias_con_lo_sellado(self.inspeccion), ['la propiedad'])
        self.inspeccion.refresh_from_db()
        # Todo lo demás cuadra: solo cambia de qué inspección dice ser
        manifest = self.inspeccion.manifiesto
        leaf = next(leaf for leaf in manifest['hojas'] if leaf['tipo'] == 'inspeccion')
        leaf['metadatos']['inspeccion'] = manifest['inspeccion'] = self.inspeccion.pk + 1
        self.assertEqual(diferencias_con_lo_sellado(self.inspeccion), ['la inspección'])

    def test_el_paquete_avisa_si_la_propiedad_cambio(self):
        def warnings():
            package = tests_paquete._abrir(tests_paquete._construir(self.inspeccion))
            return json.loads(package.read('expediente.json'))['avisos']

        self.assertEqual(warnings(), [])
        other = Propiedad.objects.create(owner=self.admin, nombre='Otra', direccion='Otra')
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(propiedad=other)
        self.inspeccion.refresh_from_db()
        self.assertEqual(len(warnings()), 1)
        self.assertIn(f'propiedad {self.prop.pk}', warnings()[0])

    def test_el_webhook_cuenta_las_fotos(self):
        from integraciones.salientes import _testigo_manifiesto
        data = _testigo_manifiesto(self.inspeccion.pk)
        self.assertEqual((data['version'], data['hojas'], data['evidencias']), (3, 4, 2))

    def test_reabrir_archiva_el_v3_tal_cual(self):
        from .services.manifiesto import reabrir_manifiesto
        sealed = self.inspeccion.manifiesto
        reabrir_manifiesto(self.inspeccion.pk)
        self.inspeccion.refresh_from_db()
        archived = self.inspeccion.manifiestos_anteriores[-1]
        self.assertEqual(archived['manifiesto'], sealed)
        self.assertNotIn('checklist', archived)


class FrontendVectorV3Test(SimpleTestCase):
    def test_respuesta_v3(self):
        """El navegador comprueba en JS este mismo caso; si cambia el formato, esto falla."""
        path = settings.BASE_DIR.parent / 'frontend/src/utils/__tests__/vectores_verificacion.json'
        case = json.loads(path.read_text(encoding='utf-8'))['respuesta_v3']
        manifest = case['manifiesto']
        leaves = hojas_del_manifiesto(manifest)
        leaf = manifest['hojas'][case['indice']]
        self.assertEqual(manifest['version'], 3)
        self.assertEqual((leaf['sha256'], metadatos_sha256(leaf)), (case['foto'], case['metadatos_sha256']))
        self.assertEqual((leaves[case['indice']].hex(), len(leaves)), (case['hoja'], case['total']))
        self.assertEqual(merkle.raiz(leaves).hex(), case['raiz'])
        self.assertEqual([p.hex() for p in merkle.prueba_inclusion(leaves, case['indice'])], case['prueba'])
