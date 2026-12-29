import hashlib
import io
import logging
import os
import unicodedata
from itertools import zip_longest
from pathlib import Path
from urllib.parse import urlparse
from xml.sax.saxutils import escape

from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.utils.dateparse import parse_datetime
from django.utils.timezone import localtime, now as tz_now
from PIL import Image as PILImage
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import (
    CondPageBreak,
    Flowable,
    Image,
    KeepTogether,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)
from reportlab.platypus.doctemplate import LayoutError

from core.images import InvalidPhoto, PhotoTooLarge, load_photo

from ..models import Evidencia, Inspeccion, caracter_prohibido_en_descripcion
from .pdf_stream import PhotoSpool, draw_jpeg, stream_document
from .verificador_paquete import huella_sellada, sealed_time

logger = logging.getLogger(__name__)

# ── Paleta (la de la web) ───────────────────────────────────────────────────
BRAND = colors.HexColor('#2563eb')
INK = colors.HexColor('#0f172a')
GREY = colors.HexColor('#475569')
LINE = colors.HexColor('#cbd5e1')
SOFT = colors.HexColor('#f1f5f9')
DANGER = colors.HexColor('#b91c1c')
DANGER_BG = colors.HexColor('#fef2f2')
DANGER_LINE = colors.HexColor('#fecaca')

PAGE_W, PAGE_H = A4
MARGIN = 2 * cm
# pdf_signer pone el sello visible de la firma arriba a la derecha de la última página, por
# encima de y=792: el contenido empieza más abajo y la cabecera solo ocupa la izquierda
TOP_MARGIN = 2.1 * cm
BRAND_WIDTH = 3 * cm
CONTENT_W = PAGE_W - 2 * MARGIN
PHOTO_W, PHOTO_H = 8.6 * cm, 7.4 * cm
PHOTO_PIXELS = 900  # unos 265 ppp a ese ancho: se imprime nítida
# Comparación: dos fotos por fila
PAIR_GAP = 0.5 * cm
PAIR_W, PAIR_H = (CONTENT_W - PAIR_GAP) / 2, 6 * cm
LOGO_W, LOGO_H = 5.2 * cm, 1.7 * cm

# Inter (OFL) va incrustada: la Helvetica del PDF no tiene griego, cirílico ni «□»
FONT, FONT_BOLD = 'Inter-Regular', 'Inter-SemiBold'
_FONTS_DIR = Path(__file__).resolve().parent.parent / 'fonts'
for _name in (FONT, FONT_BOLD):
    pdfmetrics.registerFont(TTFont(_name, str(_FONTS_DIR / f'{_name}.ttf')))
pdfmetrics.registerFontFamily(FONT, normal=FONT, bold=FONT_BOLD, italic=FONT, boldItalic=FONT_BOLD)
_GLYPHS = frozenset(pdfmetrics.getFont(FONT).face.charToGlyph)
MISSING = '□'
# Unen o varían otros caracteres; sueltos no se ven
_JOINERS = frozenset('\u200c\u200d\ufe0e\ufe0f')


def _styles():
    """Estilos del acta. `missing` recoge los caracteres que la letra no tiene y `changed`,
    las fotos cuyo archivo no coincide con su huella."""
    base = ParagraphStyle('value', fontName=FONT, fontSize=9.5, leading=14, textColor=INK)
    bold = ParagraphStyle('bold', parent=base, fontName=FONT_BOLD)
    small = ParagraphStyle('small', parent=base, fontSize=8.5, leading=12)
    return {
        'value': base,
        'small': small,
        'grey': ParagraphStyle('grey', parent=small, textColor=GREY),
        'warning': ParagraphStyle('warning', parent=small, textColor=DANGER),
        'mono': ParagraphStyle('mono', parent=base, fontName='Courier', fontSize=7.4, leading=11),
        'h1': ParagraphStyle('h1', parent=bold, fontSize=22, leading=28),
        'annex': ParagraphStyle('annex', parent=bold, fontSize=17, leading=23),
        'subtitle': ParagraphStyle('subtitle', parent=base, fontSize=12, leading=17),
        'h2': ParagraphStyle('h2', parent=bold, fontSize=13, leading=17, spaceBefore=16, spaceAfter=7, keepWithNext=1),
        'h3': ParagraphStyle('h3', parent=bold, fontSize=10, leading=14, spaceBefore=9, spaceAfter=4),
        'figure': ParagraphStyle('figure', parent=bold, fontSize=17, leading=21),
        'missing': set(),
        'changed': [],
        'baseline_changed': [],
        'sealed': {},
        'to_compare': set(),
        'pair_photos': {},
        'spool': PhotoSpool(),
    }


def _p(text, s, style='small'):
    """Párrafo sin huecos: lo que la letra no tiene sale como «□» y se explica al final."""
    out = []
    for c in text:
        if ord(c) in _GLYPHS or c in '\n\t':
            out.append(c)
        elif c not in _JOINERS:
            s['missing'].add(c)
            out.append(MISSING)
    return Paragraph(''.join(out), s[style])


_ROW_LINES = [
    ('LINEBELOW', (0, 0), (-1, -1), 0.5, LINE),
    ('VALIGN', (0, 0), (-1, -1), 'TOP'),
    ('TOPPADDING', (0, 0), (-1, -1), 5),
    ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
    ('LEFTPADDING', (0, 0), (0, -1), 0),
]


def _kv_table(rows, s):
    """Tabla clave / valor. Los valores llegan ya escapados y se parten en líneas: una
    celda de texto suelto no se parte y se saldría de la página."""
    table = Table(
        [[_p(key, s, 'grey'), _p(value, s)] for key, value in rows],
        colWidths=[4.5 * cm, CONTENT_W - 4.5 * cm],
    )
    table.setStyle(TableStyle(_ROW_LINES))
    return table


def _data_table(header, rows, widths, s):
    """Tabla con cabecera que se repite en cada página."""
    table = Table([[_p(title, s, 'grey') for title in header], *rows], colWidths=widths, repeatRows=1, splitInRow=1)
    table.setStyle(TableStyle([*_ROW_LINES, ('LINEBELOW', (0, 0), (-1, 0), 1, INK)]))
    return table


def _datetime(value):
    return localtime(value).strftime('%d/%m/%Y %H:%M:%S %Z')


def _leer_foto(evidencia):
    """
    La foto en memoria, leída a través del storage (S3/R2 no tiene ruta local), o None si ya no
    existe. Cualquier otro fallo sube y la tarea lo reintenta: seguir firmaría un acta sin una
    foto que sí está.
    """
    if not evidencia.foto:
        return None
    try:
        with evidencia.foto.open('rb') as f:
            return io.BytesIO(f.read())
    except FileNotFoundError:
        logger.error('La foto de la evidencia %s no está en el almacén: el acta sale sin ella', evidencia.pk)
        return None


