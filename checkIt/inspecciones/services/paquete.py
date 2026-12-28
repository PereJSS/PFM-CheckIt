"""
Paquete probatorio por inspección: un ZIP que un perito o un abogado puede
verificar sin CheckIt, solo con sha256sum, openssl y Python.

Lleva las fotos originales, el sello TSA de cada una, el manifiesto Merkle
congelado con el sello de su raíz, la ruta de inclusión de cada foto, los
manifiestos sellados de completados anteriores y el PDF firmado.

Se construye bajo demanda con lo ya guardado y sellado, y no se guarda. Antes
de entregarlo se recalcula el hash de cada foto: si alguna no coincide con el
manifiesto sellado, no se entrega nada.
"""
import base64
import hashlib
import json
import logging
import os
import re
import tempfile
import time
import zipfile
from pathlib import Path

from django.utils import timezone

from ..models import Inspeccion
from . import merkle
from .almacen import abrir_pdf
from .checklist import checklist_canonico
from .tsa import PERFIL_EVIDENCIAS, PERFIL_MANIFIESTO, configuracion, url_segura
from .verificador_paquete import (
    CAMPOS_SELLADOS,
    hoja_de_checklist,
    hojas_del_manifiesto,
    inspection_data,
    sealed_time,
    tiene_foto,
    version_de,
)

logger = logging.getLogger(__name__)

VERSION_PAQUETE = 1
_VERIFICADOR = Path(__file__).with_name('verificador_paquete.py')
# En memoria hasta este tamaño; por encima, a disco
_MAX_EN_MEMORIA = 16 * 1024 * 1024
_TROZO = 1024 * 1024
_EXTENSION = re.compile(r'^\.[a-z0-9]{1,5}$')


class PaqueteNoDisponible(Exception):
    """La inspección aún no tiene todo lo que el paquete necesita."""


class IntegridadRota(Exception):
    """Lo guardado no coincide con lo sellado: el paquete no se entrega."""


def nombre_paquete(inspeccion_id):
    return f'CheckIt_Expediente_{inspeccion_id}.zip'


def _abrir_pdf_listo(inspeccion):
    if inspeccion.estado != Inspeccion.Estado.COMPLETADA:
        raise PaqueteNoDisponible('La inspección no está completada.')
    if not inspeccion.manifiesto or not inspeccion.manifiesto_tsa_token:
        raise PaqueteNoDisponible('El manifiesto de la inspección aún no está sellado por la TSA.')
    if inspeccion.pdf_estado != Inspeccion.PdfEstado.LISTO:
        raise PaqueteNoDisponible('Genera antes el informe PDF firmado.')
    if inspeccion.pdf_manifiesto_raiz != inspeccion.manifiesto_raiz:
        raise PaqueteNoDisponible('El informe PDF es de una versión anterior de la inspección; genéralo de nuevo.')
    pdf = abrir_pdf(inspeccion)
    if pdf is None:
        raise PaqueteNoDisponible('El informe PDF firmado no está disponible; genéralo de nuevo.')
    return pdf


def _leer_foto(evidencia):
    """Bytes de la foto o None si no existe. Si el storage falla, PaqueteNoDisponible:
    un corte de red no es una prueba manipulada."""
    try:
        if not evidencia.foto or not evidencia.foto.storage.exists(evidencia.foto.name):
            return None
        with evidencia.foto.open('rb') as f:
            return f.read()
    except FileNotFoundError:
        return None
    except Exception as e:
        logger.warning('No se pudo leer la foto de la evidencia %s', evidencia.pk, exc_info=True)
        raise PaqueteNoDisponible('El almacén de fotos no responde; inténtalo de nuevo en unos minutos.') from e


def _extension(evidencia):
    ext = os.path.splitext(evidencia.foto.name or '')[1].lower()
    return ext if _EXTENSION.match(ext) else '.bin'


def _iso(fecha):
    return fecha.isoformat() if fecha else None


def _seal_time(token, stored):
    """La hora que lleva el propio sello, que es la que comprueba verificar.py. Si no se puede
    leer, la guardada: el paquete se entrega y es verificar.py quien dice que el sello está mal."""
    if not token:
        return None
    try:
        return sealed_time(bytes(token))
    except ValueError:
        return stored


