import io
import logging
import os
import unicodedata
from urllib.parse import urlparse
from xml.sax.saxutils import escape

from django.utils.timezone import localtime, now as tz_now
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import cm
from reportlab.platypus import (
    HRFlowable,
    Image,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from ..models import Inspeccion, caracter_prohibido_en_descripcion

logger = logging.getLogger(__name__)

# ── Paleta ──────────────────────────────────────────────────────────────────
PRIMARY = colors.HexColor('#1a3a5c')
ACCENT = colors.HexColor('#e8f0fe')
SUCCESS = colors.HexColor('#2e7d32')
DANGER = colors.HexColor('#c62828')
LIGHT_GREY = colors.HexColor('#f5f5f5')
MID_GREY = colors.HexColor('#bdbdbd')
TEXT = colors.HexColor('#212121')

PAGE_W, PAGE_H = A4
MARGIN = 2 * cm


def _styles():
    """Centraliza los estilos tipográficos usados a lo largo del informe PDF."""
    base = getSampleStyleSheet()
    return {
        'h1': ParagraphStyle('h1', parent=base['Heading1'],
                             textColor=PRIMARY, fontSize=18, spaceAfter=4),
        'h2': ParagraphStyle('h2', parent=base['Heading2'],
                             textColor=PRIMARY, fontSize=12, spaceBefore=14, spaceAfter=4),
        'label': ParagraphStyle('label', parent=base['Normal'],
                                textColor=colors.HexColor('#616161'), fontSize=8),
        'value': ParagraphStyle('value', parent=base['Normal'],
                                textColor=TEXT, fontSize=10),
        'small': ParagraphStyle('small', parent=base['Normal'],
                                fontSize=7, textColor=colors.HexColor('#757575')),
        'legal': ParagraphStyle('legal', parent=base['Normal'],
                                fontSize=7, textColor=colors.HexColor('#9e9e9e'),
                                leading=10),
        'integrity_ok': ParagraphStyle('integrity_ok', parent=base['Normal'],
                                       textColor=SUCCESS, fontSize=8, alignment=1),
        'integrity_fail': ParagraphStyle('integrity_fail', parent=base['Normal'],
                                         textColor=DANGER, fontSize=8, alignment=1),
    }


def _kv_table(rows, col_widths=None):
    """Tabla de dos columnas clave / valor."""
    col_widths = col_widths or [4 * cm, PAGE_W - 2 * MARGIN - 4 * cm]
    t = Table(rows, colWidths=col_widths)
    t.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (0, -1), ACCENT),
        ('TEXTCOLOR', (0, 0), (0, -1), PRIMARY),
        ('FONTNAME', (0, 0), (0, -1), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, -1), 9),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('ROWBACKGROUNDS', (0, 0), (-1, -1), [colors.white, LIGHT_GREY]),
        ('GRID', (0, 0), (-1, -1), 0.25, MID_GREY),
        ('TOPPADDING', (0, 0), (-1, -1), 4),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ('LEFTPADDING', (0, 0), (-1, -1), 6),
    ]))
    return t


def _leer_foto(evidencia):
    """
    La foto en memoria, leída a través del storage (S3/R2 no tiene ruta local),
    o None si no está disponible.
    """
    if not evidencia.foto:
        return None
    try:
        with evidencia.foto.open('rb') as f:
            return io.BytesIO(f.read())
    except Exception:  # nosec B110 — el informe se genera igual, con un aviso en su lugar
        return None


def _host(url):
    return urlparse(url).hostname or url or '—'


def _descripcion_para_acta(texto):
    """Descripción escapada para Paragraph, con sus saltos de línea. Quita lo que la API
    ya rechaza (dirección del texto, invisibles…) por si quedan filas de antes de la regla."""
    limpio = ''.join(c for c in (texto or '') if not caracter_prohibido_en_descripcion(c) or c == '\r')
    limpio = limpio.replace('\r\n', '\n').replace('\r', '\n').strip()
    return escape(limpio).replace('\n', '<br/>')


_PROHIBIDOS_CORTO = frozenset({'Cc', 'Cf', 'Cs', 'Zl', 'Zp'})
_RESULTADO_ACTA = {'OK': 'OK', 'DANO': 'Daño', 'NO_APLICA': 'No aplica', None: 'Sin marcar'}


