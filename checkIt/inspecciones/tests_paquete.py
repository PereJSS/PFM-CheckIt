"""
Tests del paquete probatorio: el ZIP por inspección con fotos originales,
sellos TSA, manifiesto Merkle con la ruta de inclusión de cada foto y el PDF
firmado, verificable sin CheckIt.

Los sellos los emite la TSA de pruebas de tests_sellos (DummyTimeStamper de
pyHanko), porque verificar.py lee la huella que sella cada token.
"""
import base64
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import tracemalloc
import zipfile
from unittest import skipUnless
from unittest.mock import patch

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from core.testing import limitar
from propiedades.models import Propiedad
from users.models import User

from .models import Evidencia, Inspeccion
from .services import merkle
from .services.manifiesto import congelar_manifiesto, reabrir_manifiesto
from .tests import _make_image
from .services.verificador_paquete import datos_hoja, hojas_del_manifiesto
from .tests_manifiesto_v2 import _PLANTILLA, hoja_checklist, hoja_foto
from .tests_sellos import _crear_tsa, _guardar_pem, _post_con_tsa

PDF = b'%PDF-1.7 firmado'

_TSA = []


def _tsa():
    """TSA de pruebas compartida por todo el módulo (generar la clave RSA cuesta)."""
    if not _TSA:
        _TSA.append(_crear_tsa())
    return _TSA[0]


def _sellar(hash_hex):
    from .services.tsa import solicitar_sello_tiempo
    with override_settings(TSA_URL='https://tsa.example/tsr', TSA_CERT='', TSA_MANIFIESTO_URL=''), \
            patch('inspecciones.services.tsa.requests.post', side_effect=_post_con_tsa(_tsa()[1])):
        return solicitar_sello_tiempo(hash_hex)['token']


def _foto(n):
    # Cada foto distinta: el color depende de n
    from django.core.files.uploadedfile import SimpleUploadedFile
    from PIL import Image
    buf = io.BytesIO()
    Image.new('RGB', (40, 40), color=(n * 7 % 256, 100, 200)).save(buf, format='JPEG')
    return SimpleUploadedFile(f'foto{n}.jpg', buf.getvalue(), content_type='image/jpeg')


GENERATED_V2 = 'generated v2'


class _ConExpediente:
    """Inspección completada con `n` fotos selladas, manifiesto sellado y PDF de esa raíz."""

    # El completado genera v3 (ADR-008). Antes de sellarlo, con 1 se rehace como un v1 antiguo,
    # con 2 como un v2 con datos sintéticos y con GENERATED_V2 como el v2 que se generaba con los
    # datos reales; con None se sella tal como se generó
    version_manifiesto = 1
    # Solo en v2: si el manifiesto lleva la hoja del checklist
    con_checklist = True

    def _pasar_a_v1(self):
        # Desde la sesión 5 se genera v2: los manifiestos v1 antiguos se tienen que seguir leyendo
        manifiesto = Inspeccion.objects.values_list('manifiesto', flat=True).get(pk=self.inspeccion.pk)
        hojas = [{'evidencia': h['evidencia'], 'sha256': h['sha256']} for h in manifiesto['hojas'] if h['tipo'] == 'foto']
        manifiesto = {**manifiesto, 'version': 1, 'hojas': hojas}
        manifiesto['raiz'] = merkle.raiz([bytes.fromhex(h['sha256']) for h in hojas]).hex()
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(
            manifiesto=manifiesto, manifiesto_raiz=manifiesto['raiz'],
        )

    def _antes_de_congelar(self):
        """Gancho para preparar la inspección (checklist, metadatos) antes del completado."""

    def _pasar_a_v2(self):
        manifiesto = Inspeccion.objects.values_list('manifiesto', flat=True).get(pk=self.inspeccion.pk)
        hojas = [
            hoja_foto(h['evidencia'], h['sha256'], sal=f'{i:032x}', estancia=f'Estancia {i}')
            for i, h in enumerate(h for h in manifiesto['hojas'] if h['tipo'] == 'foto')
        ] + ([hoja_checklist()] if self.con_checklist else [])
        manifiesto = {**manifiesto, 'version': 2, 'hojas': hojas}
        manifiesto['raiz'] = merkle.raiz(hojas_del_manifiesto(manifiesto)).hex()
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(
            manifiesto=manifiesto, manifiesto_raiz=manifiesto['raiz'],
        )

    def _to_generated_v2(self):
        manifest = Inspeccion.objects.values_list('manifiesto', flat=True).get(pk=self.inspeccion.pk)
        manifest.update(version=2, hojas=[h for h in manifest['hojas'] if h['tipo'] != 'inspeccion'])
        manifest['raiz'] = merkle.raiz(hojas_del_manifiesto(manifest)).hex()
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(
            manifiesto=manifest, manifiesto_raiz=manifest['raiz'],
        )

    def _crear_expediente(self, n=2):
        self.admin = User.objects.create_user(username='admin_p', password='Pass1234!', role=User.Role.ADMIN)
        self.operario = User.objects.create_user(username='op_p', password='Pass1234!', role=User.Role.OPERARIO)
        self.prop = Propiedad.objects.create(owner=self.admin, nombre='Piso Centro', direccion='Calle 1')
        self.inspeccion = Inspeccion.objects.create(propiedad=self.prop, operario=self.operario)
        self.fotos = [self._evidencia(_foto(i)) for i in range(n)]
        self._antes_de_congelar()
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(estado=Inspeccion.Estado.COMPLETADA)
        congelar_manifiesto(self.inspeccion.pk)
        # None: el manifiesto tal como lo genera el completado, sin retocar
        if self.version_manifiesto == 1:
            self._pasar_a_v1()
        elif self.version_manifiesto == 2:
            self._pasar_a_v2()
        elif self.version_manifiesto == GENERATED_V2:
            self._to_generated_v2()
        raiz = Inspeccion.objects.values_list('manifiesto_raiz', flat=True).get(pk=self.inspeccion.pk)
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(
            manifiesto_tsa_token=_sellar(raiz), manifiesto_tsa_timestamp=timezone.now(),
            manifiesto_tsa_url='https://tsa.example/tsr', manifiesto_tsa_cualificada=False,
            manifiesto_tsa_verificado=True,
            pdf_estado=Inspeccion.PdfEstado.LISTO, pdf_manifiesto_raiz=raiz,
            pdf_ruta=default_storage.save('informes/paquete.pdf', ContentFile(PDF)),
        )
        self.inspeccion.refresh_from_db()

    def _evidencia(self, foto, hash_sha256=None, sellar=True):
        datos = foto.read()
        foto.seek(0)
        hash_real = hashlib.sha256(datos).hexdigest()
        evidencia = Evidencia.objects.create(
            inspeccion=self.inspeccion, foto=foto, descripcion=f'Foto {foto.name}',
            hash_sha256=hash_sha256 or hash_real,
            tsa_token=_sellar(hash_real) if sellar else None,
        )
        evidencia.datos = datos
        return evidencia