class _Zip:
    """ZIP en un archivo temporal que va anotando el SHA-256 de cada entrada."""

    def __init__(self):
        self.archivo = tempfile.SpooledTemporaryFile(max_size=_MAX_EN_MEMORIA)
        self.zip = zipfile.ZipFile(self.archivo, 'w')
        self.sumas = []

    def añadir(self, nombre, datos, comprimir=True):
        if isinstance(datos, str):
            datos = datos.encode('utf-8')
        # Fotos y PDF ya van comprimidos: se guardan tal cual
        metodo = zipfile.ZIP_DEFLATED if comprimir else zipfile.ZIP_STORED
        self.zip.writestr(nombre, datos, compress_type=metodo)
        self.sumas.append((hashlib.sha256(datos).hexdigest(), nombre))

    def añadir_archivo(self, nombre, archivo):
        """Copia un archivo abierto por trozos, sin comprimir: el PDF puede pesar 86 MB."""
        # Como writestr: sin esto, la entrada llevaría fecha de 1980 y ningún permiso
        ficha = zipfile.ZipInfo(nombre, date_time=time.localtime()[:6])
        ficha.external_attr = 0o600 << 16
        suma = hashlib.sha256()
        with self.zip.open(ficha, 'w') as entrada:
            while trozo := archivo.read(_TROZO):
                suma.update(trozo)
                entrada.write(trozo)
        self.sumas.append((suma.hexdigest(), nombre))

    def json(self, nombre, datos):
        self.añadir(nombre, json.dumps(datos, ensure_ascii=False, indent=2) + '\n')

    def cerrar(self):
        self.añadir('SHA256SUMS', ''.join(f'{suma}  {nombre}\n' for suma, nombre in self.sumas))
        self.zip.close()
        self.archivo.seek(0)
        return self.archivo

    def descartar(self):
        self.zip.close()
        self.archivo.close()


def _añadir_evidencias(paquete, inspeccion):
    """Fotos del manifiesto con su sello y su prueba; devuelve (fichas, avisos)."""
    manifiesto = inspeccion.manifiesto
    try:
        version = version_de(manifiesto)
        hojas = hojas_del_manifiesto(manifiesto)
        # Lo que se lee más abajo: si falta, también es un manifiesto ilegible (409, no 500)
        if not all(isinstance(manifiesto[campo], str) for campo in ('arbol', 'raiz')):
            raise ValueError('árbol o raíz mal formados')
        if any(type(hoja.get('evidencia')) is not int for hoja in manifiesto['hojas'] if tiene_foto(hoja, version)):
            raise ValueError('hoja sin evidencia')
    except (KeyError, TypeError, ValueError) as exc:
        logger.error('Paquete probatorio de la inspección %s: manifiesto sellado ilegible: %s', inspeccion.pk, exc)
        raise IntegridadRota(f'El manifiesto sellado de la inspección {inspeccion.pk} no se puede interpretar.') from exc
    evidencias = inspeccion.evidencias.in_bulk()
    fichas = []
    for indice, hoja in enumerate(manifiesto['hojas']):
        if not tiene_foto(hoja, version):
            # El checklist y la inspección no tienen foto: verificar.py los comprueba desde manifiesto.json
            continue
        evidencia = evidencias.pop(hoja['evidencia'], None)
        datos = _leer_foto(evidencia) if evidencia else None
        if datos is None or hashlib.sha256(datos).hexdigest() != hoja['sha256']:
            logger.error(
                'Paquete probatorio de la inspección %s: la evidencia %s no coincide con el manifiesto sellado',
                inspeccion.pk, hoja['evidencia'],
            )
            raise IntegridadRota(
                f'La evidencia {hoja["evidencia"]} no coincide con el manifiesto sellado de la inspección {inspeccion.pk}.'
            )
        base = f'evidencias/{indice:03d}_ev{evidencia.pk}'
        archivo = base + _extension(evidencia)
        paquete.añadir(archivo, datos, comprimir=False)
        sello = None
        if evidencia.tsa_token:
            sello = base + '.tst'
            paquete.añadir(sello, bytes(evidencia.tsa_token), comprimir=False)
        prueba = base + '.prueba.json'
        paquete.json(prueba, {
            'evidencia': evidencia.pk,
            'archivo': archivo,
            'arbol': manifiesto['arbol'],
            'version': version,
            'indice': indice,
            'total': len(hojas),
            # hoja_sha256 es el hash de la foto; hoja, lo que entra en el árbol (en v1, lo mismo)
            'hoja_sha256': hoja['sha256'],
            'hoja': hojas[indice].hex(),
            'ruta': [h.hex() for h in merkle.prueba_inclusion(hojas, indice)],
            'raiz': manifiesto['raiz'],
        })
        if version >= 2:
            # Sellados en la hoja: se enseña lo sellado, que es lo que verificar.py compara
            declarados = {campo: hoja['metadatos'].get(campo) for campo in CAMPOS_SELLADOS}
        else:
            declarados = {
                'descripcion': evidencia.descripcion or '',
                # Declarada por el operario: fuera del manifiesto v1 y sin sello
                'estancia': evidencia.estancia,
                # Punto del checklist que documenta (#19): declarado, fuera del manifiesto v1
                'punto': evidencia.punto_id,
                # Declarada por el dispositivo: fuera del manifiesto v1 y sin sello
                'capturada_en': _iso(evidencia.capturada_en),
            }
        fichas.append({
            'evidencia': evidencia.pk,
            'archivo': archivo,
            **declarados,
            'metadatos_sellados': version >= 2,
            'capturada_en_certificada': False,
            'avisos_hora': evidencia.avisos_hora(),
            'fecha_captura': _iso(evidencia.fecha_captura),
            'sha256': hoja['sha256'],
            'indice': indice,
            'prueba': prueba,
            'sello': sello,
            'tsa_timestamp': _seal_time(evidencia.tsa_token, _iso(evidencia.tsa_timestamp)),
        })

    # Evidencias antiguas sin hash válido: no están en el manifiesto ni tienen prueba
    avisos = []
    for evidencia in evidencias.values():
        datos = _leer_foto(evidencia)
        if datos is None:
            avisos.append(f'La evidencia {evidencia.pk} no está en el manifiesto y su foto no está disponible.')
            continue
        archivo = f'evidencias_sin_manifiesto/ev{evidencia.pk}{_extension(evidencia)}'
        paquete.añadir(archivo, datos, comprimir=False)
        avisos.append(f'{archivo} no está en el manifiesto sellado (sin hash válido al subirla): no tiene prueba de inclusión.')
    return fichas, avisos


