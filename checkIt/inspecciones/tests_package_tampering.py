"""
Paquetes retocados con SHA256SUMS rehecho: lo que enseña expediente.json, las pruebas y los
manifiestos archivados tiene que salir de lo sellado, o verificar.py no puede decir OK.
"""
import datetime
import json
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from . import tests_paquete
from .models import Evidencia, Inspeccion
from .services.verificacion import buscar
from .services.verificador_paquete import hojas_del_manifiesto, raiz, sealed_time

ARCHIVED = 'manifiestos_anteriores/01_manifiesto.json'


class _Tampering(tests_paquete._ConPaqueteExtraido):
    _rehacer_sumas = tests_paquete.PaqueteVerificadorTest._rehacer_sumas

    def _edit(self, name, change):
        with open(self._ruta(name)) as f:
            data = json.load(f)
        change(data)
        with open(self._ruta(name), 'w') as f:
            json.dump(data, f)
        self._rehacer_sumas()

    def _assert_ok(self):
        result = self._verificar()
        self.assertEqual((result.returncode, result.stderr), (0, ''), result.stdout)
        return result.stdout

    def _assert_fails(self, text):
        result = self._verificar()
        self.assertEqual((result.returncode, result.stderr), (1, ''), result.stdout)
        self.assertIn(text, result.stdout)

    def _each_fails(self, name, cases):
        """Cada cambio por separado, partiendo siempre del archivo original."""
        with open(self._ruta(name)) as f:
            original = f.read()
        for label, change, text in cases:
            with self.subTest(label):
                self._edit(name, change)
                self._assert_fails(text)
            with open(self._ruta(name), 'w') as f:
                f.write(original)
        self._rehacer_sumas()
        self._assert_ok()


class ShownDataV1Test(_Tampering, TestCase):
    version_manifiesto = 1

    def test_photo_card_must_match_the_seal(self):
        def card(**values):
            return lambda e: e['evidencias'][0].update(values)
        self._each_fails('expediente.json', [
            ('sha256', card(sha256='0' * 64), 'sha256 de expediente.json'),
            ('index', card(indice=1), 'indice de expediente.json'),
            ('index as boolean', card(indice=False), 'indice de expediente.json'),
            ('sealed flag', card(metadatos_sellados=self.version_manifiesto == 1), 'metadatos_sellados de expediente.json'),
            ('seal time', card(tsa_timestamp='1999-01-01T00:00:00+00:00'), 'tsa_timestamp de expediente.json'),
            ('seal time without zone', card(tsa_timestamp='1999-01-01T00:00:00'), 'tsa_timestamp de expediente.json'),
            ('seal time without seal', card(sello=None), 'tsa_timestamp de expediente.json'),
            ('repeated card', lambda e: e['evidencias'].append(e['evidencias'][0]), 'repetida'),
        ])

    def test_manifest_summary_must_match_the_seal(self):
        cases = [
            (field, lambda e, field=field, value=value: e['manifiesto'].update({field: value}), f'{field} del manifiesto')
            for field, value in (
                ('raiz', 'f' * 64), ('version', 99), ('hojas', 99), ('evidencias', 99),
                ('archivo', 'otro.json'), ('sello', 'otro.tst'), ('tsa_timestamp', '1999-01-01T00:00:00+00:00'),
            )
        ]
        cases.append(('missing', lambda e: e.pop('manifiesto'), 'no trae los datos del manifiesto'))
        self._each_fails('expediente.json', cases)

    def test_inclusion_proof_must_match_the_seal(self):
        self._each_fails(f'evidencias/000_ev{self.fotos[0].pk}.prueba.json', [
            (field, lambda p, field=field, value=value: p.update({field: value}), f'{field} de su prueba')
            for field, value in (('raiz', 'f' * 64), ('hoja', '00'), ('hoja_sha256', '0' * 64), ('total', 99))
        ])

    def test_malformed_sums_line_is_a_clear_failure(self):
        with open(self._ruta('SHA256SUMS'), 'a') as f:
            f.write('basura\n')
        self._assert_fails('SHA256SUMS: línea mal formada')


class ShownDataV2Test(ShownDataV1Test):
    version_manifiesto = 2

    def test_numbers_of_another_type_are_not_the_sealed_ones(self):
        self._each_fails('expediente.json', [
            ('evidence', lambda e: e['evidencias'][0].update(evidencia=float(e['evidencias'][0]['evidencia'])), 'FALLO'),
            ('point', lambda e: e['evidencias'][0].update(punto=1.0), 'FALLO'),
        ])