def _host(url):
    return urlparse(url).hostname or url or '—'


def _descripcion_para_acta(texto):
    """Descripción escapada para Paragraph, con sus saltos de línea. Quita lo que la API
    ya rechaza (dirección del texto, invisibles…) por si quedan filas de antes de la regla."""
    # NFC antes de escapar: con las etiquetas ya puestas, un «>» podría componerse con lo siguiente
    texto = unicodedata.normalize('NFC', texto or '')
    limpio = ''.join(c for c in texto if not caracter_prohibido_en_descripcion(c) or c == '\r')
    limpio = limpio.replace('\r\n', '\n').replace('\r', '\n').strip()
    return escape(limpio).replace('\n', '<br/>')


_PROHIBIDOS_CORTO = frozenset({'Cc', 'Cf', 'Cs', 'Zl', 'Zp'})
_RESULTADO_ACTA = {
    'OK': '<font color="#047857"><b>OK</b></font>',
    'DANO': '<font color="#b91c1c"><b>Daño</b></font>',
    'NO_APLICA': 'No aplica',
    None: 'Sin marcar',
}


def _resultado_para_acta(resultado):
    return _RESULTADO_ACTA.get(resultado) or escape(str(resultado))


def _photo_refs(punto, numeros):
    return ', '.join(f'n.º {numeros[e]}' for e in punto['evidencias'] if e in numeros)


def _corto_para_acta(texto):
    """Nombre de plantilla, estancia o punto: escapado y sin controles ni invisibles. La API
    ya los rechaza; esto cubre lo guardado desde el shell o antes de la regla."""
    texto = unicodedata.normalize('NFC', texto or '')
    return escape(''.join(c for c in texto if unicodedata.category(c) not in _PROHIBIDOS_CORTO))


def _nota_para_tabla(texto):
    """Nota en una celda: los saltos de línea pasan a « / ». Una fila de Table no se parte
    entre páginas y cientos de saltos harían imposible generar el acta (LayoutError)."""
    lineas = [linea.strip() for linea in (texto or '').replace('\r\n', '\n').replace('\r', '\n').split('\n')]
    return _descripcion_para_acta(' / '.join(linea for linea in lineas if linea))


def _sealed_hashes(inspeccion):
    """Huella sellada de cada foto, por id. Vacío si no hay manifiesto legible o no da la raíz
    sellada: con uno alterado se acusaría a una foto auténtica."""
    from . import merkle
    from .manifiesto import leer_manifiesto
    from .verificador_paquete import hojas_del_manifiesto, tiene_foto

    if not inspeccion.manifiesto_raiz:
        return {}
    version, _ = leer_manifiesto(inspeccion.manifiesto)
    if version is None or merkle.raiz(hojas_del_manifiesto(inspeccion.manifiesto)).hex() != inspeccion.manifiesto_raiz:
        return {}
    return {h.get('evidencia'): h['sha256'] for h in inspeccion.manifiesto['hojas'] if tiene_foto(h, version)}


def _estado_sellado(inspeccion):
    """(versión, fotos selladas, diferencias con la BD) del manifiesto congelado. Versión
    None: no hay manifiesto o no se puede interpretar, y entonces el acta no afirma nada
    sellado."""
    from . import merkle
    from .manifiesto import diferencias_con_lo_sellado, leer_manifiesto
    from .verificador_paquete import hojas_del_manifiesto

    if not inspeccion.manifiesto_raiz:
        return None, None, []
    version, fotos = leer_manifiesto(inspeccion.manifiesto)
    if version is None:
        logger.error('Acta de la inspección %s: el manifiesto guardado no se puede interpretar', inspeccion.pk)
        return None, None, []
    diferencias = diferencias_con_lo_sellado(inspeccion) if version >= 2 else []
    if merkle.raiz(hojas_del_manifiesto(inspeccion.manifiesto)).hex() != inspeccion.manifiesto_raiz:
        # El manifiesto cambió en la BD: lo que dice ya no es lo que se selló
        diferencias.append('el manifiesto guardado no da su raíz')
    if diferencias:
        logger.error(
            'Acta de la inspección %s: la BD ya no coincide con lo sellado (%s)',
            inspeccion.pk, '; '.join(diferencias),
        )
    return version, fotos, diferencias


def _checklist_sellado(inspeccion):
    """Si el manifiesto congelado (v2 o v3, legible) lleva el checklist en su última hoja."""
    from .verificador_paquete import hoja_de_checklist

    version, _, _ = _estado_sellado(inspeccion)
    return version is not None and version >= 2 and hoja_de_checklist(inspeccion.manifiesto) is not None


def _seccion_checklist(inspeccion, s, numeros):
    """Checklist de la inspección (#19). `numeros`: id de evidencia → su número en el acta.

    Lo declara el operario. Con el manifiesto v2 va sellado en su última hoja; con un
    manifiesto v1, solo lo cubre la firma del informe."""
    from .checklist import checklist_canonico, resumen

    datos = checklist_canonico(inspeccion)
    if datos is None:
        return []
    r = resumen(inspeccion.pk)
    version, _, diferencias = _estado_sellado(inspeccion)
    if not inspeccion.manifiesto_raiz:
        if inspeccion.estado == Inspeccion.Estado.COMPLETADA:
            alcance = 'Declarado por el operario: el manifiesto aún no se ha congelado, así que no está sellado.'
        else:
            alcance = 'Declarado por el operario: se sella con el manifiesto al completar la inspección.'
    elif version is None:
        alcance = ('Declarado por el operario. El manifiesto guardado no se puede interpretar: '
                   'este informe no afirma que esté sellado.')
    elif any(d.startswith('el checklist') for d in diferencias):
        alcance = ('<b>Atención: el checklist actual no coincide con el sellado al completar.</b> '
                   'Lo sellado está en el paquete probatorio.')
    elif _checklist_sellado(inspeccion):
        alcance = ('Declarado por el operario y sellado en la última hoja del manifiesto: '
                   'cambiarlo después cambiaría la raíz.')
    else:
        alcance = ('Declarado por el operario: no forma parte del manifiesto sellado; queda cubierto '
                   'por la firma de este informe.')
    flowables = [
        _p('Checklist', s, 'h2'),
        _p(
            f"Plantilla «{_corto_para_acta(datos['plantilla'])}» (versión {datos['plantilla_version']}). "
            f"{r['puntos']} puntos: {r['ok']} OK, {r['danos']} con daño, "
            f"{r['no_aplica']} no aplica, {r['sin_marcar']} sin marcar.",
            s,
        ),
        _p(alcance, s, 'grey'),
    ]
    for estancia in datos['estancias']:
        filas = [
            [
                _p(_corto_para_acta(punto['texto']), s),
                _p(_resultado_para_acta(punto['resultado']), s),
                _p(_nota_para_tabla(punto['nota']) or '—', s),
                _p(_photo_refs(punto, numeros) or '—', s),
            ]
            for punto in estancia['puntos']
        ]
        flowables.append(KeepTogether([
            _p(_corto_para_acta(estancia['nombre']), s, 'h3'),
            _data_table(
                ('Punto', 'Resultado', 'Nota', 'Fotos'), filas,
                [5.2 * cm, 2.4 * cm, CONTENT_W - 10.4 * cm, 2.8 * cm], s,
            ),
        ]))
    return flowables