def _corto_para_acta(texto):
    """Nombre de plantilla, estancia o punto: escapado y sin controles ni invisibles. La API
    ya los rechaza; esto cubre lo guardado desde el shell o antes de la regla."""
    return escape(''.join(c for c in (texto or '') if unicodedata.category(c) not in _PROHIBIDOS_CORTO))


def _nota_para_tabla(texto):
    """Nota en una celda: los saltos de línea pasan a « / ». Una fila de Table no se parte
    entre páginas y cientos de saltos harían imposible generar el acta (LayoutError)."""
    lineas = [linea.strip() for linea in (texto or '').replace('\r\n', '\n').replace('\r', '\n').split('\n')]
    return _descripcion_para_acta(' / '.join(linea for linea in lineas if linea))


def _estado_sellado(inspeccion):
    """(versión, fotos selladas, diferencias con la BD) del manifiesto congelado. Versión
    None: no hay manifiesto o no se puede interpretar, y entonces el acta no afirma nada
    sellado."""
    from .manifiesto import diferencias_con_lo_sellado, leer_manifiesto

    if not inspeccion.manifiesto_raiz:
        return None, None, []
    version, fotos = leer_manifiesto(inspeccion.manifiesto)
    if version is None:
        logger.error('Acta de la inspección %s: el manifiesto guardado no se puede interpretar', inspeccion.pk)
        return None, None, []
    diferencias = diferencias_con_lo_sellado(inspeccion) if version == 2 else []
    if diferencias:
        logger.error(
            'Acta de la inspección %s: la BD ya no coincide con lo sellado (%s)',
            inspeccion.pk, '; '.join(diferencias),
        )
    return version, fotos, diferencias


def _checklist_sellado(inspeccion):
    """Si el manifiesto congelado (v2, legible) lleva el checklist en su última hoja."""
    from .verificador_paquete import hoja_de_checklist

    version, _, _ = _estado_sellado(inspeccion)
    return version == 2 and hoja_de_checklist(inspeccion.manifiesto) is not None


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
        Paragraph('Checklist', s['h2']),
        Paragraph(
            f"Plantilla «{_corto_para_acta(datos['plantilla'])}» (versión {datos['plantilla_version']}). "
            f"{r['puntos']} puntos: {r['ok']} OK, {r['danos']} con daño, "
            f"{r['no_aplica']} no aplica, {r['sin_marcar']} sin marcar.",
            s['value'],
        ),
        Paragraph(f'{alcance} «Fotos» remite a la numeración de las evidencias.', s['small']),
    ]
    ancho = PAGE_W - 2 * MARGIN
    for estancia in datos['estancias']:
        filas = [[Paragraph(f'<b>{titulo}</b>', s['small']) for titulo in ('Punto', 'Resultado', 'Nota', 'Fotos')]]
        for punto in estancia['puntos']:
            fotos = ', '.join(f'#{numeros[e]}' for e in punto['evidencias'] if e in numeros) or '—'
            filas.append([
                Paragraph(_corto_para_acta(punto['texto']), s['small']),
                Paragraph(_RESULTADO_ACTA.get(punto['resultado'], escape(str(punto['resultado']))), s['small']),
                Paragraph(_nota_para_tabla(punto['nota']) or '—', s['small']),
                Paragraph(fotos, s['small']),
            ])
        tabla = Table(filas, colWidths=[5.5 * cm, 2.2 * cm, ancho - 10.2 * cm, 2.5 * cm], repeatRows=1)
        tabla.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), ACCENT),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, LIGHT_GREY]),
            ('GRID', (0, 0), (-1, -1), 0.25, MID_GREY),
            ('TOPPADDING', (0, 0), (-1, -1), 3),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
            ('LEFTPADDING', (0, 0), (-1, -1), 4),
        ]))
        flowables.append(Paragraph(f"<b>{_corto_para_acta(estancia['nombre'])}</b>", s['value']))
        flowables.append(tabla)
        flowables.append(Spacer(1, 0.2 * cm))
    return flowables


