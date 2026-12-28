#!/usr/bin/env python3
"""
Verificador del paquete probatorio de CheckIt.

Uso: python3 -I verificar.py <carpeta del paquete descomprimido>

Solo usa la biblioteca estándar de Python 3.8+ y no se conecta a CheckIt ni a
ningún otro sitio. Comprueba:

1. Que SHA256SUMS lista todos los archivos del paquete y que cada uno coincide.
2. Que la raíz del manifiesto se recalcula a partir de sus hojas (árbol RFC 6962)
   y que es la huella que lleva el sello de tiempo manifiesto/raiz.tst.
3. Que cada foto tiene el hash de su hoja, que su ruta de inclusión lleva a esa
   raíz y que su sello individual (si lo tiene) es de ese hash.
4. Que cada manifiesto archivado al reabrir la inspección da su raíz y que esa es la
   huella que lleva su sello.

Los hashes, las raíces y las horas de los sellos que enseña expediente.json tienen que ser
esos mismos. El resto de sus datos (avisos, dirección de la TSA, si el sello es cualificado,
fecha_captura…) son informativos: este script no los comprueba.

En la versión 2 del manifiesto cada hoja sella también los metadatos de la foto
(estancia, descripción, punto del checklist, hora del dispositivo) y la última, el
checklist: cambiar cualquiera de ellos en manifiesto.json cambia la raíz.
La versión 3 añade una hoja con el tipo de inspección (entrada o salida) y, en una
salida, la raíz de la inspección con la que se compara.

No comprueba la firma de los sellos ni la del PDF: eso se hace con openssl y con
un validador PAdES (ver LEEME.txt). Sin esa comprobación, quien rehiciera todo el
paquete con otros sellos también pasaría este script.

En CheckIt este archivo vive en inspecciones/services/verificador_paquete.py; el
árbol es una copia de services/merkle.py para que el paquete no dependa de nada.
"""
import datetime
import hashlib
import json
import os
import stat
import sys

# Archivos sin los que el paquete no prueba nada
ESENCIALES = ('expediente.json', 'informe_firmado.pdf', 'manifiesto/manifiesto.json', 'manifiesto/raiz.tst')
# OID de SHA-256 (2.16.840.1.101.3.4.2.1) y de id-ct-TSTInfo (1.2.840.113549.1.9.16.1.4), en DER
_OID_SHA256 = bytes.fromhex('608648016503040201')
_OID_TSTINFO = bytes.fromhex('2a864886f70d0109100104')


def _sha256(datos):
    return hashlib.sha256(datos).digest()


def _hash_hoja(hoja):
    return _sha256(b'\x00' + hoja)


def _hash_nodo(izquierda, derecha):
    return _sha256(b'\x01' + izquierda + derecha)


def raiz(hojas):
    n = len(hojas)
    if n == 0:
        return _sha256(b'')
    if n == 1:
        return _hash_hoja(hojas[0])
    k = 1
    while k * 2 < n:
        k *= 2
    return _hash_nodo(raiz(hojas[:k]), raiz(hojas[k:]))


def verificar_inclusion(hoja, indice, total, prueba, raiz_esperada):
    # RFC 9162 §2.1.3.2
    if not 0 <= indice < total:
        return False
    fn, sn = indice, total - 1
    r = _hash_hoja(hoja)
    for hermano in prueba:
        if sn == 0:
            return False
        if fn % 2 == 1 or fn == sn:
            r = _hash_nodo(hermano, r)
            while fn % 2 == 0 and fn != 0:
                fn >>= 1
                sn >>= 1
        else:
            r = _hash_nodo(r, hermano)
        fn >>= 1
        sn >>= 1
    return sn == 0 and r == raiz_esperada


