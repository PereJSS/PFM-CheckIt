"""
Formato del manifiesto v2 (ADR-005): la referencia única que comparten el backend y
verificar.py. Las hojas v2 sellan la foto junto con sus metadatos (con sal) y una hoja
final con el checklist; v1 sigue siendo solo el hash de cada foto.
"""
import hashlib
import re
from datetime import datetime, timezone
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from propiedades.models import PlantillaChecklist, Propiedad
from users.models import User

from .models import Evidencia, Inspeccion, PuntoInspeccion
from .services import merkle
from .services.verificador_paquete import (
    MAX_BYTES_HOJA,
    datos_hoja,
    hojas_del_manifiesto,
    json_canonico,
    metadatos_sha256,
    raiz,
    version_de,
)

FOTO = hashlib.sha256(b'foto 1').hexdigest()
FOTO_2 = hashlib.sha256(b'foto 2').hexdigest()
SAL = '00112233445566778899aabbccddeeff'
SAL_2 = 'ffeeddccbbaa99887766554433221100'


def hoja_foto(evidencia=11, sha256=FOTO, sal=SAL, **cambios):
    metadatos = {
        'evidencia': evidencia, 'estancia': 'Cocina', 'descripcion': None, 'punto': 3,
        'capturada_en': '2026-11-27T10:00:00+00:00', 'sal': sal,
    }
    metadatos.update(cambios)
    return {'tipo': 'foto', 'evidencia': evidencia, 'sha256': sha256, 'metadatos': metadatos}


def hoja_checklist(sal=SAL_2):
    return {
        'tipo': 'checklist', 'sal': sal,
        'checklist': {'formato': 1, 'plantilla': 'Piso', 'plantilla_version': 2, 'estancias': [
            {'nombre': 'Cocina', 'puntos': [{'id': 3, 'texto': 'Horno', 'requiere_foto': True,
                                              'resultado': 'OK', 'nota': '', 'marcado_en': None,
                                              'evidencias': [11]}]},
        ]},
    }


def manifiesto_v2(hojas=None):
    hojas = hojas if hojas is not None else [hoja_foto(), hoja_foto(12, FOTO_2, SAL_2), hoja_checklist()]
    return {'version': 2, 'inspeccion': 7, 'algoritmo': 'sha256', 'arbol': 'RFC6962-SHA256', 'hojas': hojas}


class JsonCanonicoTest(SimpleTestCase):
    def test_claves_ordenadas_sin_espacios_y_utf8(self):
        self.assertEqual(
            json_canonico({'b': 'ñ', 'a': [1, None, True], 'c': {'z': 0, 'y': ''}}),
            '{"a":[1,null,true],"b":"ñ","c":{"y":"","z":0}}'.encode('utf-8'),
        )

    def test_rechaza_decimales_aunque_esten_anidados(self):
        # Python y otros lenguajes no escriben igual los decimales: fuera del formato
        for valor in (1.5, {'a': [0.0]}, {'a': {'b': float('nan')}}):
            with self.subTest(valor=valor), self.assertRaises(ValueError):
                json_canonico(valor)

    def test_rechaza_anidamientos_desmesurados_sin_agotar_la_pila(self):
        # Un manifiesto guardado muy anidado no debe dar RecursionError (un 500 en el endpoint público)
        profundo = {}
        for _ in range(5000):
            profundo = {'a': profundo}
        with self.assertRaises(ValueError):
            json_canonico(profundo)

    def test_rechaza_claves_que_no_son_texto(self):
        with self.assertRaises(ValueError):
            json_canonico({1: 'a'})


class VersionTest(SimpleTestCase):
    def test_sin_version_es_v1(self):
        self.assertEqual(version_de({'hojas': []}), 1)
        self.assertEqual(version_de({'version': 1, 'hojas': []}), 1)
        self.assertEqual(version_de({'version': 2, 'hojas': []}), 2)

    def test_version_desconocida_o_mal_formada_es_un_error(self):
        for version in (4, 0, '2', True, None, 2.0):
            with self.subTest(version=version), self.assertRaises(ValueError):
                version_de({'version': version, 'hojas': []})