def _damages_section(inspeccion, s, numeros, comparison=None):
    """Los daños del checklist, para la primera página, y cómo estaba cada punto en la inspección de
    referencia si se puede comparar. Sin daños, nada."""
    from .checklist import checklist_canonico

    datos = checklist_canonico(inspeccion)
    danos = [
        (estancia['nombre'], punto)
        for estancia in (datos['estancias'] if datos else [])
        for punto in estancia['puntos'] if punto['resultado'] == 'DANO'
    ]
    if not danos:
        return []
    before = {pair.after.point_id: pair.before for pair in comparison.pairs} if comparison else {}
    filas = []
    for estancia, punto in danos:
        texto = f"<b>{_corto_para_acta(estancia)} · {_corto_para_acta(punto['texto'])}</b>"
        nota = _nota_para_tabla(punto['nota'])
        lineas = [texto, nota] if nota else [texto]
        if punto['id'] in before:
            lineas.append(
                f'<font color="#475569">En el acta {_report_number(comparison.baseline_id)}:</font> '
                f"{_state_before(before[punto['id']])}"
            )
        filas.append([
            _p('<br/>'.join(lineas), s),
            _p(f"Fotos: {_photo_refs(punto, numeros) or 'ninguna'}", s, 'grey'),
        ])
    tabla = Table(filas, colWidths=[CONTENT_W - 4.5 * cm, 4.5 * cm], splitInRow=1)
    tabla.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), DANGER_BG),
        ('LINEBEFORE', (0, 0), (0, -1), 3, DANGER),
        ('LINEBELOW', (0, 0), (-1, -2), 0.5, DANGER_LINE),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('LEFTPADDING', (0, 0), (-1, -1), 10),
        ('TOPPADDING', (0, 0), (-1, -1), 7),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 7),
    ]))
    return [_p('Daños que declaró el operario', s, 'h2'), tabla]


def _texto_evidencia(ev):
    """Estancia y descripción de una foto. Las escribe el operario: se escapan, porque
    Paragraph interpreta marcado, y se dice que las declara el operario."""
    descripcion = _descripcion_para_acta(ev.descripcion) or 'Sin descripción'
    if ev.punto_id:
        punto = ev.punto
        return (
            f'<b>{_corto_para_acta(punto.estancia.nombre)} · {_corto_para_acta(punto.texto)}</b> '
            f'(declarado por el operario)<br/>{descripcion}'
        )
    if not ev.estancia:
        return f'Descripción del operario: {descripcion}' if ev.descripcion else descripcion
    return f'<b>{_corto_para_acta(ev.estancia)}</b> (declarada por el operario)<br/>{descripcion}'


def _horas_evidencia(ev):
    """Las tres horas de una evidencia y quién da cada una (#29): el sello prueba que la
    foto existía a esa hora; la de captura solo la declara el dispositivo."""
    def linea(quien, fecha):
        return f'<font color="#475569">{quien}</font><br/>{fecha}'

    partes = [
        linea('Sello TSA (RFC 3161)', _datetime(ev.tsa_timestamp)) if ev.tsa_timestamp else 'Sello TSA pendiente',
        linea('Recibida por el servidor de CheckIt', _datetime(ev.fecha_captura)),
    ]
    if ev.capturada_en:
        partes.append(linea('Capturada, según el dispositivo', _datetime(ev.capturada_en)))
    avisos = ev.avisos_hora()
    if avisos:
        partes.append(
            f'<font color="#b91c1c"><b>Atención:</b> hora del dispositivo {" y ".join(avisos)}</font>'
        )
    return '<br/>'.join(partes)


class ReportPhoto(Flowable):
    """Foto JPEG del acta, guardada en disco. El `Image` de ReportLab guarda cada foto descomprimida
    hasta cerrar el documento."""

    hAlign = 'LEFT'

    def __init__(self, stored, width, height):
        super().__init__()
        self.stored = stored
        self.drawWidth, self.drawHeight = width, height

    def wrap(self, *available):
        return self.drawWidth, self.drawHeight

    def draw(self):
        draw_jpeg(self.canv, self.stored, self.drawWidth, self.drawHeight)


def _report_photo(copy, s, pixels, quality, max_width, max_height):
    """ReportPhoto con la copia reducida a esos píxeles, al mayor tamaño que quepa en la página."""
    copy.thumbnail((pixels, pixels))
    out = io.BytesIO()
    copy.save(out, 'JPEG', quality=quality)
    scale = min(max_width / copy.width, max_height / copy.height)
    return ReportPhoto(s['spool'].add(out.getvalue()), copy.width * scale, copy.height * scale)


def _photo_image(evidencia, s):
    """Copia de la foto para el acta, o un aviso. Se reduce, se endereza (el móvil apunta el
    giro en EXIF y el PDF no lo lee) y pierde sus metadatos, que pueden llevar la posición o
    el propietario del móvil. La original, intacta, está en el paquete probatorio."""
    def aviso(motivo):
        return _p(f'No se pudo cargar la foto en el informe ({motivo}).', s, 'warning')

    datos = _leer_foto(evidencia)
    if datos is None:
        return aviso('archivo no disponible')
    avisos = []
    # La sellada manda: quien cambia el archivo puede cambiar también la columna
    huella = s['sealed'].get(evidencia.pk) or (evidencia.hash_sha256 or '').strip().lower()
    if huella and hashlib.sha256(datos.getvalue()).hexdigest() != huella:
        logger.error('La foto guardada de la evidencia %s no coincide con su huella', evidencia.pk)
        s['changed'].append(evidencia.pk)
        avisos.append(_p(
            '<b>Atención:</b> el archivo guardado no coincide con su huella: esta no es la foto que se registró.',
            s, 'warning',
        ))
    try:
        copia, _ = load_photo(datos.getvalue())
        foto = _report_photo(copia, s, PHOTO_PIXELS, 85, PHOTO_W, PHOTO_H)
        if not avisos and evidencia.pk in s['to_compare']:
            s['pair_photos'][evidencia.pk] = _pair_photo(copia, s)
        return [foto, *avisos]
    except PhotoTooLarge:
        return [aviso('demasiado grande'), *avisos]
    except InvalidPhoto:
        logger.warning('Foto de la evidencia %s no compatible con el acta', evidencia.pk)
        return [aviso('formato no compatible'), *avisos]