def _texto_evidencia(ev):
    """Estancia y descripción de una foto. Las escribe el operario: se escapan, porque
    Paragraph interpreta marcado, y se dice que las declara el operario."""
    descripcion = _descripcion_para_acta(ev.descripcion) or 'Sin descripción'
    if ev.punto_id:
        punto = ev.punto
        return (
            f'<b>Punto:</b> {_corto_para_acta(punto.estancia.nombre)} · {_corto_para_acta(punto.texto)} '
            f'(declarado por el operario) · {descripcion}'
        )
    if not ev.estancia:
        return descripcion
    return (
        f'<b>Estancia:</b> {escape(ev.estancia)} (declarada por el operario) · {descripcion}'
    )


def _horas_evidencia(ev):
    """Las tres horas de una evidencia y quién da cada una (#29): el sello prueba que la
    foto existía a esa hora; la de captura solo la declara el dispositivo."""
    def hora(fecha):
        return localtime(fecha).strftime('%d/%m/%Y %H:%M:%S %Z')

    partes = []
    if ev.capturada_en:
        partes.append(f'Capturada {hora(ev.capturada_en)} (según el dispositivo)')
    partes.append(f'Recibida {hora(ev.fecha_captura)} (servidor de CheckIt)')
    if ev.tsa_timestamp:
        partes.append(f'Sello TSA {hora(ev.tsa_timestamp)} (RFC 3161)')
    else:
        partes.append('Sello TSA pendiente')
    texto = ' · '.join(partes)
    avisos = ev.avisos_hora()
    if avisos:
        texto += f' · <b>Atención: hora del dispositivo {" y ".join(avisos)}</b>'
    return texto


def _seccion_manifiesto(inspeccion, s):
    """Raíz Merkle de la inspección y su sello de tiempo, o el motivo por el que falta."""
    flowables = [Paragraph('Manifiesto Merkle de la Inspección (RFC 6962)', s['h2'])]
    if not inspeccion.manifiesto_raiz:
        flowables.append(Paragraph(
            'Manifiesto pendiente: se genera y se sella al completar la inspección.', s['value'],
        ))
        return flowables

    # En v2 la hoja del checklist no es una evidencia: se cuentan solo las fotos
    version, num_fotos, diferencias = _estado_sellado(inspeccion)
    if inspeccion.manifiesto_tsa_token:
        ts = inspeccion.manifiesto_tsa_timestamp
        ts_str = ts.strftime('%d/%m/%Y %H:%M:%S UTC') if ts else '—'
        tipo = ('Sello de tiempo cualificado (eIDAS)' if inspeccion.manifiesto_tsa_cualificada
                else 'Sello de tiempo no cualificado')
        sello = f'{tipo} · {ts_str} · {_host(inspeccion.manifiesto_tsa_url)}'
        if not inspeccion.manifiesto_tsa_verificado:
            sello += ' · emisor no verificado contra un certificado de TSA de confianza'
    else:
        sello = 'Sello pendiente: la TSA no respondió; se reintenta automáticamente.'
    filas = [
        ['Evidencias incluidas', str(num_fotos) if version else '—'],
        ['Versión del manifiesto', str(version) if version else '—'],
    ]
    if _checklist_sellado(inspeccion):
        filas.append(['Checklist', Paragraph('Sellado en la última hoja del manifiesto', s['small'])])
    filas += [
        ['Raíz SHA-256', Paragraph(inspeccion.manifiesto_raiz, s['small'])],
        ['Sello RFC 3161', Paragraph(sello, s['small'])],
        ['Clave de verificación', Paragraph(inspeccion.clave_verificacion, s['small'])],
    ]
    flowables.append(_kv_table(filas, col_widths=[4.5 * cm, PAGE_W - 2 * MARGIN - 4.5 * cm]))
    flowables.append(Spacer(1, 0.2 * cm))
    if version is None:
        alcance = (
            '<b>El manifiesto guardado no se puede interpretar:</b> este informe no puede afirmar '
            'qué cubre el sello. Hay que revisarlo antes de usar el informe como prueba.'
        )
    elif version == 2:
        alcance = (
            'La raíz resume, en el orden en que se registraron, el hash de cada foto junto con lo que '
            'declaró el operario (estancia, descripción, punto del checklist y hora del dispositivo) '
            'y, si hay checklist, el checklist en la última hoja: cambiar, añadir o quitar una foto o '
            'cualquiera de esos datos cambia la raíz. El sello prueba que esos datos no han cambiado '
            'desde entonces, no que sean ciertos; la hora del dispositivo sigue sin estar certificada.'
        )
    else:
        alcance = (
            'La raíz resume los hashes de todas las evidencias en el orden en que se registraron: '
            'cambiar, añadir o quitar una foto cambia la raíz. En este manifiesto solo se sellan las '
            'fotos: la estancia, la descripción, la hora del dispositivo y el checklist quedan '
            'cubiertos por la firma de este informe.'
        )
    if diferencias:
        flowables.append(Paragraph(
            '<b>Atención: lo que hay ahora en CheckIt ya no coincide con lo sellado</b> '
            f'({escape("; ".join(diferencias))}). Este informe muestra los datos actuales; los '
            'sellados están en el paquete probatorio, que verificar.py comprueba.',
            s['small'],
        ))
    flowables.append(Paragraph(
        f'{alcance} Cada foto se puede comprobar por separado con su prueba de inclusión, que se '
        'obtiene con la foto y la clave de verificación: quien tenga este informe y la foto puede '
        'consultarla.',
        s['small'],
    ))
    return flowables