# Formato de las hojas (ADR-005). Esta es la referencia: el backend de CheckIt importa
# estas funciones, así que el servidor y verificar.py no pueden dar bytes distintos.
# v1: el dato de cada hoja es el SHA-256 de la foto.
# v2: foto = 0x01 ‖ sha256(foto) ‖ sha256(metadatos con sal); checklist (última hoja,
# opcional) = 0x02 ‖ sha256({checklist, sal}). El primer byte separa los tipos.
# v3 (ADR-008): lo mismo y, entre las fotos y el checklist, siempre una hoja de la
# inspección = 0x03 ‖ sha256({inspeccion, propiedad, kind, baseline, sal}).
VERSIONES = (1, 2, 3)
KINDS = {None: 'sin especificar', 'CHECK_IN': 'de entrada', 'CHECK_OUT': 'de salida'}
_INSPECTION_FIELDS = {'inspeccion', 'propiedad', 'kind', 'baseline', 'sal'}
# Desde v3 no se admite nada más junto a lo sellado: parecería sellado sin estarlo
_LEAF_FIELDS = {
    'foto': {'tipo', 'evidencia', 'sha256', 'metadatos'},
    'inspeccion': {'tipo', 'metadatos'},
    'checklist': {'tipo', 'checklist', 'sal'},
}
_MANIFEST_FIELDS = {'version', 'inspeccion', 'algoritmo', 'arbol', 'hojas', 'raiz'}
# Raíz de un árbol sin hojas: es siempre la misma, así que no identifica ninguna inspección
_EMPTY_ROOT = hashlib.sha256(b'').hexdigest()
_HEX = frozenset('0123456789abcdef')
# Topes: un manifiesto guardado o un paquete hostil no deben agotar la pila ni la CPU
MAX_PROFUNDIDAD = 32
MAX_BYTES_HOJA = 1024 * 1024


def _es_hex(valor, largo):
    return isinstance(valor, str) and len(valor) == largo and _HEX.issuperset(valor)


def _sin_decimales(valor, profundidad=0):
    if profundidad > MAX_PROFUNDIDAD:
        raise ValueError('JSON demasiado anidado')
    if isinstance(valor, float):
        raise ValueError('el formato canónico no admite decimales')
    if isinstance(valor, dict):
        for clave, contenido in valor.items():
            if not isinstance(clave, str):
                raise ValueError('las claves tienen que ser texto')
            _sin_decimales(contenido, profundidad + 1)
    elif isinstance(valor, (list, tuple)):
        for contenido in valor:
            _sin_decimales(contenido, profundidad + 1)


def json_canonico(valor):
    """Bytes canónicos de un JSON: claves ordenadas por punto de código, sin espacios,
    UTF-8, sin decimales y con un tope de anidamiento. Es un formato propio: coincide con
    RFC 8785 mientras las claves no tengan caracteres fuera del plano básico."""
    _sin_decimales(valor)
    datos = json.dumps(
        valor, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False,
    ).encode('utf-8')
    if len(datos) > MAX_BYTES_HOJA:
        raise ValueError('hoja demasiado grande')
    return datos


def version_de(manifiesto):
    """Versión del manifiesto; sin el campo es v1. Una versión que no se conoce es un error:
    no se sabe qué sella."""
    if not isinstance(manifiesto, dict):
        raise ValueError('el manifiesto no es un objeto')
    version = manifiesto.get('version', 1)
    # type() y no isinstance: True no es la versión 1
    if type(version) is not int or version not in VERSIONES:
        raise ValueError(f'versión de manifiesto no admitida: {version!r}')
    return version


def _hash_foto(hoja):
    sha256 = hoja.get('sha256')
    if not _es_hex(sha256, 64):
        raise ValueError('hoja sin un SHA-256 en hexadecimal minúsculo')
    return bytes.fromhex(sha256)