def _abrir(archivo):
    return zipfile.ZipFile(io.BytesIO(archivo.read()))


def _construir(inspeccion):
    from .services.paquete import construir_paquete
    return construir_paquete(inspeccion)


class PaqueteContenidoTest(_ConExpediente, TestCase):
    def setUp(self):
        self._crear_expediente()

    def _zip(self):
        return _abrir(_construir(self.inspeccion))

    def test_el_pdf_no_se_carga_entero_en_memoria(self):
        pdf = os.urandom(1024) * 1024 * 12  # 12 MB
        ruta = default_storage.save('informes/grande.pdf', ContentFile(pdf))
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(pdf_ruta=ruta)
        self.inspeccion.refresh_from_db()
        with tempfile.TemporaryDirectory() as carpeta:
            # El almacén de los tests vive en memoria: aquí hace falta uno que lea de disco
            copia = os.path.join(carpeta, 'a.pdf')
            with open(copia, 'wb') as f:
                f.write(pdf)
            with patch('inspecciones.services.paquete.abrir_pdf', side_effect=lambda _: open(copia, 'rb')), \
                    patch('inspecciones.services.paquete._MAX_EN_MEMORIA', 1024 * 1024):
                tracemalloc.start()
                try:
                    archivo = _construir(self.inspeccion)
                    pico = tracemalloc.get_traced_memory()[1]
                finally:
                    tracemalloc.stop()
        self.assertLess(pico, len(pdf) / 2)
        paquete = _abrir(archivo)
        self.assertEqual(paquete.read('informe_firmado.pdf'), pdf)
        self.assertIn(f'{hashlib.sha256(pdf).hexdigest()}  informe_firmado.pdf', paquete.read('SHA256SUMS').decode())
        ficha, otra = paquete.getinfo('informe_firmado.pdf'), paquete.getinfo('LEEME.txt')
        self.assertEqual((ficha.compress_type, ficha.external_attr), (zipfile.ZIP_STORED, otra.external_attr))
        self.assertGreater(ficha.date_time[0], 1980)

    def test_contiene_las_piezas_del_expediente(self):
        nombres = set(self._zip().namelist())
        for nombre in ('LEEME.txt', 'expediente.json', 'informe_firmado.pdf', 'manifiesto/manifiesto.json',
                       'manifiesto/raiz.tst', 'verificar.py', 'verificar_sellos.sh', 'SHA256SUMS'):
            self.assertIn(nombre, nombres)
        for i, ev in enumerate(self.fotos):
            base = f'evidencias/{i:03d}_ev{ev.pk}'
            for sufijo in ('.jpg', '.tst', '.prueba.json'):
                self.assertIn(base + sufijo, nombres)

    def test_fotos_pdf_y_sellos_son_los_originales(self):
        z = self._zip()
        self.assertEqual(z.read('informe_firmado.pdf'), PDF)
        self.assertEqual(z.read('manifiesto/raiz.tst'), bytes(self.inspeccion.manifiesto_tsa_token))
        for i, ev in enumerate(self.fotos):
            self.assertEqual(z.read(f'evidencias/{i:03d}_ev{ev.pk}.jpg'), ev.datos)
            self.assertEqual(z.read(f'evidencias/{i:03d}_ev{ev.pk}.tst'), bytes(ev.tsa_token))

    def test_manifiesto_es_el_congelado(self):
        self.assertEqual(json.loads(self._zip().read('manifiesto/manifiesto.json')), self.inspeccion.manifiesto)

    def test_cada_prueba_de_inclusion_verifica_contra_la_raiz(self):
        z = self._zip()
        raiz = bytes.fromhex(self.inspeccion.manifiesto_raiz)
        for i, ev in enumerate(self.fotos):
            prueba = json.loads(z.read(f'evidencias/{i:03d}_ev{ev.pk}.prueba.json'))
            self.assertEqual((prueba['indice'], prueba['total']), (i, 2))
            self.assertEqual(prueba['raiz'], self.inspeccion.manifiesto_raiz)
            # En v1 la hoja es el hash de la foto
            self.assertEqual((prueba['version'], prueba['hoja']), (1, hashlib.sha256(ev.datos).hexdigest()))
            self.assertTrue(merkle.verificar_inclusion(
                hashlib.sha256(ev.datos).digest(), i, 2, [bytes.fromhex(h) for h in prueba['ruta']], raiz,
            ))

    def test_sha256sums_cubre_todos_los_archivos(self):
        z = self._zip()
        lineas = z.read('SHA256SUMS').decode().splitlines()
        sumas = dict(reversed(linea.split('  ', 1)) for linea in lineas)
        self.assertEqual(set(sumas), set(z.namelist()) - {'SHA256SUMS'})
        for nombre, suma in sumas.items():
            self.assertEqual(hashlib.sha256(z.read(nombre)).hexdigest(), suma)

    def test_expediente_lleva_la_estancia_como_dato_declarado(self):
        Evidencia.objects.filter(pk=self.fotos[0].pk).update(estancia='Cocina')
        fichas = json.loads(self._zip().read('expediente.json'))['evidencias']
        self.assertEqual([f['estancia'] for f in fichas], ['Cocina', None])

    def test_expediente_resume_inspeccion_y_sello(self):
        datos = json.loads(self._zip().read('expediente.json'))
        self.assertEqual(datos['inspeccion']['id'], self.inspeccion.pk)
        self.assertEqual(datos['inspeccion']['propiedad'], 'Piso Centro')
        self.assertEqual(datos['manifiesto']['raiz'], self.inspeccion.manifiesto_raiz)
        self.assertFalse(datos['manifiesto']['tsa_cualificada'])
        self.assertEqual(len(datos['evidencias']), 2)
        self.assertEqual(datos['evidencias'][0]['sha256'], hashlib.sha256(self.fotos[0].datos).hexdigest())
        self.assertEqual(datos['avisos'], [])
        # #29: la hora del dispositivo va aparte de la de recepción y la del sello
        self.assertIn('capturada_en', datos['evidencias'][0])
        self.assertIn('fecha_captura', datos['evidencias'][0])
        self.assertIs(datos['evidencias'][0]['capturada_en_certificada'], False)
        self.assertEqual(datos['evidencias'][0]['avisos_hora'], [])

    def test_leeme_no_presenta_como_cualificado_un_sello_que_no_lo_es(self):
        leeme = self._zip().read('LEEME.txt').decode()
        self.assertIn('NO cualificado', leeme)
        self.assertIn('openssl ts -verify', leeme)
        self.assertIn(self.inspeccion.manifiesto_raiz, leeme)
        self.assertIn('DATOS PERSONALES', leeme)
        self.assertIn('Nadie la\n  certifica', leeme)

    def test_v1_leeme_y_expediente_dicen_que_solo_se_sellan_las_fotos(self):
        z = self._zip()
        leeme = z.read('LEEME.txt').decode()
        self.assertIn('solo se sellan las fotos', leeme)
        self.assertNotIn('versión 2', leeme)
        manifiesto = json.loads(z.read('expediente.json'))['manifiesto']
        self.assertEqual((manifiesto['version'], manifiesto['evidencias'], manifiesto['hojas']), (1, 2, 2))

    def test_leeme_dice_cualificado_solo_si_lo_es(self):
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(manifiesto_tsa_cualificada=True)
        self.inspeccion.refresh_from_db()
        leeme = self._zip().read('LEEME.txt').decode()
        self.assertIn('cualificado (eIDAS)', leeme)
        self.assertNotIn('NO cualificado', leeme)

    def test_evidencia_sin_sello_individual_no_lleva_tst(self):
        Evidencia.objects.filter(pk=self.fotos[1].pk).update(tsa_token=None)
        nombres = self._zip().namelist()
        self.assertNotIn(f'evidencias/001_ev{self.fotos[1].pk}.tst', nombres)

    def test_evidencia_fuera_del_manifiesto_va_aparte_con_aviso(self):
        # Datos antiguos: una evidencia sin hash válido no entró en el manifiesto
        vieja = self._evidencia(_foto(9), hash_sha256='no-es-un-hash', sellar=False)
        z = self._zip()
        self.assertIn(f'evidencias_sin_manifiesto/ev{vieja.pk}.jpg', z.namelist())
        avisos = json.loads(z.read('expediente.json'))['avisos']
        self.assertEqual(len(avisos), 1)
        self.assertIn('no está en el manifiesto', avisos[0])

    def test_incluye_manifiestos_anteriores_de_reaperturas(self):
        anterior = {'manifiesto': {'raiz': 'cd' * 32}, 'raiz': 'cd' * 32,
                    'tsa_token': base64.b64encode(b'token-viejo').decode(), 'archivado': timezone.now().isoformat()}
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(manifiestos_anteriores=[anterior])
        self.inspeccion.refresh_from_db()
        z = self._zip()
        self.assertEqual(z.read('manifiestos_anteriores/01_raiz.tst'), b'token-viejo')
        datos = json.loads(z.read('manifiestos_anteriores/01_manifiesto.json'))
        self.assertEqual(datos['raiz'], 'cd' * 32)
        self.assertNotIn('tsa_token', datos)

    def test_del_certificado_de_la_tsa_solo_se_copian_los_certificados(self):
        pem = _tsa()[0]
        ruta = _guardar_pem(self, b'-----BEGIN PRIVATE KEY-----\nsecreto\n-----END PRIVATE KEY-----\n' + pem)
        with override_settings(TSA_CERT=ruta, TSA_MANIFIESTO_URL=''):
            z = self._zip()
        copiado = z.read('certificados_tsa/manifiesto.pem')
        self.assertIn(b'BEGIN CERTIFICATE', copiado)
        self.assertNotIn(b'PRIVATE KEY', copiado)
        self.assertNotIn(b'secreto', copiado)