class DatosHojaV1Test(SimpleTestCase):
    def test_es_el_hash_de_la_foto(self):
        self.assertEqual(datos_hoja({'evidencia': 1, 'sha256': FOTO}, 1), bytes.fromhex(FOTO))

    def test_hash_mal_formado_es_un_error(self):
        for sha256 in (FOTO.upper(), FOTO[:-1], None, 'z' * 64):
            with self.subTest(sha256=sha256), self.assertRaises(ValueError):
                datos_hoja({'evidencia': 1, 'sha256': sha256}, 1)


class DatosHojaV2Test(SimpleTestCase):
    def test_hoja_de_foto_une_foto_y_metadatos_con_su_tipo(self):
        hoja = hoja_foto()
        esperado = (
            b'\x01' + bytes.fromhex(FOTO)
            + hashlib.sha256(json_canonico(hoja['metadatos'])).digest()
        )
        self.assertEqual(datos_hoja(hoja, 2), esperado)
        self.assertEqual(len(esperado), 65)
        self.assertEqual(metadatos_sha256(hoja), hashlib.sha256(json_canonico(hoja['metadatos'])).hexdigest())

    def test_vector_fijo_de_hoja_de_foto(self):
        # Bytes exactos: si cambia, cambian todas las raíces v2 ya selladas
        self.assertEqual(
            json_canonico(hoja_foto()['metadatos']),
            b'{"capturada_en":"2026-11-27T10:00:00+00:00","descripcion":null,"estancia":"Cocina",'
            b'"evidencia":11,"punto":3,"sal":"00112233445566778899aabbccddeeff"}',
        )

    def test_cualquier_metadato_cambia_la_hoja(self):
        base = datos_hoja(hoja_foto(), 2)
        for cambio in ({'estancia': 'Baño'}, {'descripcion': 'Mancha'}, {'punto': None},
                       {'capturada_en': None}, {'sal': SAL_2}):
            with self.subTest(cambio=cambio):
                self.assertNotEqual(datos_hoja(hoja_foto(**cambio), 2), base)

    def test_hoja_del_checklist(self):
        hoja = hoja_checklist()
        esperado = b'\x02' + hashlib.sha256(
            json_canonico({'checklist': hoja['checklist'], 'sal': hoja['sal']})
        ).digest()
        self.assertEqual(datos_hoja(hoja, 2), esperado)
        self.assertEqual(len(esperado), 33)
        self.assertIsNone(metadatos_sha256(hoja))

    def test_hoja_v2_mal_formada_es_un_error(self):
        sin_metadatos = hoja_foto()
        del sin_metadatos['metadatos']
        otra_evidencia = hoja_foto()
        otra_evidencia['metadatos']['evidencia'] = 99
        casos = {
            'tipo desconocido': {**hoja_foto(), 'tipo': 'video'},
            'sin tipo': {k: v for k, v in hoja_foto().items() if k != 'tipo'},
            'sin metadatos': sin_metadatos,
            'sal corta': hoja_foto(sal=SAL[:-2]),
            'sal en mayúsculas': hoja_foto(sal=SAL.upper()),
            'sin sal': {**hoja_foto(), 'metadatos': {'evidencia': 11}},
            # La evidencia que se busca en el paquete tiene que ser la sellada
            'evidencia distinta de la sellada': otra_evidencia,
            'checklist sin sal': {k: v for k, v in hoja_checklist().items() if k != 'sal'},
            'checklist que no es un objeto': {**hoja_checklist(), 'checklist': []},
            'decimal en los metadatos': hoja_foto(punto=1.0),
            'no es un objeto': ['foto'],
        }
        for nombre, hoja in casos.items():
            with self.subTest(nombre), self.assertRaises(ValueError):
                datos_hoja(hoja, 2)