def _check_inspection_leaf(data):
    """Estricto: un campo que no se conoce es algo sellado que no se sabría explicar."""
    if not isinstance(data, dict) or set(data) != _INSPECTION_FIELDS or not _es_hex(data['sal'], 32):
        raise ValueError('hoja de inspección mal formada o sin una sal válida')
    if type(data['inspeccion']) is not int or type(data['propiedad']) is not int:
        raise ValueError('hoja de inspección sin su inspección o su propiedad')
    kind, baseline = data['kind'], data['baseline']
    if not (kind is None or isinstance(kind, str)) or kind not in KINDS:
        raise ValueError(f'tipo de inspección desconocido: {kind!r}')
    if baseline is None:
        return
    if kind != 'CHECK_OUT':
        raise ValueError('solo una inspección de salida se compara con otra')
    if not isinstance(baseline, dict) or set(baseline) != {'inspeccion', 'raiz'} \
            or type(baseline['inspeccion']) is not int \
            or not (baseline['raiz'] is None or _es_hex(baseline['raiz'], 64)):
        raise ValueError('inspección de referencia mal formada')
    if not 0 < baseline['inspeccion'] < data['inspeccion']:
        raise ValueError('la inspección de referencia tiene que ser anterior')
    if baseline['raiz'] == _EMPTY_ROOT:
        raise ValueError('la raíz de referencia es la de un manifiesto vacío')


def datos_hoja(hoja, version):
    """Bytes que entran en el árbol por esta hoja (antes del prefijo 0x00 de RFC 6962)."""
    if not isinstance(hoja, dict):
        raise ValueError('hoja mal formada')
    if version == 1:
        return _hash_foto(hoja)
    if version not in VERSIONES:
        raise ValueError(f'versión de manifiesto no admitida: {version!r}')
    tipo = hoja.get('tipo')
    if version >= 3 and isinstance(tipo, str) and tipo in _LEAF_FIELDS and set(hoja) != _LEAF_FIELDS[tipo]:
        raise ValueError(f'hoja de tipo {tipo} con campos de más o de menos')
    if tipo == 'foto':
        metadatos = hoja.get('metadatos')
        if not isinstance(metadatos, dict) or not _es_hex(metadatos.get('sal'), 32):
            raise ValueError('hoja de foto sin metadatos o sin una sal válida')
        # La evidencia con la que se busca la foto tiene que ser la sellada
        evidencia = hoja.get('evidencia')
        if type(evidencia) is not int or type(metadatos.get('evidencia')) is not int \
                or metadatos['evidencia'] != evidencia:
            raise ValueError('la evidencia de la hoja no es la de sus metadatos')
        return b'\x01' + _hash_foto(hoja) + _sha256(json_canonico(metadatos))
    if tipo == 'checklist':
        if not isinstance(hoja.get('checklist'), dict) or not _es_hex(hoja.get('sal'), 32):
            raise ValueError('hoja del checklist sin checklist o sin una sal válida')
        return b'\x02' + _sha256(json_canonico({'checklist': hoja['checklist'], 'sal': hoja['sal']}))
    if tipo == 'inspeccion' and version >= 3:
        _check_inspection_leaf(hoja.get('metadatos'))
        return b'\x03' + _sha256(json_canonico(hoja['metadatos']))
    raise ValueError(f'tipo de hoja desconocido: {tipo!r}')


def tiene_foto(hoja, version):
    """Si la hoja corresponde a una foto (en v1, todas; después, las de tipo foto)."""
    return version == 1 or hoja['tipo'] == 'foto'


def hoja_de_checklist(manifiesto):
    """La hoja del checklist de un manifiesto v2 o v3 ya validado, o None."""
    hojas = manifiesto['hojas']
    return hojas[-1] if hojas and hojas[-1].get('tipo') == 'checklist' else None


def inspection_data(manifiesto):
    """Los datos sellados de la inspección de un manifiesto ya validado; None antes de v3."""
    # En v1 los campos de más de una hoja se ignoran: «tipo» no significa nada
    if version_de(manifiesto) < 3:
        return None
    return next((h['metadatos'] for h in manifiesto['hojas'] if h.get('tipo') == 'inspeccion'), None)