def generar_informe_base(inspeccion, output_path=None):
    """Genera el PDF base de la reclamación usando los campos reales del modelo."""
    if output_path is None:
        os.makedirs('tmp', exist_ok=True)
        output_path = f"tmp/base_reclamacion_{inspeccion.id}.pdf"

    s = _styles()
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4,
        leftMargin=MARGIN, rightMargin=MARGIN,
        topMargin=MARGIN, bottomMargin=MARGIN,
        title=f'Reclamación #{inspeccion.pk}',
    )
    story: list = []

    story.append(Paragraph('INFORME DE RECLAMACIÓN DE DAÑOS', s['h1']))
    story.append(Paragraph(f'CheckIt  ·  RPT-{inspeccion.pk:06d}', s['label']))
    story.append(HRFlowable(width='100%', thickness=2, color=PRIMARY, spaceAfter=10))

    story.append(Paragraph('Propiedad', s['h2']))
    story.append(_kv_table([
        ['Nombre', inspeccion.propiedad.nombre],
        ['Dirección', inspeccion.propiedad.direccion],
        ['Descripción', inspeccion.propiedad.descripcion or '—'],
    ]))
    story.append(Spacer(1, 0.4 * cm))

    story.append(Paragraph('Inspección', s['h2']))
    operario = inspeccion.operario.get_full_name() or inspeccion.operario.username if inspeccion.operario else '—'
    story.append(_kv_table([
        ['ID', f'#{inspeccion.pk}'],
        ['Estado', inspeccion.get_estado_display()],
        ['Operario', operario],
        ['Fecha', inspeccion.fecha_creacion.strftime('%d/%m/%Y %H:%M')],
    ]))
    story.append(Spacer(1, 0.4 * cm))

    evidencias = list(inspeccion.evidencias.select_related('punto__estancia'))
    story.extend(_seccion_checklist(inspeccion, s, {ev.pk: idx for idx, ev in enumerate(evidencias, start=1)}))

    story.append(Paragraph(f'Evidencias ({len(evidencias)})', s['h2']))
    if not evidencias:
        story.append(Paragraph('No se registraron evidencias en esta inspección.', s['value']))
    else:
        story.append(Paragraph(
            'Solo el sello TSA prueba que cada foto existía a esa hora. La hora de captura la '
            'declara el dispositivo y nadie la certifica.', s['small'],
        ))
        for idx, ev in enumerate(evidencias, start=1):
            story.append(Paragraph(f'<b>Evidencia #{idx}</b>', s['value']))
            story.append(Paragraph(_horas_evidencia(ev), s['small']))
            story.append(Paragraph(_texto_evidencia(ev), s['small']))

            imagen = _leer_foto(ev)
            if imagen is None:
                story.append(Paragraph('No se pudo cargar la foto en el informe (archivo no disponible).', s['small']))
            else:
                try:
                    story.append(Image(imagen, width=6 * cm, height=4.5 * cm, kind='proportional'))
                except Exception:
                    story.append(Paragraph('No se pudo cargar la foto en el informe (formato no compatible).', s['small']))

            story.append(Spacer(1, 0.4 * cm))

    # ── Integridad Criptográfica y Sello de Tiempo ───────────────────────────
    story.append(Spacer(1, 0.4 * cm))
    story.append(Paragraph('Integridad Criptográfica y Sello de Tiempo (RFC 3161)', s['h2']))

    ev_con_hash = [ev for ev in evidencias if ev.hash_sha256 or ev.tsa_timestamp]
    if ev_con_hash:
        tsa_header = [
            Paragraph('<b>#</b>', s['small']),
            Paragraph('<b>Hash SHA-256</b>', s['small']),
            Paragraph('<b>Sello TSA (RFC 3161)</b>', s['small']),
        ]
        tsa_rows = [tsa_header]
        for ev in ev_con_hash:
            ts_str = ev.tsa_timestamp.strftime('%d/%m/%Y %H:%M:%S UTC') if ev.tsa_timestamp else '—'
            tsa_rows.append([
                Paragraph(str(ev.id), s['small']),
                Paragraph(ev.hash_sha256 or '—', s['small']),
                Paragraph(ts_str, s['small']),
            ])
        available_w = PAGE_W - 2 * MARGIN
        tsa_table = Table(tsa_rows, colWidths=[1.5 * cm, available_w - 7 * cm, 5.5 * cm])
        tsa_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), PRIMARY),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, -1), 7),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, LIGHT_GREY]),
            ('GRID', (0, 0), (-1, -1), 0.25, MID_GREY),
            ('TOPPADDING', (0, 0), (-1, -1), 3),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
            ('LEFTPADDING', (0, 0), (-1, -1), 4),
        ]))
        story.append(tsa_table)
    else:
        story.append(Paragraph(
            'No se dispone de sellos de tiempo TSA para las evidencias de esta inspección.',
            s['value'],
        ))

    story.append(Spacer(1, 0.3 * cm))

    # ── Manifiesto Merkle de la inspección ───────────────────────────────────
    story.extend(_seccion_manifiesto(inspeccion, s))

    # ── Firma Digital X.509 ──────────────────────────────────────────────────
    from . import pdf_signer, tsa

    story.append(Paragraph('Firma Digital X.509 (PAdES)', s['h2']))
    cert_path = os.getenv('PDF_SIGNING_PKCS12_PATH') or os.getenv('PDF_SIGNING_CERT_PATH', 'certs/signing.crt')
    if pdf_signer.sello_tiempo_activo():
        sello_firma = f"Solicitado a {_host(tsa.configuracion(tsa.PERFIL_MANIFIESTO)['url'])} (PAdES-B-T)"
    else:
        sello_firma = 'No (PAdES-B-B)'
    firma_rows = [
        ['Tipo de firma', 'PAdES / CMS (PDF con escritura incremental)'],
        ['Algoritmo', 'RSA + SHA-256'],
        ['Campo de firma', 'Firma_Pericial_CheckIt'],
        ['Certificado', os.path.basename(cert_path)],
        ['Sello de tiempo', sello_firma],
        ['Fecha de emisión', localtime(tz_now()).strftime('%d/%m/%Y %H:%M:%S')],
    ]
    story.append(_kv_table(firma_rows, col_widths=[4.5 * cm, PAGE_W - 2 * MARGIN - 4.5 * cm]))
    story.append(Spacer(1, 0.3 * cm))
    story.append(Paragraph(
        'La firma digital X.509 integrada en este PDF garantiza su inmutabilidad legal desde el momento '
        'de la firma. Para verificarla, ábralo con Adobe Acrobat Reader o cualquier validador PDF '
        'compatible con firmas PAdES; el panel de firmas indica si lleva sello de tiempo (si la TSA '
        'no respondió al firmar, la firma se emite sin él).',
        s['small'],
    ))

    story.append(Spacer(1, 0.8 * cm))
    story.append(HRFlowable(width='100%', thickness=0.5, color=MID_GREY, spaceAfter=6))
    story.append(Paragraph(
        'Documento generado por CheckIt. Las evidencias contienen hash SHA-256 '
        'garantizando su integridad e inmutabilidad.',
        s['legal'],
    ))

    doc.build(story)
    with open(output_path, 'wb') as f:
        f.write(buffer.getvalue())
    return output_path