# Topes de la comparación: cada foto se lee del almacén y se decodifica, en el mismo proceso y con
# el mismo plazo que el resto del acta
MAX_PAIRS_PER_POINT = 2
MAX_COMPARED_POINTS = 15
_PAIR_PIXELS = 700  # unos 215 ppp al ancho de la celda

def _damaged_pairs(comparison):
    return [pair for pair in comparison.pairs if pair.after.result == 'DANO']


def _photos_to_compare(comparison):
    """Las de esta inspección que saldrán en la comparación: se preparan con su ficha, sin leerlas otra vez."""
    if comparison is None:
        return set()
    return {
        photo.evidencia_id for pair in _damaged_pairs(comparison)[:MAX_COMPARED_POINTS]
        for photo in pair.after.photos[:MAX_PAIRS_PER_POINT]
    }


def _pair_photo(copy, s):
    return _report_photo(copy, s, _PAIR_PIXELS, 75, PAIR_W, PAIR_H)


def _state_before(point):
    if point is None:
        return 'este punto no figura'
    return 'ya constaba un daño' if point.result == 'DANO' else _resultado_para_acta(point.result)


def _seal_time(evidencia, sha256):
    """La hora que lleva el propio sello de esa huella, no la columna, que es un dato aparte."""
    if not evidencia.tsa_token:
        return 'pendiente'
    try:
        token = bytes(evidencia.tsa_token)
        if huella_sellada(token) != sha256:
            return 'no corresponde a esta foto'
        return _datetime(parse_datetime(sealed_time(token)))
    except ValueError:
        return 'ilegible'


def _sealed_photo_image(sealed, evidencia, s, changed):
    """La foto de la comparación, solo si el archivo guardado da la huella sellada: aquí se afirma
    cómo estaba algo, y otra foto diría otra cosa. Si no la da, la apunta en `changed`."""
    if sealed.evidencia_id in s['pair_photos']:
        return s['pair_photos'][sealed.evidencia_id]  # su ficha ya la comprobó con la huella sellada
    data = _leer_foto(evidencia)
    if data is None:
        return _p('Foto sellada, pero no se pudo leer al generar este informe.', s, 'warning')
    if hashlib.sha256(data.getvalue()).hexdigest() != sealed.sha256:
        logger.error('La foto guardada de la evidencia %s no es la sellada: no se enseña', sealed.evidencia_id)
        changed.append(sealed.evidencia_id)
        return _p('El archivo guardado no es el que se selló: no se enseña.', s, 'warning')
    try:
        copy, _ = load_photo(data.getvalue())
    except InvalidPhoto:
        return _p('Este informe no puede mostrar la foto (formato no compatible o demasiado grande).', s, 'warning')
    return _pair_photo(copy, s)


def _compared_photo(sealed, evidencias, label, s, changed):
    """Celda de una foto: la imagen, de qué acta sale y su hora de sello."""
    if sealed is None:
        return ''
    evidencia = evidencias.get(sealed.evidencia_id)
    if evidencia is None:
        image = _p('Foto sellada que ya no está en esa inspección.', s, 'warning')
    else:
        image = _sealed_photo_image(sealed, evidencia, s, changed)
        if sealed.evidencia_id not in changed:
            # De un archivo que no es el sellado no se da hora: parecería la suya
            label = f'{label} · sello TSA {_seal_time(evidencia, sealed.sha256)}'
    return [image, Spacer(1, 3), _p(f'{label}<br/>Huella sellada {sealed.sha256[:16]}…', s, 'grey')]


def _compared_point(pair, comparison, old, new, numeros, s):
    """Un punto con daño: cómo constaba en cada acta y sus fotos, las de antes a la izquierda."""
    number = _report_number(comparison.baseline_id)
    before = pair.before.photos if pair.before else ()
    after = pair.after.photos
    rows = []
    for left, right in list(zip_longest(before, after))[:MAX_PAIRS_PER_POINT]:
        rows.append([
            _compared_photo(left, old, f'Acta {number}', s, s['baseline_changed']),
            '',
            _compared_photo(right, new, f"Foto n.º {numeros.get(right.evidencia_id, '—')}" if right else '', s, s['changed']),
        ])
    # Sin ninguna foto en un lado, se dice: un hueco parecería un fallo
    if rows and not before:
        rows[0][0] = _p(f'Sin fotos selladas de este punto en el acta {number}.', s, 'grey')
    if rows and not after:
        rows[0][2] = _p('Sin fotos selladas de este punto en esta acta.', s, 'grey')
    header = Table([[
        _p(f'<b>Antes</b> (acta {number}): {_state_before(pair.before)}', s), '',
        _p(f'<b>Ahora</b>: {_resultado_para_acta(pair.after.result)}', s),
    ]], colWidths=[PAIR_W, PAIR_GAP, PAIR_W])
    layout = TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 0), ('TOPPADDING', (0, 0), (-1, -1), 3),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
    ])
    header.setStyle(layout)
    # Una tabla por fila: el título no se separa de la primera y ninguna se parte entre páginas
    tables = [Table([row], colWidths=[PAIR_W, PAIR_GAP, PAIR_W]) for row in rows]
    for table in tables:
        table.setStyle(layout)
    title = _p(f'{_corto_para_acta(pair.after.room)} · {_corto_para_acta(pair.after.text)}', s, 'h3')
    flowables = [KeepTogether([title, header, *tables[:1]]), *tables[1:]]
    hidden = max(len(before), len(after)) - MAX_PAIRS_PER_POINT
    if hidden > 0:
        flowables.append(_p(
            f'De este punto solo se comparan {MAX_PAIRS_PER_POINT} fotos por acta.', s, 'grey',
        ))
    return flowables