class _ConPaqueteExtraido(_ConExpediente):
    fotos_por_crear = 2

    def setUp(self):
        self._crear_expediente(self.fotos_por_crear)
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        _abrir(_construir(self.inspeccion)).extractall(self.dir.name)

    def _ruta(self, nombre):
        return os.path.join(self.dir.name, *nombre.split('/'))

    def _verificar(self):
        # Como un perito: desde otra carpeta, en modo aislado y con la carpeta como argumento
        return subprocess.run(
            [sys.executable, '-I', self._ruta('verificar.py'), self.dir.name],
            capture_output=True, text=True, timeout=30,
        )


class PaqueteVerificadorTest(_ConPaqueteExtraido, TestCase):
    """verificar.py se ejecuta como lo haría un perito: fuera de CheckIt, solo con Python."""

    def _falla(self, texto=None):
        resultado = self._verificar()
        self.assertNotEqual(resultado.returncode, 0, resultado.stdout)
        if texto:
            self.assertIn(texto, resultado.stdout)
        return resultado

    def test_paquete_intacto_verifica(self):
        resultado = self._verificar()
        self.assertEqual(resultado.returncode, 0, resultado.stdout + resultado.stderr)
        self.assertIn('RESULTADO: OK', resultado.stdout)
        self.assertIn('manifiesto/raiz.tst sella esa raíz', resultado.stdout)

    def test_foto_alterada_no_verifica(self):
        with open(self._ruta(f'evidencias/000_ev{self.fotos[0].pk}.jpg'), 'ab') as f:
            f.write(b'retoque')
        self._falla(f'000_ev{self.fotos[0].pk}.jpg')

    def test_manifiesto_alterado_no_verifica(self):
        with open(self._ruta('manifiesto/manifiesto.json')) as f:
            manifiesto = json.load(f)
        manifiesto['hojas'].reverse()
        with open(self._ruta('manifiesto/manifiesto.json'), 'w') as f:
            json.dump(manifiesto, f)
        self._falla()

    def _rehacer_sumas(self):
        nombres = []
        for carpeta, _, archivos in os.walk(self.dir.name):
            for archivo in archivos:
                nombre = os.path.relpath(os.path.join(carpeta, archivo), self.dir.name).replace(os.sep, '/')
                if nombre != 'SHA256SUMS':
                    nombres.append(nombre)
        with open(self._ruta('SHA256SUMS'), 'w') as f:
            for nombre in sorted(nombres):
                with open(self._ruta(nombre), 'rb') as g:
                    f.write(f'{hashlib.sha256(g.read()).hexdigest()}  {nombre}\n')

    def test_paquete_rehecho_con_otras_fotos_no_verifica_contra_el_sello(self):
        # El atacante cambia una foto y rehace hojas, raíz, pruebas y SHA256SUMS, pero no puede resellar
        nueva = _foto(50).read()
        with open(self._ruta(f'evidencias/000_ev{self.fotos[0].pk}.jpg'), 'wb') as f:
            f.write(nueva)
        hojas = [hashlib.sha256(nueva).digest(), hashlib.sha256(self.fotos[1].datos).digest()]
        with open(self._ruta('manifiesto/manifiesto.json')) as f:
            manifiesto = json.load(f)
        manifiesto['hojas'][0]['sha256'] = hojas[0].hex()
        manifiesto['raiz'] = merkle.raiz(hojas).hex()
        with open(self._ruta('manifiesto/manifiesto.json'), 'w') as f:
            json.dump(manifiesto, f)
        for i, ev in enumerate(self.fotos):
            nombre = f'evidencias/{i:03d}_ev{ev.pk}.prueba.json'
            with open(self._ruta(nombre)) as f:
                prueba = json.load(f)
            prueba['raiz'] = manifiesto['raiz']
            prueba['ruta'] = [h.hex() for h in merkle.prueba_inclusion(hojas, i)]
            with open(self._ruta(nombre), 'w') as f:
                json.dump(prueba, f)
        # Sin el sello de la foto cambiada, para que solo falle el de la raíz
        os.remove(self._ruta(f'evidencias/000_ev{self.fotos[0].pk}.tst'))
        with open(self._ruta('expediente.json')) as f:
            expediente = json.load(f)
        expediente['evidencias'][0]['sello'] = None
        with open(self._ruta('expediente.json'), 'w') as f:
            json.dump(expediente, f)
        self._rehacer_sumas()
        self._falla('raiz.tst sella')

    def test_sello_de_foto_de_otro_hash_no_verifica(self):
        otro = self._ruta(f'evidencias/001_ev{self.fotos[1].pk}.tst')
        shutil.copy(otro, self._ruta(f'evidencias/000_ev{self.fotos[0].pk}.tst'))
        self._rehacer_sumas()
        self._falla('no sella el hash')

    def test_sha256sums_sin_un_esencial_no_verifica(self):
        with open(self._ruta('SHA256SUMS')) as f:
            lineas = [linea for linea in f if not linea.rstrip().endswith('informe_firmado.pdf')]
        with open(self._ruta('SHA256SUMS'), 'w') as f:
            f.writelines(lineas)
        self._falla('informe_firmado.pdf: falta en SHA256SUMS')

    def test_archivo_no_listado_no_verifica(self):
        with open(self._ruta('evidencias/extra.jpg'), 'wb') as f:
            f.write(b'colado')
        self._falla('no en SHA256SUMS')

    def test_un_hashlib_falso_junto_al_script_no_se_importa(self):
        with open(self._ruta('hashlib.py'), 'w') as f:
            f.write('raise SystemExit("importado hashlib.py del paquete")\n')
        resultado = self._verificar()
        self.assertNotIn('importado hashlib.py del paquete', resultado.stdout + resultado.stderr)
        # Y el archivo colado se detecta
        self.assertIn('hashlib.py', resultado.stdout)

    def test_enlace_simbolico_no_se_sigue(self):
        nombre = f'evidencias/000_ev{self.fotos[0].pk}.jpg'
        os.remove(self._ruta(nombre))
        os.symlink('/dev/zero', self._ruta(nombre))
        self._falla('no es un archivo normal')


