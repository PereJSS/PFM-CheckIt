"""Datos de un acta en PDF, en JSON: la clave de verificación impresa y si la firma es íntegra.
Uso: python read_report.py <acta.pdf>"""
import json
import logging
import re
import sys

from pyhanko.pdf_utils.reader import PdfFileReader
from pyhanko.sign.validation import validate_pdf_signature


def main(path):
    # Los certificados de prueba no tienen quien los avale, y pyHanko lo cuenta con detalle
    logging.disable(logging.CRITICAL)
    with open(path, 'rb') as f:
        reader = PdfFileReader(f)
        text = b''
        for number in range(int(reader.root['/Pages']['/Count'])):
            content = reader.find_page_for_modification(number)[0].get_object()['/Contents']
            streams = content if isinstance(content, list) else [content]
            text += b''.join(s.get_object().data for s in streams)
        # Impresas hay más huellas: la clave es la que sigue a su nombre
        keys = re.findall(rb'\(Clave de verificaci[^)]*\) Tj.*?\(([0-9a-f]{64})\) Tj', text, re.S)
        signatures = [
            {'intact': status.intact, 'valid': status.valid}
            for status in (validate_pdf_signature(s) for s in reader.embedded_regular_signatures)
        ]
    print(json.dumps({'keys': sorted({key.decode() for key in keys}), 'signatures': signatures}))


if __name__ == '__main__':
    main(sys.argv[1])