def metadatos_sha256(hoja):
    """Hash (hex) de los metadatos de una hoja de foto desde v2; None en las demás. Con la sal
    dentro no deja adivinar los metadatos, así que se puede enseñar sin ellos."""
    if not isinstance(hoja, dict) or hoja.get('tipo') != 'foto':
        return None
    datos_hoja(hoja, 2)
    return hashlib.sha256(json_canonico(hoja['metadatos'])).hexdigest()


def hojas_del_manifiesto(manifiesto):
    """Datos de todas las hojas, en orden. ValueError si alguna no se puede interpretar."""
    version = version_de(manifiesto)
    if version >= 3 and not set(manifiesto) <= _MANIFEST_FIELDS:
        raise ValueError('el manifiesto tiene campos que no se conocen')
    # No entran en la raíz: solo se admite el valor que de verdad se ha usado
    if version >= 3 and (manifiesto.get('algoritmo'), manifiesto.get('arbol')) != ('sha256', 'RFC6962-SHA256'):
        raise ValueError('algoritmo o árbol del manifiesto desconocidos')
    hojas = manifiesto.get('hojas')
    if not isinstance(hojas, list):
        raise ValueError('las hojas del manifiesto no son una lista')
    datos = [datos_hoja(hoja, version) for hoja in hojas]
    if version >= 2:
        checklists = [i for i, hoja in enumerate(hojas) if hoja['tipo'] == 'checklist']
        if checklists and checklists != [len(hojas) - 1]:
            raise ValueError('la hoja del checklist tiene que ser una sola y la última')
        evidencias = [hoja['evidencia'] for hoja in hojas if hoja['tipo'] == 'foto']
        if len(set(evidencias)) != len(evidencias):
            raise ValueError('dos hojas de la misma evidencia')
    if version >= 3:
        positions = [i for i, hoja in enumerate(hojas) if hoja['tipo'] == 'inspeccion']
        if positions != [len(evidencias)]:
            raise ValueError('la hoja de la inspección tiene que ser una sola y seguir a las fotos')
        if type(manifiesto.get('inspeccion')) is not int \
                or hojas[len(evidencias)]['metadatos']['inspeccion'] != manifiesto['inspeccion']:
            raise ValueError('la inspección del manifiesto no es la de su hoja')
    return datos


def _der(datos, etiqueta_esperada):
    """Contenido y resto de un elemento DER con la etiqueta esperada."""
    if len(datos) < 2 or datos[0] != etiqueta_esperada:
        raise ValueError('sello de tiempo mal formado')
    largo, pos = datos[1], 2
    if largo & 0x80:
        n = largo & 0x7F
        if not 1 <= n <= 4:
            raise ValueError('sello de tiempo mal formado')
        largo, pos = int.from_bytes(datos[2:2 + n], 'big'), 2 + n
    if pos + largo > len(datos):
        raise ValueError('sello de tiempo truncado')
    return datos[pos:pos + largo], datos[pos + largo:]


def _saltar(datos):
    """Resto tras el primer elemento DER, sea cual sea su etiqueta."""
    return _der(datos, datos[0] if datos else -1)[1]


def _tst_info(token):
    """Lo que hay en el TSTInfo de un TimeStampToken DER (RFC 3161) desde messageImprint."""
    content_info, _ = _der(token, 0x30)
    resto = _saltar(content_info)                       # contentType (id-signedData)
    signed_data, _ = _der(_der(resto, 0xA0)[0], 0x30)
    resto = _saltar(_saltar(signed_data))               # version, digestAlgorithms
    encap, _ = _der(resto, 0x30)
    tipo, resto = _der(encap, 0x06)
    if tipo != _OID_TSTINFO:
        raise ValueError('el sello no es un TimeStampToken')
    octetos, _ = _der(_der(resto, 0xA0)[0], 0x04)
    tst_info, _ = _der(octetos, 0x30)
    return _saltar(_saltar(tst_info))                   # version, policy