class PaqueteVerificadorV2Test(PaqueteVerificadorTest):
    """Los mismos ataques contra un paquete v2, más los de los metadatos y el checklist sellados."""

    version_manifiesto = 2

    def _editar_manifiesto(self, cambio, rehacer_raiz=False):
        with open(self._ruta('manifiesto/manifiesto.json')) as f:
            manifiesto = json.load(f)
        cambio(manifiesto)
        if rehacer_raiz:
            manifiesto['raiz'] = merkle.raiz(hojas_del_manifiesto(manifiesto)).hex()
        with open(self._ruta('manifiesto/manifiesto.json'), 'w') as f:
            json.dump(manifiesto, f)
        self._rehacer_sumas()

    def test_paquete_v2_intacto_verifica_tambien_el_checklist(self):
        resultado = self._verificar()
        self.assertEqual(resultado.returncode, 0, resultado.stdout + resultado.stderr)
        self.assertIn('versión 2', resultado.stdout)
        self.assertIn('checklist sellado (hoja 2)', resultado.stdout)

    def test_estancia_cambiada_no_verifica(self):
        def cambio(m):
            m['hojas'][0]['metadatos']['estancia'] = 'Otra'
        self._editar_manifiesto(cambio)
        self._falla('raíz recalculada')

    def test_estancia_cambiada_con_la_raiz_rehecha_no_verifica_contra_el_sello(self):
        def cambio(m):
            m['hojas'][0]['metadatos']['estancia'] = 'Otra'
        self._editar_manifiesto(cambio, rehacer_raiz=True)
        self._falla('raiz.tst sella')

    def test_checklist_cambiado_no_verifica(self):
        def cambio(m):
            m['hojas'][-1]['checklist']['estancias'][0]['puntos'][0]['resultado'] = 'DANO'
        self._editar_manifiesto(cambio)
        self._falla('raíz recalculada')

    def test_foto_atribuida_a_otra_evidencia_en_el_manifiesto_no_verifica(self):
        def cambio(m):
            m['hojas'][0]['evidencia'] = m['hojas'][1]['evidencia']
        self._editar_manifiesto(cambio)
        self._falla('la evidencia de la hoja no es la de sus metadatos')

    def test_fichas_con_las_evidencias_intercambiadas_no_verifican(self):
        # El manifiesto intacto: el expediente atribuye cada foto a la evidencia de la otra
        def cambio(e):
            a, b = e['evidencias']
            a['evidencia'], b['evidencia'] = b['evidencia'], a['evidencia']
        self._editar_expediente(cambio)
        self._falla('no es la de esta foto')

    def _editar_expediente(self, cambio):
        with open(self._ruta('expediente.json')) as f:
            expediente = json.load(f)
        cambio(expediente)
        with open(self._ruta('expediente.json'), 'w') as f:
            json.dump(expediente, f)
        self._rehacer_sumas()

    def test_estancia_cambiada_en_el_expediente_no_verifica(self):
        # El manifiesto y el sello intactos: lo que se enseña tiene que ser lo sellado
        def cambio(e):
            e['evidencias'][0]['estancia'] = 'Otra'
        self._editar_expediente(cambio)
        self._falla('estancia de expediente.json no es lo sellado')

    def test_descripcion_cambiada_en_el_expediente_no_verifica(self):
        def cambio(e):
            e['evidencias'][1]['descripcion'] = 'Sin daños'
        self._editar_expediente(cambio)
        self._falla('descripcion de expediente.json no es lo sellado')

    def test_punto_y_hora_cambiados_en_el_expediente_no_verifican(self):
        for campo, valor in (('punto', 999), ('capturada_en', '2020-01-01T00:00:00+00:00')):
            with self.subTest(campo=campo):
                def cambio(e):
                    e['evidencias'][0][campo] = valor
                self._editar_expediente(cambio)
                self._falla(f'{campo} de expediente.json no es lo sellado')
                # Deshace para el siguiente caso
                _abrir(_construir(self.inspeccion)).extractall(self.dir.name)

    def test_checklist_cambiado_en_el_expediente_no_verifica(self):
        def cambio(e):
            e['checklist']['estancias'][0]['puntos'][0]['resultado'] = 'DANO'
        self._editar_expediente(cambio)
        self._falla('el checklist de expediente.json no es el sellado')

    def test_checklist_quitado_del_expediente_no_verifica(self):
        def cambio(e):
            e['checklist'] = None
        self._editar_expediente(cambio)
        self._falla('expediente.json no enseña')

    def test_clave_duplicada_en_el_manifiesto_no_verifica(self):
        # Otro lector JSON podría quedarse con la primera: el texto tiene que ser inequívoco
        with open(self._ruta('manifiesto/manifiesto.json')) as f:
            texto = f.read()
        with open(self._ruta('manifiesto/manifiesto.json'), 'w') as f:
            f.write(re.sub(r'("version": \d)', r'\1, \1', texto, count=1))
        self._rehacer_sumas()
        self._falla('clave duplicada')

    def test_version_desconocida_no_verifica(self):
        def cambio(m):
            m['version'] = 4
        self._editar_manifiesto(cambio)
        self._falla('versión de manifiesto no admitida')