class TopesTest(SimpleTestCase):
    def test_hoja_demasiado_grande(self):
        with self.assertRaises(ValueError):
            datos_hoja(hoja_foto(descripcion='x' * (MAX_BYTES_HOJA + 1)), 2)

    def test_checklist_grande_pero_razonable(self):
        # Cientos de puntos con nota caben
        hoja = hoja_checklist()
        hoja['checklist']['estancias'][0]['puntos'] *= 500
        self.assertEqual(len(datos_hoja(hoja, 2)), 33)


class HojasDelManifiestoTest(SimpleTestCase):
    def test_v1_son_los_hashes_de_las_fotos(self):
        manifiesto = {'version': 1, 'hojas': [{'evidencia': 1, 'sha256': FOTO}, {'evidencia': 2, 'sha256': FOTO_2}]}
        self.assertEqual(hojas_del_manifiesto(manifiesto), [bytes.fromhex(FOTO), bytes.fromhex(FOTO_2)])

    def test_v2_da_la_raiz_del_mismo_arbol(self):
        manifiesto = manifiesto_v2()
        hojas = hojas_del_manifiesto(manifiesto)
        self.assertEqual(hojas, [datos_hoja(h, 2) for h in manifiesto['hojas']])
        # verificar.py y el backend calculan la misma raíz
        self.assertEqual(raiz(hojas), merkle.raiz(hojas))

    def test_v2_sin_checklist_es_valido(self):
        self.assertEqual(len(hojas_del_manifiesto(manifiesto_v2([hoja_foto()]))), 1)

    def test_el_checklist_solo_puede_ser_la_ultima_hoja_y_una_vez(self):
        for hojas in ([hoja_checklist(), hoja_foto()], [hoja_foto(), hoja_checklist(), hoja_checklist(SAL)]):
            with self.subTest(hojas=[h['tipo'] for h in hojas]), self.assertRaises(ValueError):
                hojas_del_manifiesto(manifiesto_v2(hojas))

    def test_v2_no_admite_dos_hojas_de_la_misma_evidencia(self):
        with self.assertRaises(ValueError):
            hojas_del_manifiesto(manifiesto_v2([hoja_foto(), hoja_foto(sha256=FOTO_2, sal=SAL_2)]))

    def test_hojas_que_no_son_una_lista(self):
        with self.assertRaises(ValueError):
            hojas_del_manifiesto({'version': 2, 'hojas': {'0': hoja_foto()}})


# Generación (sesión 5): lo que se congela al completar es v2
_PLANTILLA = {'estancias': [
    {'nombre': 'Cocina', 'puntos': [{'texto': 'Encimera'}, {'texto': 'Horno', 'requiere_foto': True}]},
]}
_SAL_HEX = re.compile(r'^[0-9a-f]{32}$')