def _comparison_section(inspeccion, comparison, evidencias, numeros, s):
    """Antes y después (#17): los puntos con daño, con sus fotos lado a lado, y los demás que cambiaron."""
    if comparison is None:
        return []
    number = _report_number(comparison.baseline_id)
    title = _p(f'Comparación con el acta {number}', s, 'h2')
    if comparison.problem:
        return [title, _p(f'No se puede comparar punto por punto: {comparison.problem}.', s)]

    damaged = _damaged_pairs(comparison)
    changed = [
        pair for pair in comparison.pairs
        if pair.after.result != 'DANO' and (pair.before is None or pair.before.result != pair.after.result)
    ]
    flowables = [title, _p(
        'Diferencias entre lo que declararon los operarios en las dos inspecciones, según lo sellado en cada '
        'una. No dice cuándo ni quién causó un daño, ni si hubo otra inspección entre medias.', s, 'grey',
    )]
    shown = damaged[:MAX_COMPARED_POINTS]
    wanted = {photo.evidencia_id for pair in shown if pair.before for photo in pair.before.photos}
    # Solo las de esa inspección y de este cliente, diga lo que diga el manifiesto
    old = {
        ev.pk: ev for ev in Evidencia.objects.filter(
            pk__in=wanted, inspeccion_id=comparison.baseline_id,
            inspeccion__propiedad__owner_id=inspeccion.propiedad.owner_id,
        ).only('pk', 'foto', 'tsa_token')
    }
    new = {ev.pk: ev for ev in evidencias}
    for pair in shown:
        flowables += _compared_point(pair, comparison, old, new, numeros, s)
    if len(damaged) > len(shown):
        flowables.append(_p(
            f'Puntos con daño que no se comparan aquí: {len(damaged) - len(shown)}, para no alargar el acta. '
            'Están en la primera página y en el checklist.', s, 'grey',
        ))
    rows = [(pair.after, _state_before(pair.before), _resultado_para_acta(pair.after.result)) for pair in changed]
    rows += [(point, _state_before(point), 'este punto ya no figura') for point in comparison.removed]
    if rows:
        flowables += [
            _p('Otros cambios' if damaged else 'Cambios', s, 'h3'),
            _data_table(('Punto', f'Acta {number}', 'Esta acta'), [
                [_p(f'{_corto_para_acta(point.room)} · {_corto_para_acta(point.text)}', s), _p(_upper_first(was), s),
                 _p(_upper_first(now), s)]
                for point, was, now in rows
            ], [CONTENT_W - 9 * cm, 4.5 * cm, 4.5 * cm], s),
        ]
    if not damaged and not rows:
        flowables.append(_p('Según lo sellado, ningún punto cambió de resultado y esta inspección no declara daños.', s))
    elif old:
        flowables += [Spacer(1, 6), _p(
            f'Las fotos del acta {number} son copias reducidas. Las originales pertenecen a esa inspección, no a esta.',
            s, 'grey',
        )]
    return flowables


def _upper_first(text):
    return text[:1].upper() + text[1:]


# Más líneas no caben al lado de la foto: una fila de Table no se parte entre páginas
_MAX_SIDE_LINES = 12
_MAX_SIDE_CHARS = 450


def _photo_card(evidencia, numero, s):
    texto = _texto_evidencia(evidencia)
    larga = texto.count('<br/>') > _MAX_SIDE_LINES or len(texto) > _MAX_SIDE_CHARS
    lado = [_p(f'<b>Foto n.º {numero}</b>', s, 'value')]
    if not larga:
        lado.append(_p(texto, s))
    lado += [Spacer(1, 5), _p(_horas_evidencia(evidencia), s)]
    tarjeta = Table(
        [[_photo_image(evidencia, s), lado]],
        colWidths=[PHOTO_W + 0.5 * cm, CONTENT_W - PHOTO_W - 0.5 * cm],
    )
    tarjeta.setStyle(TableStyle([
        *_ROW_LINES, ('TOPPADDING', (0, 0), (-1, -1), 8), ('BOTTOMPADDING', (0, 0), (-1, -1), 10),
    ]))
    if larga:
        return [tarjeta, Spacer(1, 4), _p(texto, s), Spacer(1, 10)]
    return [tarjeta]


def _missing_manifest(inspeccion):
    if inspeccion.estado == Inspeccion.Estado.COMPLETADA:
        return 'Manifiesto pendiente: todavía no se ha generado.'
    return 'Manifiesto pendiente: se genera y se sella al completar la inspección.'


def _manifest_scope(version):
    """Qué cubre el sello, según la versión del manifiesto (None: ilegible)."""
    if version is None:
        return (
            '<b>El manifiesto guardado no se puede interpretar:</b> este informe no puede afirmar '
            'qué cubre el sello. Hay que revisarlo antes de usar el informe como prueba.'
        )
    if version == 1:
        return (
            'La raíz resume los hashes de todas las evidencias en el orden en que se registraron: '
            'cambiar, añadir o quitar una foto cambia la raíz. En este manifiesto solo se sellan las '
            'fotos: la estancia, la descripción, la hora del dispositivo y el checklist quedan '
            'cubiertos por la firma de este informe.'
        )
    inspection = (
        ' También sella el tipo de inspección y, si la hay, la raíz de la inspección con la que se compara.'
        if version >= 3 else ''
    )
    return (
        'La raíz resume, en el orden en que se registraron, el hash de cada foto junto con lo que '
        'declaró el operario (estancia, descripción, punto del checklist y hora del dispositivo) '
        'y, si hay checklist, el checklist en la última hoja: cambiar, añadir o quitar una foto o '
        'cualquiera de esos datos cambia la raíz. El sello prueba que esos datos no han cambiado '
        'desde entonces, no que sean ciertos; la hora del dispositivo sigue sin estar certificada.'
        f'{inspection}'
    )


def _sealed_baseline(inspeccion):
    """La referencia que lleva sellada esta inspección ({inspeccion, raiz}), o None."""
    from .verificador_paquete import inspection_data

    if _estado_sellado(inspeccion)[0] is None:
        return None
    sealed = inspection_data(inspeccion.manifiesto)
    return sealed and sealed['baseline']