class PaqueteVerificadorV2SinChecklistTest(_ConPaqueteExtraido, TestCase):
    version_manifiesto = 2
    con_checklist = False

    def test_sin_checklist_verifica(self):
        resultado = self._verificar()
        self.assertEqual(resultado.returncode, 0, resultado.stdout + resultado.stderr)
        self.assertNotIn('checklist', resultado.stdout)

    def test_checklist_inventado_en_el_expediente_no_verifica(self):
        with open(self._ruta('expediente.json')) as f:
            expediente = json.load(f)
        expediente['checklist'] = {'sellado': True, **hoja_checklist()['checklist']}
        with open(self._ruta('expediente.json'), 'w') as f:
            json.dump(expediente, f)
        PaqueteVerificadorTest._rehacer_sumas(self)
        resultado = self._verificar()
        self.assertNotEqual(resultado.returncode, 0, resultado.stdout)
        self.assertIn('enseña un checklist que no está en el manifiesto sellado', resultado.stdout)


class PaqueteV2ContenidoTest(_ConExpediente, TestCase):
    version_manifiesto = 2

    def setUp(self):
        self._crear_expediente()

    def test_cada_prueba_lleva_la_hoja_v2_y_verifica(self):
        z = _abrir(_construir(self.inspeccion))
        manifiesto = self.inspeccion.manifiesto
        raiz = bytes.fromhex(self.inspeccion.manifiesto_raiz)
        for i, ev in enumerate(self.fotos):
            prueba = json.loads(z.read(f'evidencias/{i:03d}_ev{ev.pk}.prueba.json'))
            hoja = datos_hoja(manifiesto['hojas'][i], 2)
            self.assertEqual((prueba['version'], prueba['hoja']), (2, hoja.hex()))
            self.assertEqual(prueba['hoja_sha256'], hashlib.sha256(ev.datos).hexdigest())
            # Dos fotos y el checklist
            self.assertEqual((prueba['indice'], prueba['total']), (i, 3))
            self.assertTrue(merkle.verificar_inclusion(
                hoja, i, 3, [bytes.fromhex(h) for h in prueba['ruta']], raiz,
            ))

    def test_la_hoja_del_checklist_no_se_trata_como_una_foto(self):
        z = _abrir(_construir(self.inspeccion))
        expediente = json.loads(z.read('expediente.json'))
        self.assertEqual([f['evidencia'] for f in expediente['evidencias']], [ev.pk for ev in self.fotos])
        self.assertFalse([n for n in z.namelist() if n.startswith('evidencias/002_')])

    def test_el_expediente_enseña_los_metadatos_y_el_checklist_sellados(self):
        expediente = json.loads(_abrir(_construir(self.inspeccion)).read('expediente.json'))
        for i, ficha in enumerate(expediente['evidencias']):
            self.assertTrue(ficha['metadatos_sellados'])
            self.assertEqual(ficha['estancia'], f'Estancia {i}')
        checklist = expediente['checklist']
        self.assertTrue(checklist['sellado'])
        self.assertEqual({k: v for k, v in checklist.items() if k not in ('sellado', 'nota')},
                         hoja_checklist()['checklist'])

    def test_manifiesto_sin_arbol_rompe_la_integridad_y_no_da_500(self):
        from .services.paquete import IntegridadRota
        manifiesto = {k: v for k, v in self.inspeccion.manifiesto.items() if k != 'arbol'}
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(manifiesto=manifiesto)
        self.inspeccion.refresh_from_db()
        with self.assertLogs('inspecciones.services.paquete', level='ERROR'), self.assertRaises(IntegridadRota):
            _construir(self.inspeccion)

    def test_foto_cambiada_en_el_storage_rompe_la_integridad(self):
        from .services.paquete import IntegridadRota
        nombre = self.fotos[0].foto.name
        default_storage.delete(nombre)
        default_storage.save(nombre, ContentFile(b'otra foto'))
        with self.assertLogs('inspecciones.services.paquete', level='ERROR'), self.assertRaises(IntegridadRota):
            _construir(self.inspeccion)

    def test_manifiesto_guardado_ilegible_rompe_la_integridad(self):
        from .services.paquete import IntegridadRota
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(manifiesto={**self.inspeccion.manifiesto, 'version': 4})
        self.inspeccion.refresh_from_db()
        with self.assertLogs('inspecciones.services.paquete', level='ERROR'), self.assertRaises(IntegridadRota):
            _construir(self.inspeccion)