def huella_sellada(token):
    """Hash SHA-256 (hex) que sella un TimeStampToken DER (RFC 3161, messageImprint).

    No valida la firma: eso lo hace openssl ts -verify.
    """
    imprint, _ = _der(_tst_info(token), 0x30)
    algoritmo, hashed = _der(imprint, 0x30)
    oid, _ = _der(algoritmo, 0x06)
    if oid != _OID_SHA256:
        raise ValueError('el sello no es de un hash SHA-256')
    return _der(hashed, 0x04)[0].hex()


def sealed_time(token):
    """Hora (UTC, ISO 8601, en segundos) que certifica un TimeStampToken: su genTime."""
    resto = _saltar(_saltar(_tst_info(token)))          # messageImprint, serialNumber
    text = _der(resto, 0x18)[0].decode('ascii')
    if not text.endswith('Z'):
        raise ValueError('la hora del sello no está en UTC')
    # RFC 3161 admite fracciones de segundo; CheckIt guarda la hora sin ellas
    moment = datetime.datetime.strptime(text[:-1].split('.')[0], '%Y%m%d%H%M%S')
    return moment.replace(tzinfo=datetime.timezone.utc).isoformat()


def _ruta_segura(nombre):
    """Solo rutas relativas dentro del paquete."""
    partes = nombre.replace('\\', '/').split('/')
    if nombre.startswith('/') or '..' in partes or ':' in nombre:
        raise ValueError(f'ruta no permitida: {nombre}')
    return os.path.join(*partes)


def _sin_duplicadas(pares):
    objeto = {}
    for clave, valor in pares:
        if clave in objeto:
            raise ValueError(f'clave duplicada en el JSON: {clave!r}')
        objeto[clave] = valor
    return objeto


def _leer_json(nombre):
    # Con claves repetidas, otro lector podría quedarse con otra versión del dato
    return json.loads(_leer(nombre), object_pairs_hook=_sin_duplicadas)


def _leer(nombre):
    ruta = _ruta_segura(nombre)
    # Ni enlaces simbólicos ni dispositivos: un paquete hostil podría apuntar a /dev/zero
    if not stat.S_ISREG(os.lstat(ruta).st_mode):
        raise ValueError(f'{nombre} no es un archivo normal')
    with open(ruta, 'rb') as f:
        return f.read()


def _archivos_del_paquete():
    archivos = set()
    for carpeta, _, nombres in os.walk('.'):
        for nombre in nombres:
            archivos.add(os.path.relpath(os.path.join(carpeta, nombre), '.').replace(os.sep, '/'))
    return archivos


class Informe:
    def __init__(self):
        self.fallos = 0

    def ok(self, texto):
        print(f'OK     {texto}')

    def fallo(self, texto):
        self.fallos += 1
        print(f'FALLO  {texto}')


def comprobar_sumas(informe):
    print('\n1. Integridad de los archivos (SHA256SUMS)')
    lineas = [linea for linea in _leer('SHA256SUMS').decode('utf-8').splitlines() if linea.strip()]
    for linea in lineas:
        if '  ' not in linea:
            informe.fallo(f'SHA256SUMS: línea mal formada: {linea[:80]!r}')
    lineas = [linea for linea in lineas if '  ' in linea]
    listados = {linea.split('  ', 1)[1] for linea in lineas}
    for nombre in ESENCIALES:
        if nombre not in listados:
            informe.fallo(f'{nombre}: falta en SHA256SUMS')
    for nombre in sorted(_archivos_del_paquete() - listados - {'SHA256SUMS'}):
        informe.fallo(f'{nombre}: está en el paquete pero no en SHA256SUMS')
    for linea in lineas:
        suma, nombre = linea.split('  ', 1)
        try:
            real = hashlib.sha256(_leer(nombre)).hexdigest()
        except (OSError, ValueError) as e:
            informe.fallo(f'{nombre}: {e}')
            continue
        if real == suma:
            informe.ok(nombre)
        else:
            informe.fallo(f'{nombre}: el hash no coincide con SHA256SUMS')