def _añadir_manifiestos_anteriores(paquete, inspeccion):
    resumen = []
    for n, anterior in enumerate(inspeccion.manifiestos_anteriores or [], start=1):
        datos = {k: v for k, v in anterior.items() if k != 'tsa_token'}
        token = base64.b64decode(anterior['tsa_token']) if anterior.get('tsa_token') else None
        datos['tsa_timestamp'] = _seal_time(token, anterior.get('tsa_timestamp'))
        nombre = f'manifiestos_anteriores/{n:02d}_manifiesto.json'
        paquete.json(nombre, datos)
        sello = None
        if token:
            sello = f'manifiestos_anteriores/{n:02d}_raiz.tst'
            paquete.añadir(sello, token, comprimir=False)
        resumen.append({'raiz': anterior.get('raiz'), 'archivado': anterior.get('archivado'),
                        'manifiesto': nombre, 'sello': sello})
    return resumen


_BLOQUE_CERT = re.compile(rb'-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----', re.S)


def _añadir_certificados_tsa(paquete):
    """Certificados de TSA fijados en la configuración actual, por perfil ({perfil: archivo}).

    Del PEM solo se copian los bloques CERTIFICATE: nunca una clave que viniera en el mismo archivo.
    """
    por_perfil, por_contenido = {}, {}
    for perfil in (PERFIL_MANIFIESTO, PERFIL_EVIDENCIAS):
        ruta = configuracion(perfil)['cert_tsa']
        # Sin TSA propia, el manifiesto se sella con la de las fotos
        if not ruta and perfil == PERFIL_MANIFIESTO and not configuracion(perfil)['url']:
            ruta = configuracion(PERFIL_EVIDENCIAS)['cert_tsa']
        if not ruta:
            continue
        try:
            with open(ruta, 'rb') as f:
                pem = b'\n'.join(_BLOQUE_CERT.findall(f.read())) + b'\n'
        except OSError:
            logger.warning('No se pudo leer el certificado de la TSA del perfil %s', perfil)
            continue
        if pem.strip() and pem not in por_contenido:
            por_contenido[pem] = f'certificados_tsa/{perfil}.pem'
            paquete.añadir(por_contenido[pem], pem)
        if pem.strip():
            por_perfil[perfil] = por_contenido[pem]
    return por_perfil