def _baseline_section(inspeccion, s, comparison=None):
    """Con qué inspección se compara, según lo sellado, y qué no prueba esa referencia."""
    from .comparison import baseline_seal, find_sealed_root

    baseline = _sealed_baseline(inspeccion)
    if not baseline:
        return []
    number, root = _report_number(baseline['inspeccion']), baseline['raiz']
    rows, notes = [['Acta de referencia', number]], []
    if root is None:
        notes.append((
            'Al completar esta inspección, la de referencia no tenía una raíz con sello de tiempo que '
            'se pudiera usar: solo se sella su número. Esta acta no prueba qué contenía entonces.', 'warning',
        ))
    else:
        rows.append(['Raíz SHA-256 de la referencia', root])
        seal = comparison.seal if comparison else baseline_seal(
            find_sealed_root(baseline['inspeccion'], inspeccion.propiedad.owner_id, root),
        )
        if seal is None:
            notes.append((
                'Esa versión de la inspección de referencia ya no está disponible en esta cuenta. Solo se puede '
                'comprobar con su paquete probatorio, si alguien lo conserva.', 'warning',
            ))
        else:
            rows.append(['Sello de su raíz', _datetime(seal.sealed_at) if seal.sealed_at else '—'])
            notes.append((
                'La raíz identifica lo que contenía la inspección de referencia al completar esta. Para '
                f'comprobarlo hace falta el paquete probatorio del acta {number}.', 'grey',
            ))
            if seal.reopened:
                notes.append((
                    'La inspección de referencia se reabrió después. La raíz sellada es la que tenía al completar '
                    'esta: ese contenido va en la carpeta manifiestos_anteriores de su paquete.', 'grey',
                ))
            # Uno que no se puede leer tampoco prueba de qué inspección es
            if (seal.version or 1) < 3:
                notes.append((
                    'La referencia se selló con un formato anterior: sus datos no llevan sellados su número ni su '
                    'propiedad. Que sean de esta propiedad lo dice CheckIt, no el sello de la referencia.', 'warning',
                ))
    return [
        _p('Inspección de referencia', s, 'h2'), _kv_table(rows, s), Spacer(1, 0.2 * cm),
        *(_p(text, s, style) for text, style in notes),
    ]


def _seccion_manifiesto(inspeccion, s):
    """Raíz Merkle de la inspección y su sello de tiempo, o el motivo por el que falta."""
    flowables = [_p('Manifiesto de la inspección (árbol de Merkle, RFC 6962)', s, 'h2')]
    if not inspeccion.manifiesto_raiz:
        flowables.append(_p(_missing_manifest(inspeccion), s))
        return flowables

    # Desde v2 hay hojas que no son una evidencia: se cuentan solo las fotos
    version, num_fotos, diferencias = _estado_sellado(inspeccion)
    if inspeccion.manifiesto_tsa_token:
        ts = inspeccion.manifiesto_tsa_timestamp
        ts_str = _datetime(ts) if ts else '—'
        tipo = ('Sello de tiempo cualificado (eIDAS)' if inspeccion.manifiesto_tsa_cualificada
                else 'Sello de tiempo no cualificado')
        sello = f'{tipo} · {ts_str} · {escape(_host(inspeccion.manifiesto_tsa_url))}'
        if not inspeccion.manifiesto_tsa_verificado:
            sello += ' · emisor no verificado contra un certificado de TSA de confianza'
    else:
        sello = 'Sello pendiente: la TSA no respondió; se reintenta automáticamente.'
    filas = [
        ['Evidencias incluidas', str(num_fotos) if version else '—'],
        ['Versión del manifiesto', str(version) if version else '—'],
    ]
    if _checklist_sellado(inspeccion):
        filas.append(['Checklist', 'Sellado en la última hoja del manifiesto'])
    filas += [
        ['Raíz SHA-256', inspeccion.manifiesto_raiz],
        ['Sello RFC 3161', sello],
        ['Clave de verificación', inspeccion.clave_verificacion],
    ]
    flowables.append(_kv_table(filas, s))
    flowables.append(Spacer(1, 0.2 * cm))
    alcance = _manifest_scope(version)
    if diferencias:
        flowables.append(_p(
            '<b>Atención: lo que hay ahora en CheckIt ya no coincide con lo sellado</b> '
            f'({escape("; ".join(diferencias))}). Este informe muestra los datos actuales; los '
            'sellados están en el paquete probatorio, que verificar.py comprueba.',
            s, 'warning',
        ))
    flowables.append(_p(
        f'{alcance} Cada foto se puede comprobar por separado con su prueba de inclusión, que se '
        'obtiene con la foto y la clave de verificación: quien tenga este informe y la foto puede '
        'consultarla.',
        s, 'grey',
    ))
    return flowables


def _logo_image(brand):
    """El logotipo a su tamaño en el acta, o None. Uno roto no puede dejar sin acta."""
    if not brand.logo:
        return None
    datos = io.BytesIO(brand.logo)
    try:
        with PILImage.open(datos, formats=('PNG',)) as original:
            original.load()
            ancho, alto = original.size
        datos.seek(0)
        escala = min(LOGO_W / ancho, LOGO_H / alto)
        return Image(datos, width=ancho * escala, height=alto * escala, mask='auto', hAlign='LEFT')
    except SoftTimeLimitExceeded:
        raise
    except Exception:
        logger.error('El logotipo del cliente %s no se puede leer: el acta sale sin él', brand.user_id)
        return None


def _client_brand(inspeccion):
    from users.models import ClientBrand

    return ClientBrand.objects.filter(user=inspeccion.propiedad.owner_id).first()


def _brand_section(brand, s):
    """Franja con el logotipo y el nombre de quien encargó la inspección. Sin marca, nada."""
    if brand is None:
        return []
    logo = _logo_image(brand)
    if not logo and not brand.display_name:
        return []
    # El rótulo va siempre: un logotipo solo parecería el de quien emite o firma el acta
    rotulo = _p('Inspección encargada por', s, 'grey')
    if brand.display_name:
        texto = [rotulo, _p(f'<b>{_corto_para_acta(brand.display_name)}</b>', s, 'value')]
    else:
        texto = [rotulo, Spacer(1, 4), logo]
    if logo and brand.display_name:
        ancho_logo = logo.drawWidth + 0.45 * cm
        tabla = Table([[logo, texto]], colWidths=[ancho_logo, CONTENT_W - ancho_logo])
    else:
        tabla = Table([[texto]], colWidths=[CONTENT_W])
    tabla.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('TOPPADDING', (0, 0), (-1, -1), 0),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 9),
        ('LINEBELOW', (0, 0), (-1, -1), 0.5, LINE),
    ]))
    return [tabla, Spacer(1, 0.45 * cm)]