def comprobar_manifiesto(informe):
    print('\n2. Raíz del manifiesto Merkle')
    manifiesto = _leer_json('manifiesto/manifiesto.json')
    version = version_de(manifiesto)
    hojas = hojas_del_manifiesto(manifiesto)
    calculada = raiz(hojas).hex()
    cuadra = calculada == manifiesto['raiz']
    if cuadra:
        informe.ok(f'raíz {calculada} ({len(hojas)} hojas, versión {version})')
    else:
        informe.fallo(f'la raíz recalculada {calculada} no es la del manifiesto {manifiesto["raiz"]}')
    sellada = huella_sellada(_leer('manifiesto/raiz.tst'))
    if sellada == calculada:
        informe.ok('manifiesto/raiz.tst sella esa raíz')
    else:
        cuadra = False
        informe.fallo(f'manifiesto/raiz.tst sella {sellada}, no la raíz recalculada')
    # El checklist no tiene foto: queda probado si su hoja entra en la raíz sellada
    if version >= 2 and cuadra and hoja_de_checklist(manifiesto):
        informe.ok(f'checklist sellado (hoja {len(hojas) - 1})')
    if version >= 3 and cuadra:
        informe.ok(_describe_inspection(inspection_data(manifiesto)))
    return manifiesto


def _describe_inspection(data):
    text = f'sellada como inspección {KINDS[data["kind"]]}'
    baseline = data['baseline']
    if baseline is None:
        return text
    root = f'raíz {baseline["raiz"]}' if baseline['raiz'] else 'sin raíz con la que comprobarla'
    return f'{text}, comparada con la {baseline["inspeccion"]} ({root})'


def _different(shown, sealed):
    """Campos de `sealed` que en `shown` faltan o tienen otro valor. Con json_canonico y no
    con ==: para Python, 1, 1.0 y True son iguales."""
    return [k for k, v in sealed.items() if k not in shown or json_canonico(shown[k]) != json_canonico(v)]


def comprobar_evidencias(informe, manifiesto):
    print('\n3. Cada foto, su hoja y su ruta hasta la raíz')
    expediente = _leer_json('expediente.json')
    raiz_sellada = bytes.fromhex(manifiesto['raiz'])
    version = version_de(manifiesto)
    hojas = hojas_del_manifiesto(manifiesto)
    # Solo las hojas de foto necesitan una foto
    vistas = {i for i, h in enumerate(manifiesto['hojas']) if not tiene_foto(h, version)}
    photo_count = len(hojas) - len(vistas)
    for ficha in expediente['evidencias']:
        archivo = ficha['archivo']
        try:
            datos = _leer(archivo)
            prueba = _leer_json(ficha['prueba'])
        except (OSError, ValueError) as e:
            informe.fallo(f'{archivo}: {e}')
            continue
        indice = prueba['indice']
        if type(indice) is not int or not 0 <= indice < len(hojas):
            informe.fallo(f'{archivo}: su prueba apunta a una hoja que no existe')
            continue
        hoja = manifiesto['hojas'][indice]
        if not tiene_foto(hoja, version) or (version >= 2 and _different(ficha, {'evidencia': hoja['evidencia']})):
            informe.fallo(f'{archivo}: la hoja {indice} no es la de esta foto')
            continue
        if indice in vistas:
            informe.fallo(f'{archivo}: ficha repetida de la hoja {indice}')
            continue
        real = hashlib.sha256(datos).hexdigest()
        if real != hoja.get('sha256'):
            informe.fallo(f'{archivo}: su hash no es el de la hoja {indice} del manifiesto')
            continue
        if version >= 2:
            # Lo que enseña el expediente tiene que ser lo sellado, no otra cosa
            distintos = _different(
                {c: ficha.get(c) for c in CAMPOS_SELLADOS}, {c: hoja['metadatos'].get(c) for c in CAMPOS_SELLADOS},
            )
            if distintos:
                informe.fallo(f'{archivo}: {", ".join(distintos)} de expediente.json no es lo sellado')
                continue
        ruta = [bytes.fromhex(h) for h in prueba['ruta']]
        if not verificar_inclusion(hojas[indice], indice, len(hojas), ruta, raiz_sellada):
            informe.fallo(f'{archivo}: la ruta de inclusión no lleva a la raíz sellada')
            continue
        if ficha.get('sello') and huella_sellada(_leer(ficha['sello'])) != real:
            informe.fallo(f'{ficha["sello"]}: no sella el hash de {archivo}')
            continue
        distintos = _different(prueba, {
            'hoja_sha256': real, 'hoja': hojas[indice].hex(), 'total': len(hojas), 'raiz': manifiesto['raiz'],
        })
        if distintos:
            informe.fallo(f'{archivo}: {", ".join(distintos)} de su prueba no es lo sellado')
            continue
        distintos = _different(ficha, {
            'sha256': real, 'indice': indice, 'metadatos_sellados': version >= 2,
            'tsa_timestamp': sealed_time(_leer(ficha['sello'])) if ficha.get('sello') else None,
        })
        if distintos:
            informe.fallo(f'{archivo}: {", ".join(distintos)} de expediente.json no es lo sellado')
            continue
        vistas.add(indice)
        informe.ok(f'{archivo} (hoja {indice})')
    faltan = set(range(len(hojas))) - vistas
    if faltan:
        informe.fallo(f'hojas del manifiesto sin foto verificada: {sorted(faltan)}')
    if version >= 2:
        comprobar_checklist(informe, manifiesto, expediente)
    check_inspection(informe, manifiesto, expediente)
    check_manifest_summary(informe, manifiesto, expediente, photo_count)
    return expediente