class PaqueteGeneradoV2Test(_ConPaqueteExtraido, TestCase):
    """De punta a punta: un manifiesto como los que se generaban en v2, con un checklist real,
    viaja en el paquete y verificar.py lo da por bueno. El v3 está en tests_seal_v3.py."""

    version_manifiesto = GENERATED_V2

    def _antes_de_congelar(self):
        from propiedades.models import PlantillaChecklist
        from .models import PuntoInspeccion
        from .services.checklist import instanciar_checklist
        plantilla = PlantillaChecklist.objects.create(owner=self.admin, nombre='Piso', estructura=_PLANTILLA)
        instanciar_checklist(self.inspeccion, plantilla)
        self.horno = PuntoInspeccion.objects.get(inspeccion=self.inspeccion, texto='Horno')
        PuntoInspeccion.objects.filter(pk=self.horno.pk).update(resultado='DANO', nota='Quemado')
        Evidencia.objects.filter(pk=self.fotos[0].pk).update(
            estancia='Cocina', punto=self.horno, capturada_en=timezone.now(),
        )

    def test_el_manifiesto_generado_es_v2(self):
        self.assertEqual(self.inspeccion.manifiesto['version'], 2)
        self.assertEqual([h['tipo'] for h in self.inspeccion.manifiesto['hojas']], ['foto', 'foto', 'checklist'])

    def test_verificar_py_da_ok_con_el_checklist_sellado(self):
        resultado = self._verificar()
        self.assertEqual(resultado.returncode, 0, resultado.stdout + resultado.stderr)
        self.assertIn('RESULTADO: OK', resultado.stdout)
        self.assertIn('versión 2', resultado.stdout)
        self.assertIn('checklist sellado (hoja 2)', resultado.stdout)

    def test_el_expediente_enseña_los_datos_reales_sellados(self):
        from .services.checklist import checklist_canonico
        with open(self._ruta('expediente.json')) as f:
            expediente = json.load(f)
        primera, segunda = expediente['evidencias']
        self.assertTrue(primera['metadatos_sellados'])
        self.assertEqual((primera['estancia'], primera['punto']), ('Cocina', self.horno.pk))
        self.assertEqual(primera['descripcion'], self.fotos[0].descripcion)
        self.assertIsNotNone(primera['capturada_en'])
        self.assertEqual((segunda['estancia'], segunda['punto'], segunda['capturada_en']), (None, None, None))
        checklist = {k: v for k, v in expediente['checklist'].items() if k not in ('sellado', 'nota')}
        self.assertTrue(expediente['checklist']['sellado'])
        self.assertEqual(checklist, checklist_canonico(self.inspeccion))

    def test_differences_with_a_sealed_v2(self):
        from .services.manifiesto import diferencias_con_lo_sellado
        # El tipo no va en un v2: cambiarlo no es una diferencia con lo sellado
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(kind='CHECK_IN')
        self.inspeccion.refresh_from_db()
        self.assertEqual(diferencias_con_lo_sellado(self.inspeccion), [])
        Evidencia.objects.filter(pk=self.fotos[0].pk).update(estancia='Baño')
        self.assertEqual(
            diferencias_con_lo_sellado(self.inspeccion), [f'estancia de la evidencia {self.fotos[0].pk}'],
        )

    def test_leeme_explica_lo_sellado_en_v2(self):
        with open(self._ruta('LEEME.txt'), encoding='utf-8') as f:
            leeme = f.read()
        self.assertIn('versión 2', leeme)
        self.assertIn('estancia, descripción, punto del checklist y hora del dispositivo', leeme)
        self.assertIn('última hoja', leeme)
        # Sellar prueba que no cambió, no que sea cierto
        self.assertIn('no que sea cierto', leeme)
        self.assertNotIn('solo se sellan las fotos', leeme)
        self.assertNotIn('fuera del manifiesto sellado', leeme)
        # El manifiesto también lleva datos personales
        self.assertIn('manifiesto/manifiesto.json también', leeme)

    def test_expediente_cuenta_fotos_y_hojas_por_separado(self):
        with open(self._ruta('expediente.json')) as f:
            manifiesto = json.load(f)['manifiesto']
        self.assertEqual((manifiesto['version'], manifiesto['evidencias'], manifiesto['hojas']), (2, 2, 3))

    def test_un_dato_declarado_cambiado_en_la_bd_ya_no_es_lo_sellado(self):
        # El paquete enseña lo sellado: retocar la BD después no cambia lo que se prueba
        Evidencia.objects.filter(pk=self.fotos[0].pk).update(estancia='Baño')
        with open(self._ruta('expediente.json')) as f:
            antes = json.load(f)['evidencias'][0]['estancia']
        expediente = json.loads(_abrir(_construir(self.inspeccion)).read('expediente.json'))
        self.assertEqual((antes, expediente['evidencias'][0]['estancia']), ('Cocina', 'Cocina'))


class PaqueteReabiertoV2Test(_ConPaqueteExtraido, TestCase):
    """Una inspección sellada con v2 que se reabre y se vuelve a completar, ya con v3: el
    archivado y el vigente viajan en el paquete y verificar.py da OK."""

    version_manifiesto = GENERATED_V2

    def setUp(self):
        self._crear_expediente(self.fotos_por_crear)
        self.primera = self.inspeccion.manifiesto_raiz
        reabrir_manifiesto(self.inspeccion.pk)
        congelar_manifiesto(self.inspeccion.pk)
        raiz = Inspeccion.objects.values_list('manifiesto_raiz', flat=True).get(pk=self.inspeccion.pk)
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(
            manifiesto_tsa_token=_sellar(raiz), manifiesto_tsa_timestamp=timezone.now(),
            manifiesto_tsa_url='https://tsa.example/tsr', manifiesto_tsa_verificado=True,
            pdf_estado=Inspeccion.PdfEstado.LISTO, pdf_manifiesto_raiz=raiz,
            pdf_ruta=default_storage.save('informes/paquete2.pdf', ContentFile(PDF)),
        )
        self.inspeccion.refresh_from_db()
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        _abrir(_construir(self.inspeccion)).extractall(self.dir.name)

    def test_el_archivado_es_v2_y_la_raiz_nueva_es_otra(self):
        archivado = self.inspeccion.manifiestos_anteriores[-1]
        self.assertEqual(archivado['raiz'], self.primera)
        self.assertEqual(archivado['manifiesto']['version'], 2)
        self.assertEqual(self.inspeccion.manifiesto['version'], 3)
        # Sales nuevas: mismas fotos, otra raíz
        self.assertNotEqual(self.inspeccion.manifiesto_raiz, self.primera)

    def test_verificar_py_da_ok_con_el_anterior_v2(self):
        resultado = self._verificar()
        self.assertEqual(resultado.returncode, 0, resultado.stdout + resultado.stderr)
        self.assertIn('RESULTADO: OK', resultado.stdout)
        with open(self._ruta('manifiestos_anteriores/01_manifiesto.json')) as f:
            self.assertEqual(json.load(f)['manifiesto']['version'], 2)