def _summary_section(inspeccion, s, num_fotos):
    """Lo que cualquiera necesita saber: qué, dónde, cuándo y cuántos daños."""
    from .checklist import resumen

    propiedad, operario = inspeccion.propiedad, inspeccion.operario
    story = [
        _p('Acta de inspección', s, 'h1'),
        _p(_corto_para_acta(propiedad.nombre), s, 'subtitle'),
        _p(_descripcion_para_acta(propiedad.direccion), s, 'grey'),
        Spacer(1, 0.45 * cm),
    ]
    datos = [
        ('Fecha', _datetime(inspeccion.fecha_creacion)),
        ('Operario', _corto_para_acta(operario.get_full_name() or operario.username) if operario else '—'),
        ('Estado', inspeccion.get_estado_display()),
        ('Número de acta', _report_number(inspeccion.pk)),
    ]
    if inspeccion.kind:
        datos.insert(0, ('Tipo de inspección', inspeccion.get_kind_display()))
    if inspeccion.kind == Inspeccion.Kind.CHECK_OUT:
        # Si borraron la referencia, su número solo queda en lo sellado
        baseline_id = inspeccion.baseline_id or (_sealed_baseline(inspeccion) or {}).get('inspeccion')
        datos.append(('Se compara con', f'Acta {_report_number(baseline_id)}' if baseline_id else 'Ninguna'))
    r = resumen(inspeccion.pk)
    if r is None:
        datos.append(('Fotos', str(num_fotos)))
    else:
        figura = f"<font color=\"#b91c1c\">{r['danos']}</font>" if r['danos'] else '0'
        cifras = Table([
            [_p(cifra, s, 'figure') for cifra in (figura, str(r['ok']), str(num_fotos))],
            [_p(texto, s, 'grey') for texto in ('puntos con daño', f"puntos correctos de {r['puntos']}", 'fotos')],
        ], colWidths=[CONTENT_W / 3] * 3)
        cifras.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), SOFT),
            ('BACKGROUND', (0, 0), (0, -1), DANGER_BG if r['danos'] else SOFT),
            ('LINEAFTER', (0, 0), (1, -1), 4, colors.white),
            ('LEFTPADDING', (0, 0), (-1, -1), 12),
            ('TOPPADDING', (0, 0), (-1, 0), 10),
            ('BOTTOMPADDING', (0, 0), (-1, 0), 2),
            ('TOPPADDING', (0, 1), (-1, 1), 0),
            ('BOTTOMPADDING', (0, 1), (-1, 1), 10),
        ]))
        story += [cifras, Spacer(1, 0.3 * cm)]
    story.append(_kv_table(datos, s))
    return story


def _verify_section(inspeccion, s):
    """Cómo comprobar el acta. Solo afirma lo que cubre el sello que hay de verdad."""
    story = [_p('Cómo comprobar esta acta', s, 'h2')]
    if not inspeccion.manifiesto_raiz:
        story.append(_p(f'Las fotos todavía no se pueden comprobar. {_missing_manifest(inspeccion)}', s))
        return story
    pagina = escape(settings.FRONTEND_URL.split('//')[-1].rstrip('/'))
    story += [
        _p(f'Cada foto se puede comprobar en <b>{pagina}/verificar</b> con el archivo original y esta clave:', s),
        _p(inspeccion.clave_verificacion, s, 'mono'),
        Spacer(1, 4),
    ]
    if s['baseline_changed']:
        story.append(_p(
            '<b>Atención: el archivo de alguna foto del acta de referencia no es el que se selló.</b> Está '
            'señalada en la comparación.', s, 'warning',
        ))
    version, selladas, diferencias = _estado_sellado(inspeccion)
    if version is None:
        story.append(_p(
            '<b>Atención: el manifiesto guardado no se puede interpretar.</b> Hay que revisarlo '
            'antes de usar esta acta como prueba.', s, 'warning',
        ))
    elif s['changed']:
        story.append(_p(
            '<b>Atención: el archivo de alguna foto no coincide con lo sellado.</b> Está señalada '
            'en la sección de fotos.', s, 'warning',
        ))
    elif diferencias:
        story.append(_p(
            '<b>Atención: lo que muestra esta acta ya no coincide con lo sellado.</b> El detalle '
            'está en el anexo técnico.', s, 'warning',
        ))
    elif selladas < inspeccion.evidencias.count():
        story.append(_p(
            '<b>Atención: alguna foto de esta acta no está en el manifiesto sellado.</b>', s, 'warning',
        ))
    elif not inspeccion.manifiesto_tsa_token:
        story.append(_p('El sello de tiempo del conjunto está pendiente. El detalle está en el anexo técnico.', s, 'grey'))
    elif not inspeccion.manifiesto_tsa_verificado:
        story.append(_p(
            'El conjunto lleva un sello de tiempo, pero CheckIt no ha podido verificar a su emisor. '
            'El detalle está en el anexo técnico.', s, 'grey',
        ))
    else:
        cubre = 'las fotos y lo que declaró el operario' if version >= 2 else 'solo las fotos'
        story.append(_p(
            f'El sello de tiempo prueba que lo que cubre ({cubre}) existía a esa hora y no ha '
            'cambiado desde entonces, no que sea cierto. El detalle está en el anexo técnico.', s, 'grey',
        ))
    return story


def _hashes_section(evidencias, s):
    story = [_p('Huellas y sellos de las fotos', s, 'h2')]
    filas = [
        [
            # El id es el que usan el paquete probatorio y los avisos del manifiesto
            [_p(f'n.º {numero}', s), _p(f'id {ev.pk}', s, 'grey')],
            _p(ev.hash_sha256 or '—', s, 'mono'),
            _p(_datetime(ev.tsa_timestamp) if ev.tsa_timestamp else 'Pendiente', s),
        ]
        for numero, ev in enumerate(evidencias, start=1) if ev.hash_sha256 or ev.tsa_timestamp
    ]
    if filas:
        story.append(_data_table(
            ('Foto', 'Huella SHA-256', 'Sello de tiempo (RFC 3161)'), filas,
            [1.8 * cm, CONTENT_W - 6.3 * cm, 4.5 * cm], s,
        ))
    else:
        story.append(_p('No hay huellas ni sellos de tiempo de fotos en esta inspección.', s))
    return story


def _signature_section(s):
    from . import pdf_signer, tsa

    cert_path = os.getenv('PDF_SIGNING_PKCS12_PATH') or os.getenv('PDF_SIGNING_CERT_PATH', 'certs/signing.crt')
    if pdf_signer.sello_tiempo_activo():
        sello = f"Solicitado a {_host(tsa.configuracion(tsa.PERFIL_MANIFIESTO)['url'])} (PAdES-B-T)"
    else:
        sello = 'No (PAdES-B-B)'
    return [
        _p('Firma digital del documento', s, 'h2'),
        _kv_table([
            ('Tipo de firma', 'PAdES / CMS (PDF con escritura incremental)'),
            ('Algoritmo', 'RSA + SHA-256'),
            ('Campo de firma', 'Firma_Pericial_CheckIt'),
            ('Certificado', escape(os.path.basename(cert_path))),
            ('Sello de tiempo', escape(sello)),
            ('Fecha de emisión', _datetime(tz_now())),
        ], s),
        Spacer(1, 6),
        _p(
            'La firma permite comprobar que este PDF no ha cambiado desde que se firmó. Se comprueba con '
            'Adobe Acrobat Reader o con cualquier validador compatible con PAdES, que indica también si '
            'lleva sello de tiempo (si la TSA no respondió al firmar, la firma se emite sin él).',
            s, 'grey',
        ),
    ]