# Metadatos de cada foto que expediente.json enseña y que desde v2 van sellados
CAMPOS_SELLADOS = ('estancia', 'descripcion', 'punto', 'capturada_en')
# Campos del checklist de expediente.json que explican, no que se sellan
_NOTAS_CHECKLIST = ('sellado', 'nota')


def comprobar_checklist(informe, manifiesto, expediente):
    """Desde v2: el checklist de expediente.json es el de la hoja sellada, y solo hay uno si la hay."""
    hoja = hoja_de_checklist(manifiesto)
    mostrado = expediente.get('checklist')
    if hoja is None and mostrado is None:
        return
    if hoja is None:
        informe.fallo('expediente.json enseña un checklist que no está en el manifiesto sellado')
    elif not isinstance(mostrado, dict):
        informe.fallo('el manifiesto sella un checklist que expediente.json no enseña')
    else:
        sin_notas = {k: v for k, v in mostrado.items() if k not in _NOTAS_CHECKLIST}
        if json_canonico(sin_notas) == json_canonico(hoja['checklist']):
            informe.ok('el checklist de expediente.json es el sellado')
        else:
            informe.fallo('el checklist de expediente.json no es el sellado')


# Campo de expediente.json → campo sellado en la hoja de la inspección
_SHOWN_INSPECTION = {'id': 'inspeccion', 'propiedad_id': 'propiedad', 'kind': 'kind', 'baseline': 'baseline'}


def check_inspection(informe, manifiesto, expediente):
    """Desde v3, los datos de la inspección de expediente.json son los sellados; antes no
    se sellaban, así que no pueden aparecer."""
    sealed, shown = inspection_data(manifiesto), expediente.get('inspeccion')
    if not isinstance(shown, dict):
        informe.fallo('expediente.json no trae los datos de la inspección')
        return
    if sealed is None:
        invented = [k for k in _SHOWN_INSPECTION if k != 'id' and k in shown]
        if invented:
            informe.fallo(f'{", ".join(invented)} de la inspección no está en el manifiesto sellado')
        return
    different = _different(shown, {k: sealed[field] for k, field in _SHOWN_INSPECTION.items()})
    if different:
        informe.fallo(f'{", ".join(different)} de la inspección en expediente.json no es lo sellado')
    else:
        informe.ok('número, propiedad, tipo y referencia de la inspección en expediente.json son los sellados')