class PaqueteVerificadorTamañosTest(TestCase):
    """Rutas de inclusión con árboles no completos (1, 3 y 5 hojas)."""

    def test_verifica_con_distinto_numero_de_fotos(self):
        for n in (1, 3, 5):
            with self.subTest(fotos=n):
                caso = type('Caso', (_ConPaqueteExtraido,), {'fotos_por_crear': n})()
                caso.addCleanup = self.addCleanup
                User.objects.all().delete()
                caso.setUp()
                resultado = caso._verificar()
                self.assertEqual(resultado.returncode, 0, resultado.stdout + resultado.stderr)


@skipUnless(shutil.which('openssl'), 'sin openssl')
class PaqueteOpensslTest(_ConPaqueteExtraido, TestCase):
    """Los comandos de openssl del paquete, tal cual, contra los sellos de la TSA de pruebas."""

    def setUp(self):
        ruta = _guardar_pem(self, _tsa()[0])
        with override_settings(TSA_CERT=ruta, TSA_MANIFIESTO_URL=''):
            super().setUp()

    def _comandos(self, nombre):
        with open(self._ruta(nombre)) as f:
            return [linea.strip() for linea in f if linea.strip().startswith('openssl ts -verify')]

    def test_los_sellos_verifican_con_los_comandos_del_paquete(self):
        leeme = self._comandos('LEEME.txt')
        script = self._comandos('verificar_sellos.sh')
        self.assertEqual(len(leeme), 1)
        self.assertEqual(len(script), 3)  # la raíz y las dos fotos
        for comando in leeme + script:
            resultado = subprocess.run(shlex.split(comando), cwd=self.dir.name, capture_output=True, text=True,
                                       timeout=30)
            self.assertIn('Verification: OK', resultado.stdout, comando + resultado.stderr)

    def test_no_verifica_contra_una_raiz_distinta(self):
        otro = shlex.split(self._comandos('LEEME.txt')[0].replace(self.inspeccion.manifiesto_raiz, 'ab' * 32))
        resultado = subprocess.run(otro, cwd=self.dir.name, capture_output=True, text=True, timeout=30)
        self.assertNotIn('Verification: OK', resultado.stdout)


def _crear_tsa_con_raiz():
    """TSA cuyo certificado firma una CA raíz aparte, como FreeTSA. Devuelve (PEM de la TSA, dummy)."""
    import datetime
    from asn1crypto import keys as asn1_keys, x509 as asn1_x509
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    from pyhanko.sign.timestamps.dummy_client import DummyTimeStamper as Dummy

    ahora = datetime.datetime.now(datetime.timezone.utc)
    clave_raiz = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    nombre_raiz = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Raíz de pruebas')])
    raiz = (
        x509.CertificateBuilder().subject_name(nombre_raiz).issuer_name(nombre_raiz)
        .public_key(clave_raiz.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(ahora - datetime.timedelta(days=1)).not_valid_after(ahora + datetime.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(clave_raiz, hashes.SHA256())
    )
    clave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'TSA firmada por la raíz')]))
        .issuer_name(nombre_raiz)
        .public_key(clave.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(ahora - datetime.timedelta(days=1)).not_valid_after(ahora + datetime.timedelta(days=30))
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.TIME_STAMPING]), critical=True)
        .sign(clave_raiz, hashes.SHA256())
    )
    der_clave = clave.private_bytes(
        serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    )
    dummy = Dummy(
        tsa_cert=asn1_x509.Certificate.load(cert.public_bytes(serialization.Encoding.DER)),
        tsa_key=asn1_keys.PrivateKeyInfo.load(der_clave),
    )
    return cert.public_bytes(serialization.Encoding.PEM), dummy


@skipUnless(shutil.which('openssl'), 'sin openssl')
class PaqueteOpensslTsaConRaizTest(PaqueteOpensslTest):
    """Como en producción: el certificado fijado es el de la TSA, no autofirmado, y su raíz no
    viene en el paquete. Los comandos del paquete tienen que verificar igual (regresión del 30 nov)."""

    def setUp(self):
        tsa = _crear_tsa_con_raiz()
        _TSA.insert(0, tsa)
        self.addCleanup(_TSA.remove, tsa)
        ruta = _guardar_pem(self, tsa[0])
        with override_settings(TSA_CERT=ruta, TSA_MANIFIESTO_URL=''):
            _ConPaqueteExtraido.setUp(self)


class PaquetePrecondicionesTest(_ConExpediente, TestCase):
    def setUp(self):
        self._crear_expediente()

    def _falla(self, motivo):
        from .services.paquete import PaqueteNoDisponible
        self.inspeccion.refresh_from_db()
        with self.assertRaises(PaqueteNoDisponible) as ctx:
            _construir(self.inspeccion)
        self.assertIn(motivo, str(ctx.exception))

    def test_exige_inspeccion_completada(self):
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(estado=Inspeccion.Estado.EN_PROGRESO)
        self._falla('completada')

    def test_exige_manifiesto_sellado(self):
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(manifiesto_tsa_token=None)
        self._falla('sellado')

    def test_exige_pdf_listo(self):
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(pdf_estado=Inspeccion.PdfEstado.PENDIENTE)
        self._falla('informe')

    def test_exige_que_el_pdf_exista(self):
        default_storage.delete(self.inspeccion.pdf_ruta)
        self._falla('informe')

    def test_exige_que_el_pdf_sea_de_la_raiz_vigente(self):
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(pdf_manifiesto_raiz='ab' * 32)
        self._falla('versión anterior')

    def test_storage_caido_no_se_presenta_como_integridad_rota(self):
        from .services.paquete import PaqueteNoDisponible
        default_storage.exists('')  # default_storage es perezoso: se fuerza a crear el storage real
        with patch.object(default_storage._wrapped, 'exists', side_effect=ConnectionError('R2 no responde')):
            with self.assertRaises(PaqueteNoDisponible) as ctx:
                # El PDF se abre antes: se deja pasar y falla al leer las fotos
                with patch('inspecciones.services.paquete.abrir_pdf', return_value=io.BytesIO(PDF)):
                    _construir(self.inspeccion)
        self.assertIn('no responde', str(ctx.exception))

    def test_si_la_inspeccion_cambia_mientras_se_construye_no_se_entrega(self):
        from .services import paquete
        original = paquete._añadir_manifiestos_anteriores

        def reabrir_a_mitad(*args):
            reabrir_manifiesto(self.inspeccion.pk)
            return original(*args)

        with patch.object(paquete, '_añadir_manifiestos_anteriores', side_effect=reabrir_a_mitad):
            self._falla('ha cambiado')

    def test_foto_cambiada_en_el_storage_rompe_la_integridad(self):
        from .services.paquete import IntegridadRota
        nombre = self.fotos[0].foto.name
        default_storage.delete(nombre)
        default_storage.save(nombre, ContentFile(b'otra foto'))
        with self.assertRaises(IntegridadRota) as ctx:
            _construir(self.inspeccion)
        self.assertIn(str(self.fotos[0].pk), str(ctx.exception))

    def test_foto_desaparecida_rompe_la_integridad(self):
        from .services.paquete import IntegridadRota
        default_storage.delete(self.fotos[1].foto.name)
        with self.assertRaises(IntegridadRota):
            _construir(self.inspeccion)

    def test_evidencia_borrada_del_manifiesto_rompe_la_integridad(self):
        from .services.paquete import IntegridadRota
        Evidencia.objects.filter(pk=self.fotos[0].pk).delete()
        with self.assertRaises(IntegridadRota):
            _construir(self.inspeccion)