class GenerateManifestTest(TestCase):
    """Lo que congela el completado. Desde ADR-008, un v3: aquí, las fotos y el checklist, que
    son como en v2; la hoja de la inspección está en tests_seal_v3.py."""

    def setUp(self):
        self.admin = User.objects.create_user(username='admin_v2', password='x', role=User.Role.ADMIN)
        prop = Propiedad.objects.create(owner=self.admin, nombre='Prop', direccion='C1')
        self.insp = Inspeccion.objects.create(propiedad=prop)

    def _evidencia(self, sha256, **campos):
        return Evidencia.objects.create(inspeccion=self.insp, foto='evidencias/x.jpg', hash_sha256=sha256, **campos)

    def _checklist(self):
        from .services.checklist import instanciar_checklist
        plantilla = PlantillaChecklist.objects.create(owner=self.admin, nombre='Piso', estructura=_PLANTILLA)
        instanciar_checklist(self.insp, plantilla)
        return PuntoInspeccion.objects.get(inspeccion=self.insp, texto='Horno')

    def _construir(self):
        from .services.manifiesto import construir_manifiesto
        return construir_manifiesto(self.insp)

    def test_cada_foto_sella_sus_metadatos_tal_cual_estan(self):
        e1 = self._evidencia(
            FOTO, estancia='Cocina', descripcion='Horno sucio',
            capturada_en=datetime(2026, 11, 27, 10, 0, tzinfo=timezone.utc),
        )
        # Lo vacío se sella como None, sin normalizar a ''
        e2 = self._evidencia(FOTO_2)
        m = self._construir()
        self.assertEqual(m['version'], 3)
        self.assertEqual((m['inspeccion'], m['algoritmo'], m['arbol']), (self.insp.pk, 'sha256', 'RFC6962-SHA256'))
        self.assertEqual([h['tipo'] for h in m['hojas']], ['foto', 'foto', 'inspeccion'])
        for hoja, ev, sha256 in ((m['hojas'][0], e1, FOTO), (m['hojas'][1], e2, FOTO_2)):
            self.assertEqual(set(hoja), {'tipo', 'evidencia', 'sha256', 'metadatos'})
            self.assertEqual((hoja['evidencia'], hoja['sha256']), (ev.pk, sha256))
            self.assertRegex(hoja['metadatos'].pop('sal'), _SAL_HEX)
        self.assertEqual(m['hojas'][0]['metadatos'], {
            'evidencia': e1.pk, 'estancia': 'Cocina', 'descripcion': 'Horno sucio', 'punto': None,
            'capturada_en': '2026-11-27T10:00:00+00:00',
        })
        self.assertEqual(m['hojas'][1]['metadatos'], {
            'evidencia': e2.pk, 'estancia': None, 'descripcion': None, 'punto': None, 'capturada_en': None,
        })

    def test_la_raiz_es_la_de_las_hojas(self):
        self._evidencia(FOTO, estancia='Cocina')
        self._evidencia(FOTO_2)
        m = self._construir()
        self.assertEqual(m['raiz'], merkle.raiz(hojas_del_manifiesto(m)).hex())
        # Y no la de v1 (solo los hashes de las fotos)
        self.assertNotEqual(m['raiz'], merkle.raiz([bytes.fromhex(FOTO), bytes.fromhex(FOTO_2)]).hex())

    def test_cada_hoja_lleva_su_propia_sal_de_secrets(self):
        self._checklist()
        self._evidencia(FOTO)
        self._evidencia(FOTO_2)
        with patch('inspecciones.services.manifiesto.secrets.token_hex',
                   side_effect=['aa' * 16, 'bb' * 16, 'cc' * 16, 'dd' * 16]) as token_hex:
            m = self._construir()
        self.assertEqual(
            [*(h['metadatos']['sal'] for h in m['hojas'][:3]), m['hojas'][3]['sal']],
            ['aa' * 16, 'bb' * 16, 'cc' * 16, 'dd' * 16],
        )
        token_hex.assert_called_with(16)
        self.assertEqual(token_hex.call_count, 4)

    def test_sales_reales_distintas(self):
        self._checklist()
        self._evidencia(FOTO)
        self._evidencia(FOTO_2)
        m = self._construir()
        sales = [*(h['metadatos']['sal'] for h in m['hojas'][:3]), m['hojas'][3]['sal']]
        for sal in sales:
            self.assertRegex(sal, _SAL_HEX)
        self.assertEqual(len(set(sales)), 4)

    def test_el_checklist_va_sellado_en_la_ultima_hoja(self):
        from .services.checklist import checklist_canonico
        horno = self._checklist()
        PuntoInspeccion.objects.filter(pk=horno.pk).update(resultado='DANO', nota='Quemado')
        ev = self._evidencia(FOTO, punto=horno)
        m = self._construir()
        self.assertEqual([h['tipo'] for h in m['hojas']], ['foto', 'inspeccion', 'checklist'])
        self.assertEqual(m['hojas'][0]['metadatos']['punto'], horno.pk)
        ultima = m['hojas'][-1]
        self.assertEqual(set(ultima), {'tipo', 'checklist', 'sal'})
        self.assertRegex(ultima['sal'], _SAL_HEX)
        self.assertEqual(ultima['checklist'], checklist_canonico(self.insp))
        self.assertEqual(ultima['checklist']['estancias'][0]['puntos'][1]['evidencias'], [ev.pk])
        self.assertEqual(m['raiz'], merkle.raiz(hojas_del_manifiesto(m)).hex())

    def test_sin_checklist_no_hay_hoja_de_checklist(self):
        self._evidencia(FOTO)
        self.assertEqual([h['tipo'] for h in self._construir()['hojas']], ['foto', 'inspeccion'])

    def test_checklist_sin_fotos_tambien_se_sella(self):
        self._checklist()
        m = self._construir()
        self.assertEqual([h['tipo'] for h in m['hojas']], ['inspeccion', 'checklist'])
        self.assertEqual(m['raiz'], merkle.raiz(hojas_del_manifiesto(m)).hex())

    def test_cada_dato_declarado_cambia_la_raiz(self):
        # Con la sal fija, solo puede cambiar la raíz el dato que cambia
        horno = self._checklist()
        encimera = PuntoInspeccion.objects.get(inspeccion=self.insp, texto='Encimera')
        ev = self._evidencia(FOTO, estancia='Cocina', descripcion='Bien', punto=horno,
                             capturada_en=datetime(2026, 11, 27, 10, 0, tzinfo=timezone.utc))
        cambios = (
            (Evidencia, ev.pk, {'estancia': 'Baño'}),
            (Evidencia, ev.pk, {'descripcion': 'Mal'}),
            (Evidencia, ev.pk, {'punto': encimera}),
            (Evidencia, ev.pk, {'capturada_en': datetime(2026, 11, 27, 11, 0, tzinfo=timezone.utc)}),
            (PuntoInspeccion, horno.pk, {'resultado': 'DANO'}),
            (PuntoInspeccion, horno.pk, {'nota': 'Quemado'}),
        )
        with patch('inspecciones.services.manifiesto.secrets.token_hex', return_value='ab' * 16):
            base = self._construir()['raiz']
            for modelo, pk, cambio in cambios:
                with self.subTest(cambio=cambio):
                    antes = modelo.objects.filter(pk=pk).values(*cambio).get()
                    modelo.objects.filter(pk=pk).update(**cambio)
                    try:
                        self.assertNotEqual(self._construir()['raiz'], base)
                    finally:
                        # Aunque falle, el siguiente subtest parte del estado inicial
                        modelo.objects.filter(pk=pk).update(**antes)
                    self.assertEqual(self._construir()['raiz'], base)

    def test_congelar_guarda_lo_construido(self):
        from .services.manifiesto import congelar_manifiesto
        self._checklist()
        self._evidencia(FOTO, estancia='Cocina')
        Inspeccion.objects.filter(pk=self.insp.pk).update(estado=Inspeccion.Estado.COMPLETADA)
        congelar_manifiesto(self.insp.pk)
        self.insp.refresh_from_db()
        m = self.insp.manifiesto
        self.assertEqual(m['version'], 3)
        self.assertEqual(self.insp.manifiesto_raiz, m['raiz'])
        self.assertEqual(m['raiz'], merkle.raiz(hojas_del_manifiesto(m)).hex())
        # Congelado: un cambio posterior no lo recalcula
        Evidencia.objects.filter(inspeccion=self.insp).update(estancia='Baño')
        congelar_manifiesto(self.insp.pk)
        self.insp.refresh_from_db()
        self.assertEqual(self.insp.manifiesto, m)

    def _completar_y_congelar(self):
        from .services.manifiesto import congelar_manifiesto
        Inspeccion.objects.filter(pk=self.insp.pk).update(estado=Inspeccion.Estado.COMPLETADA)
        congelar_manifiesto(self.insp.pk)
        self.insp.refresh_from_db()

    def test_leer_manifiesto_valida_con_la_referencia(self):
        from .services.manifiesto import leer_manifiesto
        self._checklist()
        self._evidencia(FOTO)
        self._evidencia(FOTO_2)
        self.assertEqual(leer_manifiesto(self._construir()), (3, 2))
        v1 = {'hojas': [{'evidencia': 1, 'sha256': FOTO}, {'evidencia': 2, 'sha256': FOTO_2}]}
        self.assertEqual(leer_manifiesto(v1), (1, 2))
        for ilegible in (None, ['no', 'dict'], {'version': 4, 'hojas': []}, {'hojas': 'x'},
                         manifiesto_v2([{'tipo': 'foto', 'evidencia': 1, 'sha256': FOTO}])):
            with self.subTest(ilegible=ilegible):
                self.assertEqual(leer_manifiesto(ilegible), (None, None))

    def test_diferencias_con_lo_sellado(self):
        from .services.manifiesto import diferencias_con_lo_sellado
        horno = self._checklist()
        ev = self._evidencia(FOTO, estancia='Cocina')
        self._completar_y_congelar()
        self.assertEqual(diferencias_con_lo_sellado(self.insp), [])
        Evidencia.objects.filter(pk=ev.pk).update(estancia='Baño', descripcion='Otra')
        PuntoInspeccion.objects.filter(pk=horno.pk).update(nota='Retocada')
        self.assertEqual(diferencias_con_lo_sellado(self.insp), [
            f'estancia, descripcion de la evidencia {ev.pk}', 'el checklist',
        ])

    def test_reabrir_archiva_lo_sellado_sin_copia_de_la_bd(self):
        from .services.manifiesto import reabrir_manifiesto
        self._checklist()
        self._evidencia(FOTO, estancia='Cocina')
        self._completar_y_congelar()
        sellado = self.insp.manifiesto
        Inspeccion.objects.filter(pk=self.insp.pk).update(manifiesto_tsa_token=b'tok')
        reabrir_manifiesto(self.insp.pk)
        self.insp.refresh_from_db()
        archivado = self.insp.manifiestos_anteriores[-1]
        self.assertEqual(archivado['manifiesto'], sellado)
        self.assertEqual([h['tipo'] for h in archivado['manifiesto']['hojas']], ['foto', 'inspeccion', 'checklist'])
        self.assertEqual(archivado['raiz'], merkle.raiz(hojas_del_manifiesto(archivado['manifiesto'])).hex())
        # El checklist sellado ya va dentro: una copia de la BD podría contradecirlo
        self.assertNotIn('checklist', archivado)

    def test_sellar_sin_manifiesto_que_no_cabe_no_bloquea_la_cola(self):
        from .services.manifiesto import sellar_manifiesto
        self._evidencia(FOTO, descripcion='x' * 200)
        Inspeccion.objects.filter(pk=self.insp.pk).update(estado=Inspeccion.Estado.COMPLETADA)
        with patch('inspecciones.services.verificador_paquete.MAX_BYTES_HOJA', 100), \
                patch('inspecciones.services.manifiesto.solicitar_sello_tiempo') as tsa, \
                self.assertLogs('inspecciones.services.manifiesto', level='ERROR'):
            self.assertFalse(sellar_manifiesto(self.insp.pk))
        tsa.assert_not_called()
        self.insp.refresh_from_db()
        self.assertIsNone(self.insp.manifiesto_raiz)
        # Anotado: rota en la cola del re-sellado en vez de encabezarla siempre
        self.assertIsNotNone(self.insp.manifiesto_tsa_ultimo_intento)