def _checklist(inspeccion):
    version = version_de(inspeccion.manifiesto)
    if version >= 2:
        # El sellado en la última hoja, no el de la BD: verificar.py los compara
        hoja = hoja_de_checklist(inspeccion.manifiesto)
        if hoja is None:
            return None
        return {
            'sellado': True,
            'nota': f'Sellado en la última hoja del manifiesto (versión {version}).',
            **hoja['checklist'],
        }
    datos = checklist_canonico(inspeccion)
    if datos is None:
        return None
    return {
        'sellado': False,
        'nota': ('Declarado por el operario: no forma parte del manifiesto sellado. '
                 'Sale en el informe firmado.'),
        **datos,
    }


def _sealed_inspection(inspeccion):
    """Lo que v3 sella de la inspección, tal como se selló; nada en v1 y v2."""
    sealed = inspection_data(inspeccion.manifiesto)
    if sealed is None:
        return {}
    return {'propiedad_id': sealed['propiedad'], 'kind': sealed['kind'], 'baseline': sealed['baseline']}


def _property_warning(inspeccion):
    """El nombre y la dirección no se sellan: si la propiedad ya no es la sellada, son de otra."""
    sealed = inspection_data(inspeccion.manifiesto)
    if sealed is None or sealed['propiedad'] == inspeccion.propiedad_id:
        return []
    logger.error('Paquete probatorio de la inspección %s: su propiedad ya no es la sellada', inspeccion.pk)
    return [
        f'La inspección se selló con la propiedad {sealed["propiedad"]} y ahora está en la '
        f'{inspeccion.propiedad_id}: el nombre y la dirección que se muestran no son los de la sellada.',
    ]


def _expediente(inspeccion, fichas, anteriores, certificados, avisos):
    operario = inspeccion.operario
    return {
        'paquete': {'version': VERSION_PAQUETE, 'generado': timezone.now().isoformat(), 'generador': 'CheckIt'},
        'inspeccion': {
            'id': inspeccion.pk,
            'propiedad': inspeccion.propiedad.nombre,
            'direccion': inspeccion.propiedad.direccion,
            'operario': (operario.get_full_name() or operario.username) if operario else None,
            'fecha_creacion': _iso(inspeccion.fecha_creacion),
            'clave_verificacion': inspeccion.clave_verificacion,
            **_sealed_inspection(inspeccion),
        },
        'informe': 'informe_firmado.pdf',
        'manifiesto': {
            'archivo': 'manifiesto/manifiesto.json',
            'sello': 'manifiesto/raiz.tst',
            'raiz': inspeccion.manifiesto_raiz,
            'version': version_de(inspeccion.manifiesto),
            # Desde v2 hay hojas que no son una evidencia: hojas y evidencias pueden diferir
            'hojas': len(inspeccion.manifiesto['hojas']),
            'evidencias': len(fichas),
            'tsa_url': url_segura(inspeccion.manifiesto_tsa_url),
            'tsa_timestamp': _seal_time(
                inspeccion.manifiesto_tsa_token, _iso(inspeccion.manifiesto_tsa_timestamp),
            ),
            'tsa_cualificada': inspeccion.manifiesto_tsa_cualificada,
            'tsa_verificado': inspeccion.manifiesto_tsa_verificado,
        },
        'evidencias': fichas,
        'checklist': _checklist(inspeccion),
        'manifiestos_anteriores': anteriores,
        'certificados_tsa': sorted(set(certificados.values())),
        'avisos': avisos,
    }


_SIN_CERT = '<certificado de la TSA>'


def _comando_sello(datos, sello, ca):
    # -partial_chain: el certificado fijado de la TSA no suele ser autofirmado (lo firma su CA
    # raíz, que no viaja en el paquete); sin él openssl no lo acepta como ancla y da FAILED
    return f'openssl ts -verify {datos} -token_in -in {sello} -CAfile {ca} -partial_chain'


