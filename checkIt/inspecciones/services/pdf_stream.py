"""
Un PDF de ReportLab con muchas fotos, sin tenerlas en memoria.

ReportLab guarda el documento entero hasta cerrarlo, y las fotos varias veces: 300 pesadas pedían
más de 600 MB, y la instancia tiene 512 para la web y Celery. Aquí las fotos esperan en un archivo
temporal y el documento se escribe en su destino objeto a objeto.

Depende del interior de ReportLab (`PDFDocument.format`, `PDFFile` y `PDFImageXObject`), que está
fijado en requirements.txt. Todo lo que lo toca está en este módulo; si una versión nueva lo
cambia, fallan los tests de tests_report_memory.py.
"""
import tempfile
from types import FunctionType, MethodType

from reportlab.pdfbase import pdfdoc


class PhotoSpool:
    """Archivo temporal sin nombre: desaparece al cerrarse, también si el proceso muere."""

    def __init__(self):
        self._file = None

    def add(self, data):
        if self._file is None:
            self._file = tempfile.TemporaryFile()
        offset = self._file.seek(0, 2)
        self._file.write(data)
        return StoredPhoto(self, offset, len(data))

    def read(self, offset, length):
        self._file.seek(offset)
        return self._file.read(length)

    def close(self):
        if self._file is not None:
            self._file.close()


class StoredPhoto:
    """Un JPEG guardado en un PhotoSpool."""

    def __init__(self, spool, offset, length):
        self._spool, self.offset, self._length = spool, offset, length

    def read(self):
        return self._spool.read(self.offset, self._length)


def draw_jpeg(canvas, stored, width, height):
    """Dibuja el JPEG sin decodificarlo ni dejar sus bytes en el documento: se leen al escribirlo."""
    # ReportLab solo copia un JPEG tal cual desde un archivo .jpg, y lo reconoce por su ruta: con
    # la posición dentro, dos fotos nunca comparten nombre aunque el sistema repita el resto
    with tempfile.NamedTemporaryFile(prefix=f'foto-{stored.offset}-', suffix='.jpg') as f:
        f.write(stored.read())
        f.flush()
        canvas.drawImage(f.name, 0, 0, width, height)
    document = canvas._doc
    image = document.idToObject[document.getXObjectName(canvas._formsinuse[-1])]
    # En binario: ReportLab lo escribe como texto y ocupa un 25 % más
    image._filters = ('DCTDecode',)
    image.streamContent = None

    def write(document):
        image.streamContent = stored.read()
        try:
            return type(image).format(image, document)
        finally:
            image.streamContent = None

    image.format = write


class _StreamedFile(pdfdoc.PDFFile):
    """El PDFFile de ReportLab junta los trozos en una lista; este los escribe según llegan."""

    def __init__(self, output, version):
        super().__init__(version)
        output.writelines(self.strings)  # la cabecera, que ya escribe el constructor
        self.strings = []
        self.write = output.write

    def format(self, document):
        return b''  # ya está todo en su sitio


def stream_document(canvas, output):
    """Que `canvas.save()` escriba en `output` (un archivo binario abierto) sin montar antes el PDF."""
    document = canvas._doc
    # `PDFDocument.format` crea su PDFFile por el nombre del módulo. Una copia de la función con
    # ese nombre cambiado afecta solo a este documento, no a otros del mismo proceso
    original = pdfdoc.PDFDocument.format
    names = {**vars(pdfdoc), 'PDFFile': lambda version: _StreamedFile(output, version)}
    document.format = MethodType(FunctionType(original.__code__, names, original.__name__), document)