class PdfYReaperturaTest(_ConExpediente, TestCase):
    def setUp(self):
        self._crear_expediente()

    def test_reabrir_deja_el_pdf_pendiente(self):
        reabrir_manifiesto(self.inspeccion.pk)
        self.inspeccion.refresh_from_db()
        self.assertEqual(self.inspeccion.pdf_estado, Inspeccion.PdfEstado.PENDIENTE)

    @patch('inspecciones.services.pdf_signer.firmar_pdf_reclamacion')
    @patch('inspecciones.services.pdf_generator.generar_informe_base')
    def test_el_pdf_guarda_la_raiz_que_lleva(self, mock_base, mock_firma):
        from .tasks import generar_pdf_async
        mock_base.side_effect = lambda insp, ruta: open(ruta, 'wb').close() or ruta
        mock_firma.side_effect = lambda entrada, salida: open(salida, 'wb').write(PDF)
        # Como claim_report: reserva GENERANDO antes de encolar
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(
            pdf_manifiesto_raiz=None, pdf_estado=Inspeccion.PdfEstado.GENERANDO,
        )
        generar_pdf_async.apply(args=[self.inspeccion.pk])
        self.inspeccion.refresh_from_db()
        self.assertEqual(self.inspeccion.pdf_estado, Inspeccion.PdfEstado.LISTO)
        self.assertEqual(self.inspeccion.pdf_manifiesto_raiz, self.inspeccion.manifiesto_raiz)

    @patch('inspecciones.services.pdf_signer.firmar_pdf_reclamacion')
    @patch('inspecciones.services.pdf_generator.generar_informe_base')
    def test_si_la_raiz_cambia_durante_la_generacion_el_pdf_se_descarta(self, mock_base, mock_firma):
        from .tasks import generar_pdf_async
        mock_base.side_effect = lambda insp, ruta: open(ruta, 'wb').close() or ruta

        def firmar_y_reabrir(entrada, salida):
            Inspeccion.objects.filter(pk=self.inspeccion.pk).update(manifiesto_raiz='ef' * 32)
            open(salida, 'wb').write(PDF)

        mock_firma.side_effect = firmar_y_reabrir
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(pdf_estado=Inspeccion.PdfEstado.GENERANDO)
        generar_pdf_async.apply(args=[self.inspeccion.pk])
        self.inspeccion.refresh_from_db()
        self.assertEqual(self.inspeccion.pdf_estado, Inspeccion.PdfEstado.PENDIENTE)
        self.assertNotEqual(self.inspeccion.pdf_manifiesto_raiz, 'ef' * 32)


class PaqueteDescargaTest(_ConExpediente, APITestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()  # el throttle guarda contadores en caché
        self.addCleanup(cache.clear)
        self._crear_expediente()
        self.url = f'/api/v1/inspecciones/{self.inspeccion.pk}/paquete-probatorio/'

    def test_admin_propietario_descarga_el_zip(self):
        self.client.force_authenticate(self.admin)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp['Content-Type'], 'application/zip')
        self.assertIn('no-store', resp['Cache-Control'])
        self.assertIn(f'CheckIt_Expediente_{self.inspeccion.pk}.zip', resp['Content-Disposition'])
        z = zipfile.ZipFile(io.BytesIO(b''.join(resp.streaming_content)))
        self.assertIn('SHA256SUMS', z.namelist())

    def test_operario_no_puede_descargarlo(self):
        self.client.force_authenticate(self.operario)
        self.assertEqual(self.client.get(self.url).status_code, status.HTTP_403_FORBIDDEN)

    def test_otro_admin_recibe_404(self):
        otro = User.objects.create_user(username='admin_otro', password='Pass1234!', role=User.Role.ADMIN)
        self.client.force_authenticate(otro)
        self.assertEqual(self.client.get(self.url).status_code, status.HTTP_404_NOT_FOUND)

    def test_sin_autenticar_no_puede_descargarlo(self):
        self.assertEqual(self.client.get(self.url).status_code, status.HTTP_401_UNAUTHORIZED)

    def test_precondicion_incumplida_devuelve_409_con_motivo(self):
        Inspeccion.objects.filter(pk=self.inspeccion.pk).update(pdf_estado=Inspeccion.PdfEstado.PENDIENTE)
        self.client.force_authenticate(self.admin)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, status.HTTP_409_CONFLICT)
        self.assertIn('informe', resp.json()['error'])

    def test_integridad_rota_devuelve_409_y_no_entrega_nada(self):
        default_storage.delete(self.fotos[0].foto.name)
        default_storage.save(self.fotos[0].foto.name, ContentFile(b'otra foto'))
        self.client.force_authenticate(self.admin)
        with self.assertLogs('inspecciones.services.paquete', level='ERROR'):
            resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, status.HTTP_409_CONFLICT)
        self.assertIn('integridad', resp.json()['error'])

    def test_tiene_cuota_propia(self):
        self.client.force_authenticate(self.admin)
        with limitar(paquete='2/hour'):
            codigos = [self.client.get(self.url).status_code for _ in range(3)]
        self.assertEqual(codigos, [status.HTTP_200_OK] * 2 + [status.HTTP_429_TOO_MANY_REQUESTS])