def _script_sellos(inspeccion, fichas, certificados):
    """verificar_sellos.sh: un comando de openssl por sello del paquete."""
    ca_manifiesto = certificados.get(PERFIL_MANIFIESTO, _SIN_CERT)
    ca_fotos = certificados.get(PERFIL_EVIDENCIAS, _SIN_CERT)
    lineas = [
        '#!/bin/sh',
        '# Verifica con openssl la firma de cada sello de tiempo del paquete. Ver LEEME.txt.',
        '# Cada comando debe terminar en "Verification: OK".',
        'set -e',
        _comando_sello(f'-digest {inspeccion.manifiesto_raiz}', 'manifiesto/raiz.tst', ca_manifiesto),
    ]
    lineas += [_comando_sello(f'-data {f["archivo"]}', f['sello'], ca_fotos) for f in fichas if f['sello']]
    return '\n'.join(lineas) + '\n'


# Lo que cambia en el LEEME según la versión del manifiesto (ADR-005)
_TEXTOS_LEEME = {
    1: {
        'manifiesto': (
            '- manifiesto/manifiesto.json: la lista ordenada de los hashes SHA-256 de las fotos,\n'
            '  congelada al completar la inspección, y su raíz Merkle (árbol RFC 6962).'
        ),
        'expediente': (
            '- expediente.json: el resumen de todo lo anterior y, si la inspección tiene checklist,\n'
            '  sus puntos y resultados (declarados por el operario, fuera del manifiesto sellado).'
        ),
        'verificar': '- verificar.py: comprueba hashes, árbol, pruebas de inclusión y la huella de cada sello.',
        'demuestra': (
            'Cada foto tiene un hash SHA-256. Ese hash es una hoja del manifiesto, y su prueba de\n'
            'inclusión lleva hasta la raíz {raiz}.\n'
            'La TSA selló esa raíz en una fecha concreta, así que ninguna foto se pudo cambiar,\n'
            'añadir ni quitar después de esa fecha sin que la verificación falle.\n'
            'En este manifiesto solo se sellan las fotos: la estancia, la descripción, la hora del\n'
            'dispositivo y el checklist los cubre la firma del informe.'
        ),
        'hora': '',
        'datos': '',
    },
    2: {
        'manifiesto': (
            '- manifiesto/manifiesto.json: el manifiesto (versión 2), congelado al completar la\n'
            '  inspección. Por cada foto, su hash SHA-256 y lo que declaró el operario (estancia,\n'
            '  descripción, punto del checklist y hora del dispositivo) con una sal aleatoria; si hay\n'
            '  checklist, una última hoja con él. Y su raíz Merkle (árbol RFC 6962).'
        ),
        'expediente': (
            '- expediente.json: el resumen de todo lo anterior. Los datos de cada foto y, si la\n'
            '  inspección tiene checklist, sus puntos y resultados son los sellados en el manifiesto.'
        ),
        'verificar': (
            '- verificar.py: comprueba hashes, árbol, pruebas de inclusión y la huella de cada sello,\n'
            '  y que los datos y el checklist de expediente.json son los sellados.'
        ),
        'demuestra': (
            'Cada foto tiene un hash SHA-256. Su hoja del manifiesto une ese hash con el de sus datos\n'
            'declarados (estancia, descripción, punto del checklist y hora del dispositivo, con su\n'
            'sal), y su prueba de inclusión lleva hasta la raíz {raiz}.\n'
            'Si hay checklist, va sellado en la última hoja.\n'
            'La TSA selló esa raíz en una fecha concreta, así que ninguna foto, ningún dato declarado\n'
            'ni el checklist se pudieron cambiar, añadir ni quitar después de esa fecha sin que la\n'
            'verificación falle.\n'
            'Sellar un dato prueba que no ha cambiado desde entonces, no que sea cierto: lo declaró\n'
            'el operario.'
        ),
        'hora': (
            '\n  En la versión 2 queda sellada: prueba que no se cambió después, no que sea correcta.'
        ),
        'datos': (
            '\nmanifiesto/manifiesto.json también contiene la estancia y la descripción de cada foto\n'
            'y el checklist.'
        ),
    },
}