def check_manifest_summary(informe, manifiesto, expediente, photo_count):
    shown = expediente.get('manifiesto')
    if not isinstance(shown, dict):
        informe.fallo('expediente.json no trae los datos del manifiesto')
        return
    different = _different(shown, {
        'archivo': 'manifiesto/manifiesto.json', 'sello': 'manifiesto/raiz.tst', 'raiz': manifiesto['raiz'],
        'version': version_de(manifiesto), 'hojas': len(manifiesto['hojas']), 'evidencias': photo_count,
        'tsa_timestamp': sealed_time(_leer('manifiesto/raiz.tst')),
    })
    if different:
        informe.fallo(f'{", ".join(different)} del manifiesto en expediente.json no es lo sellado')
    else:
        informe.ok('raíz, versión, recuentos y hora del sello en expediente.json son los del manifiesto')


_ARCHIVE_FOLDER = 'manifiestos_anteriores/'


def check_archived(informe, manifiesto, expediente):
    """Los manifiestos de completados anteriores: cada uno da su raíz y su sello es de ella."""
    entries = expediente.get('manifiestos_anteriores')
    if not isinstance(entries, list):
        informe.fallo('manifiestos_anteriores de expediente.json no es una lista')
        return
    in_folder = {n for n in _archivos_del_paquete() if n.startswith(_ARCHIVE_FOLDER)}
    if entries or in_folder:
        print('\n4. Manifiestos sellados antes de reabrir la inspección')
    listed = set()
    for entry in entries:
        name = entry['manifiesto']
        if name in listed:
            informe.fallo(f'{name}: repetido en expediente.json')
            continue
        listed |= {name, entry['sello']}
        try:
            root = _check_archive(entry, _leer_json(name), manifiesto['inspeccion'])
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            informe.fallo(f'{name}: {e}')
        else:
            informe.ok(f'{name}: raíz {root}, y {entry["sello"]} la sella')
    for name in sorted(in_folder - listed):
        informe.fallo(f'{name}: no está en expediente.json')


def _check_archive(entry, archived, inspection_id):
    """Raíz (hex) de un manifiesto archivado; ValueError si algo no cuadra."""
    old = archived['manifiesto']
    root = raiz(hojas_del_manifiesto(old)).hex()
    if {root} != {old['raiz'], archived['raiz'], entry['raiz']}:
        raise ValueError(f'la raíz recalculada {root} no es la que se enseña')
    if old['inspeccion'] != inspection_id:
        raise ValueError('es de otra inspección')
    if not entry['sello']:
        raise ValueError('no tiene sello')
    token = _leer(entry['sello'])
    if huella_sellada(token) != root:
        raise ValueError(f'{entry["sello"]} no sella su raíz')
    if archived['tsa_timestamp'] != sealed_time(token):
        raise ValueError('tsa_timestamp no es la hora de su sello')
    return root


def main():
    if len(sys.argv) != 2:
        print('Uso: python3 -I verificar.py <carpeta del paquete descomprimido>')
        return 2
    os.chdir(sys.argv[1])
    informe = Informe()
    try:
        comprobar_sumas(informe)
        manifiesto = comprobar_manifiesto(informe)
        expediente = comprobar_evidencias(informe, manifiesto)
        check_archived(informe, manifiesto, expediente)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as e:
        informe.fallo(f'paquete incompleto o mal formado: {e}')
    if informe.fallos:
        print(f'\nRESULTADO: FALLO ({informe.fallos} comprobaciones no superadas)')
        return 1
    print('\nRESULTADO: OK en hashes, árbol y huellas de los sellos.')
    print('Falta comprobar la firma de los sellos con openssl y la del PDF (ver LEEME.txt).')
    return 0


if __name__ == '__main__':
    sys.exit(main())