class SealTimeFromTokenTest(_Tampering, TestCase):
    """La hora que se enseña sale del sello, no de una columna que pudiera estar mal."""

    def test_package_shows_the_time_inside_the_seal(self):
        wrong = timezone.now() - datetime.timedelta(days=900)
        Evidencia.objects.filter(inspeccion=self.inspeccion).update(tsa_timestamp=wrong)
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(manifiesto_tsa_timestamp=wrong)
        self.inspeccion.refresh_from_db()
        package = tests_paquete._abrir(tests_paquete._construir(self.inspeccion))
        shown = json.loads(package.read('expediente.json'))
        self.assertEqual(shown['manifiesto']['tsa_timestamp'], sealed_time(package.read('manifiesto/raiz.tst')))
        for card in shown['evidencias']:
            self.assertEqual(card['tsa_timestamp'], sealed_time(package.read(card['sello'])))
        package.extractall(self.dir.name)
        self._assert_ok()


class ArchivedManifestTest(_Tampering, TestCase):
    version_manifiesto = tests_paquete.GENERATED_V2
    setUp = tests_paquete.PaqueteReabiertoV2Test.setUp

    def test_intact_archive_is_recalculated(self):
        self.assertIn(f'{ARCHIVED}: raíz {self.primera}', self._assert_ok())
        with open(self._ruta(ARCHIVED)) as f:
            archived = json.load(f)
        self.assertEqual(raiz(hojas_del_manifiesto(archived['manifiesto'])).hex(), self.primera)

    def test_tampered_archive_does_not_verify(self):
        def leaf(a):
            a['manifiesto']['hojas'][0]['metadatos']['descripcion'] = 'otra'
        self._each_fails(ARCHIVED, [
            ('leaf', leaf, ARCHIVED),
            ('shown root', lambda a: a.update(raiz='f' * 64), ARCHIVED),
            ('manifest root', lambda a: a['manifiesto'].update(raiz='f' * 64), ARCHIVED),
            ('leaves', lambda a: a['manifiesto'].update(hojas='falso'), ARCHIVED),
            ('no manifest', lambda a: a.pop('manifiesto'), ARCHIVED),
            ('other inspection', lambda a: a['manifiesto'].update(inspeccion=99999), 'otra inspección'),
            ('seal time', lambda a: a.update(tsa_timestamp='1999-01-01T00:00:00+00:00'), 'tsa_timestamp'),
        ])

    def test_tampered_archive_summary_does_not_verify(self):
        self._each_fails('expediente.json', [
            ('root', lambda e: e['manifiestos_anteriores'][0].update(raiz='f' * 64), ARCHIVED),
            ('seal of another root', lambda e: e['manifiestos_anteriores'][0].update(sello='manifiesto/raiz.tst'), 'no sella su raíz'),
            ('no seal', lambda e: e['manifiestos_anteriores'][0].update(sello=None), ARCHIVED),
            ('hidden', lambda e: e.update(manifiestos_anteriores=[]), 'no está en expediente.json'),
            ('repeated', lambda e: e['manifiestos_anteriores'].append(e['manifiestos_anteriores'][0]), 'repetido'),
            ('not a list', lambda e: e.update(manifiestos_anteriores=5), 'manifiestos_anteriores'),
        ])


class SealedTimeTest(SimpleTestCase):
    def test_garbage_is_an_error(self):
        with self.assertRaises(ValueError):
            sealed_time(b'token-viejo')


class CorruptManifestLogTest(tests_paquete._ConExpediente, TestCase):
    version_manifiesto = 2

    def test_log_does_not_carry_the_description(self):
        # Simulado: PostgreSQL no deja guardar en el manifiesto un texto que no se pueda codificar
        self._crear_expediente()
        error = UnicodeEncodeError('utf-8', 'Vive aquí Ana', 0, 1, 'surrogates not allowed')
        with patch('inspecciones.services.verificacion.hojas_del_manifiesto', side_effect=error), \
                self.assertLogs('inspecciones.services.verificacion', level='ERROR') as logs:
            buscar(self.inspeccion.clave_verificacion, self.fotos[0].hash_sha256)
        self.assertIn('UnicodeEncodeError', ''.join(logs.output))
        self.assertNotIn('Ana', ''.join(logs.output))