def _report_number(inspeccion_id):
    return f'RPT-{inspeccion_id:06d}'


def build_story(inspeccion, s):
    """Contenido del acta: resumen para cualquiera, checklist, fotos y anexo técnico."""
    evidencias = list(inspeccion.evidencias.select_related('punto__estancia').order_by('pk'))
    numeros = {ev.pk: numero for numero, ev in enumerate(evidencias, start=1)}

    from .comparison import compare_with_baseline

    comparison = compare_with_baseline(inspeccion)
    s['sealed'] = _sealed_hashes(inspeccion)
    s['to_compare'] = _photos_to_compare(comparison)
    # Antes que la portada, que avisa si el archivo de alguna no coincide con su huella
    tarjetas = [f for ev in evidencias for f in _photo_card(ev, numeros[ev.pk], s)]

    # También antes que la portada, por lo mismo
    compared = _comparison_section(inspeccion, comparison, evidencias, numeros, s)
    marca = _brand_section(_client_brand(inspeccion), s)
    story = [
        *marca,
        *_summary_section(inspeccion, s, len(evidencias)),
        *_damages_section(inspeccion, s, numeros, comparison),
        *_verify_section(inspeccion, s),
    ]
    checklist = [
        *compared,
        *_seccion_checklist(inspeccion, s, numeros),
    ]
    if checklist:
        story += [PageBreak(), *checklist, CondPageBreak(PHOTO_H + 3 * cm)]
    elif evidencias:
        story.append(PageBreak())
    story.append(_p(f'Fotos ({len(evidencias)})', s, 'h2'))
    if evidencias:
        story.append(_p(
            'Solo el sello TSA prueba que cada foto existía a esa hora. La hora de captura la '
            'declara el dispositivo y nadie la certifica. Las fotos de esta acta son copias reducidas: '
            'CheckIt conserva las originales.', s, 'grey',
        ))
        story += tarjetas
    else:
        story.append(_p('No se registraron fotos en esta inspección.', s))

    story += [
        PageBreak(),
        _p('Anexo técnico', s, 'annex'),
        _p('Para quien tenga que comprobar la integridad: peritos, aseguradoras y abogados.', s, 'grey'),
        *_hashes_section(evidencias, s),
        *_seccion_manifiesto(inspeccion, s),
        *_baseline_section(inspeccion, s, comparison),
        *_signature_section(s),
    ]
    if marca:
        story.append(_p(
            'El nombre y el logotipo de quien encargó la inspección los aporta esa empresa. '
            'La firma y los sellos de tiempo los gestiona CheckIt.', s, 'grey',
        ))
    if s['missing']:
        story.append(_p(
            f'El signo {MISSING} sustituye a caracteres que este PDF no puede mostrar. CheckIt '
            'conserva el texto original.', s, 'grey',
        ))
    return story


class NumberedCanvas(Canvas):
    """Cabecera y pie. Guarda las páginas para poder decir «Página 1 de 5»."""

    def __init__(self, *args, report_number='', **kwargs):
        super().__init__(*args, **kwargs)
        self._report_number = report_number
        self._saved_pages = []

    def showPage(self):
        self._saved_pages.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._saved_pages)
        for number, page in enumerate(self._saved_pages, start=1):
            self.__dict__.update(page)
            self._draw_frame(number, total)
            super().showPage()
        stream_document(self, self._filename)
        super().save()

    def _draw_frame(self, number, total):
        x, y, size = MARGIN, PAGE_H - 1.45 * cm, 15
        self.setFillColor(BRAND)
        self.roundRect(x, y, size, size, 3.3, stroke=0, fill=1)
        self.setStrokeColor(colors.white)
        self.setLineWidth(1.7)
        self.setLineCap(1)
        self.setLineJoin(1)
        check = self.beginPath()
        check.moveTo(x + 4.2, y + 7.1)
        check.lineTo(x + 6.4, y + 4.9)
        check.lineTo(x + 10.8, y + 9.8)
        self.drawPath(check)
        self.setFillColor(INK)
        self.setFont(FONT_BOLD, 11)
        self.drawString(x + size + 5, y + 3.6, 'CheckIt')
        self.setFont(FONT, 8)
        self.setFillColor(GREY)
        self.drawString(x, 1.1 * cm, f'Acta {self._report_number}')
        self.drawRightString(PAGE_W - MARGIN, 1.1 * cm, f'Página {number} de {total}')


def generar_informe_base(inspeccion, output_path=None):
    """Genera el PDF del acta, sin firmar todavía."""
    if output_path is None:
        os.makedirs('tmp', exist_ok=True)
        output_path = f"tmp/base_reclamacion_{inspeccion.id}.pdf"

    number = _report_number(inspeccion.pk)
    styles = _styles()
    error = None
    try:
        with open(output_path, 'wb') as output:
            # El marco de SimpleDocTemplate añade 6 puntos por lado: se descuentan del margen
            doc = SimpleDocTemplate(
                output, pagesize=A4,
                leftMargin=MARGIN - 6, rightMargin=MARGIN - 6,
                topMargin=TOP_MARGIN, bottomMargin=MARGIN,
                title=f'Acta de inspección {number}', author='CheckIt', lang='es',
            )
            doc.build(
                build_story(inspeccion, styles),
                canvasmaker=lambda *args, **kwargs: NumberedCanvas(*args, report_number=number, **kwargs),
            )
    except BaseException as exc:
        Path(output_path).unlink(missing_ok=True)  # se escribe por partes: podría quedar a medias
        if not isinstance(exc, (LayoutError, ValueError)):
            raise
        error = type(exc).__name__
    finally:
        styles['spool'].close()
    # Fuera del except: esos mensajes de ReportLab citan el texto del acta, que puede llevar datos
    # personales, y la excepción original viajaría como contexto hasta los registros
    if error:
        raise RuntimeError(f'No se pudo maquetar el acta de la inspección {inspeccion.pk} ({error})')
    return output_path