_TEXTOS_LEEME[3] = {
    **_TEXTOS_LEEME[2],
    'manifiesto': (
        '- manifiesto/manifiesto.json: el manifiesto (versión 3), congelado al completar la\n'
        '  inspección. Por cada foto, su hash SHA-256 y lo que declaró el operario (estancia,\n'
        '  descripción, punto del checklist y hora del dispositivo) con una sal aleatoria; una\n'
        '  hoja con el tipo de inspección y la inspección con la que se compara; y, si hay\n'
        '  checklist, una última hoja con él. Y su raíz Merkle (árbol RFC 6962).'
    ),
    'verificar': (
        '- verificar.py: comprueba hashes, árbol, pruebas de inclusión y la huella de cada sello,\n'
        '  y que los datos, el tipo de inspección y el checklist de expediente.json son los sellados.'
    ),
    'demuestra': _TEXTOS_LEEME[2]['demuestra'] + (
        '\n\nTambién van sellados el número de la inspección, el de su propiedad, el tipo (entrada,\n'
        'salida o sin especificar) y, en una salida, el número y la raíz de la inspección con la\n'
        'que se compara (expediente.json, «baseline»). El nombre y la dirección de la propiedad\n'
        'no van sellados: los cubre la firma del informe.\n'
        'Si la raíz de «baseline» está en el paquete de la otra inspección, su contenido es el que\n'
        'había al completar esta. Si aquella se reabrió después, esa raíz estará en su carpeta\n'
        'manifiestos_anteriores/. Sin raíz (null), la otra inspección no tenía entonces un\n'
        'manifiesto con sello de tiempo que se pudiera usar.\n'
        'No demuestra que no hubiera otra inspección entre medias.'
    ),
    'hora': _TEXTOS_LEEME[2]['hora'].replace('En la versión 2 queda', 'En la versión 3 queda'),
}


def _leeme(inspeccion, fichas, certificados):
    raiz = inspeccion.manifiesto_raiz
    tsa = url_segura(inspeccion.manifiesto_tsa_url) or 'TSA no registrada'
    if inspeccion.manifiesto_tsa_cualificada:
        tipo_sello = f'Sello de tiempo cualificado (eIDAS), emitido por {tsa}.'
    else:
        tipo_sello = (f'Sello de tiempo NO cualificado, emitido por {tsa}. Es una prueba técnica '
                      'admisible y verificable, pero no tiene la presunción legal de un sello cualificado.')
    ca = certificados.get(PERFIL_MANIFIESTO, _SIN_CERT)
    sin_cert = '' if certificados else (
        '   El paquete no incluye el certificado de la TSA: descárgalo de la web del prestador.\n'
    )
    textos = _TEXTOS_LEEME[version_de(inspeccion.manifiesto)]
    return f"""PAQUETE PROBATORIO DE CHECKIT
Inspección {inspeccion.pk} · {inspeccion.propiedad.nombre} ({inspeccion.propiedad.direccion})
Generado el {timezone.now().strftime('%Y-%m-%d %H:%M %Z')}

{tipo_sello}

QUÉ CONTIENE
- informe_firmado.pdf: el acta de la inspección, firmada (PAdES con sello de tiempo).
  Si se compara con otra inspección, puede enseñar copias reducidas de fotos de aquella.
  Las originales no van en este paquete: pertenecen a esa otra inspección.
- evidencias/: cada foto tal como se subió, su sello de tiempo (.tst) si lo tiene y
  su prueba de inclusión en el manifiesto (.prueba.json).
{textos['manifiesto']}
- manifiesto/raiz.tst: el sello de tiempo RFC 3161 de esa raíz.
- manifiestos_anteriores/: los manifiestos sellados antes de reabrir la inspección, si los hubo.
{textos['expediente']}
- SHA256SUMS: el hash de cada archivo del paquete.
{textos['verificar']}
- verificar_sellos.sh: un comando de openssl por cada sello de tiempo del paquete.
- certificados_tsa/: los certificados de la TSA, si estaban configurados.

QUÉ DEMUESTRA
{textos['demuestra'].replace('{raiz}', raiz)}

Las horas de cada foto (expediente.json) no valen lo mismo:
- tsa_timestamp: la da la TSA. Prueba que la foto ya existía a esa hora.
- fecha_captura: la hora en que el servidor de CheckIt recibió la foto.
- capturada_en: la hora que declara el dispositivo al hacer la foto. Nadie la
  certifica: el reloj del móvil puede estar mal o haberse cambiado. Solo es creíble
  si es anterior a las otras dos y no muy lejana.{textos['hora']}

CÓMO VERIFICARLO
El paso decisivo es el 2: la firma de la TSA sobre la raíz no la puede rehacer quien
haya manipulado el paquete. Los demás pasos atan cada foto a esa raíz.

1. Hashes, árbol y huellas de los sellos (Python 3.8 o posterior, sin dependencias):

   python3 -I verificar.py .

   Comprueba también que los hashes, las raíces y las horas de los sellos que enseña
   expediente.json son los reales, y los manifiestos anteriores si los hay. Lo demás de
   expediente.json (avisos, dirección de la TSA, fecha_captura…) es informativo.

   verificar.py viene dentro del paquete: si desconfías de quien te lo entregó, compáralo
   con la copia de referencia de CheckIt o usa solo los pasos 2 y 3, que no dependen de él.
   La integridad de los archivos también se comprueba con: sha256sum -c SHA256SUMS

2. Sello de tiempo de la raíz del manifiesto (OpenSSL 1.1 o posterior):

   openssl ts -verify -digest {raiz} -token_in -in manifiesto/raiz.tst -CAfile {ca} -partial_chain

{sin_cert}   La raíz debe ser la que calcula verificar.py a partir de las fotos.
   -partial_chain acepta como ancla el certificado de la TSA que viene en el paquete. Para
   no depender de él, descarga el certificado raíz de la TSA de su web oficial y cambia
   «-CAfile {ca} -partial_chain» por «-CAfile <raíz de la TSA> -untrusted {ca}».
   Los .tst son TimeStampToken (por eso -token_in), no TimeStampResp.
   verificar_sellos.sh repite esta comprobación para cada sello del paquete.

3. Firma del PDF: ábrelo con un validador PAdES (por ejemplo, Adobe Acrobat Reader o
   pyhanko sign validate informe_firmado.pdf). El PDF muestra la misma raíz.

DATOS PERSONALES
El paquete contiene el nombre del operario, la dirección de la vivienda, las
descripciones de las fotos y las fotos tal como se tomaron, con sus metadatos (EXIF,
que pueden incluir la ubicación).{textos['datos']} Trátalo según la normativa de protección de datos.
"""


def _comprobar_que_no_cambio(inspeccion):
    """La construcción tarda: si mientras tanto se reabrió o se regeneró el PDF, no se entrega."""
    actual = Inspeccion.objects.filter(pk=inspeccion.pk).values(
        'estado', 'manifiesto_raiz', 'pdf_ruta', 'pdf_manifiesto_raiz',
    ).first()
    usado = {
        'estado': inspeccion.estado, 'manifiesto_raiz': inspeccion.manifiesto_raiz,
        'pdf_ruta': inspeccion.pdf_ruta, 'pdf_manifiesto_raiz': inspeccion.pdf_manifiesto_raiz,
    }
    if actual != usado:
        raise PaqueteNoDisponible('La inspección ha cambiado mientras se preparaba el paquete; inténtalo de nuevo.')


def construir_paquete(inspeccion):
    """El ZIP del expediente, abierto y al principio. Lanza PaqueteNoDisponible o IntegridadRota."""
    with _abrir_pdf_listo(inspeccion) as pdf:
        return _construir(inspeccion, pdf)


def _construir(inspeccion, pdf):
    paquete = _Zip()
    try:
        fichas, avisos = _añadir_evidencias(paquete, inspeccion)
        paquete.json('manifiesto/manifiesto.json', inspeccion.manifiesto)
        paquete.añadir('manifiesto/raiz.tst', bytes(inspeccion.manifiesto_tsa_token), comprimir=False)
        avisos += _property_warning(inspeccion)
        anteriores = _añadir_manifiestos_anteriores(paquete, inspeccion)
        certificados = _añadir_certificados_tsa(paquete)
        paquete.añadir_archivo('informe_firmado.pdf', pdf)
        paquete.json('expediente.json', _expediente(inspeccion, fichas, anteriores, certificados, avisos))
        paquete.añadir('LEEME.txt', _leeme(inspeccion, fichas, certificados))
        paquete.añadir('verificar_sellos.sh', _script_sellos(inspeccion, fichas, certificados))
        paquete.añadir('verificar.py', _VERIFICADOR.read_bytes())
        _comprobar_que_no_cambio(inspeccion)
        return paquete.cerrar()
    except Exception:
        paquete.descartar()
        raise
