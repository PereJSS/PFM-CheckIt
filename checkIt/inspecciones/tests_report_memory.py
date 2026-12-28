"""La memoria del acta no crece con sus fotos: la instancia tiene 512 MB para la web y Celery."""
import hashlib
import io
import os
import tempfile
import tracemalloc
from unittest import mock

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import TestCase
from PIL import Image as PILImage
from pyhanko.pdf_utils.reader import PdfFileReader

from .models import Evidencia
from .services import pdf_generator, pdf_signer
from .tests_report_design import _WithInspection


def _noise(seed):
    """Foto que no se comprime: pesa de verdad, y cada semilla da una distinta."""
    out = io.BytesIO()
    PILImage.effect_noise((900, 675), 40 + seed).convert('RGB').save(out, 'JPEG', quality=85)
    return out.getvalue()


def _peak(action):
    """Memoria máxima que pide `action`. No cuenta los píxeles de Pillow, que se sueltan foto a foto."""
    tracemalloc.start()
    try:
        action()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def _photos_in(path):
    """Los JPEG del PDF, tal como están dentro y en el orden de las páginas."""
    found = []
    with open(path, 'rb') as f:
        reader = PdfFileReader(f)
        for page in reader.root['/Pages']['/Kids']:  # ReportLab las pone todas en un nivel
            page = page.get_object()
            names = page['/Resources'].get('/XObject', {})
            for command in page['/Contents'].data.split(b'\n'):
                parts = command.split()
                for name, operator in zip(parts, parts[1:]):
                    if operator == b'Do':
                        image = names[name.decode()]
                        if '/DCTDecode' in list(image['/Filter']):
                            found.append(image.encoded_data)
    return found


class ReportMemoryTest(_WithInspection, TestCase):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def _add_photos(self, count):
        content = _noise(0)
        name = default_storage.save('evidencias/ruido.jpg', ContentFile(content))
        sha256 = hashlib.sha256(content).hexdigest()
        Evidencia.objects.bulk_create([
            Evidencia(inspeccion=self.insp, foto=name, hash_sha256=sha256) for _ in range(count)
        ])
        return len(content)

    def _generate(self, name='a.pdf'):
        path = os.path.join(self.folder, name)
        pdf_generator.generar_informe_base(self.insp, path)
        return path

    def test_building_does_not_hold_the_photos(self):
        size = self._add_photos(3)
        self._generate()  # las cachés de letras y estilos no cuentan
        few = _peak(self._generate)
        self._add_photos(12)
        many = _peak(self._generate)
        self.assertGreater(os.path.getsize(os.path.join(self.folder, 'a.pdf')), 12 * size * 0.8)
        self.assertLess(many - few, 12 * size * 0.25)

    def test_signing_does_not_hold_the_document(self):
        self._add_photos(12)
        path = self._generate()
        with mock.patch.dict(os.environ, {'PDF_FIRMA_SELLO_TIEMPO': 'false'}):
            peak = _peak(lambda: pdf_signer.firmar_pdf_reclamacion(path, os.path.join(self.folder, 'f.pdf')))
        self.assertLess(peak, os.path.getsize(path) * 0.5)

    def test_each_photo_is_in_its_place(self):
        contents = [_noise(seed) for seed in range(6)]
        for content in contents:
            self._photo(content)
        expected = []
        real = pdf_generator.load_photo

        def load(data):
            expected.append(hashlib.sha256(data).hexdigest())
            return real(data)

        with mock.patch.object(pdf_generator, 'load_photo', side_effect=load):
            path = self._generate()
        self.assertEqual(expected, [hashlib.sha256(c).hexdigest() for c in contents])
        photos = _photos_in(path)
        self.assertEqual(len(photos), 6)
        for original, photo in zip(contents, photos):
            a, b = (PILImage.open(io.BytesIO(d)).convert('L').resize((90, 67)) for d in (original, photo))
            difference = sum(abs(x - y) for x, y in zip(a.tobytes(), b.tobytes())) / (90 * 67)
            self.assertLess(difference, 4)

    def test_reports_in_a_row_do_not_mix_their_photos(self):
        self._photo(_noise(0))
        first = _photos_in(self._generate('a.pdf'))
        Evidencia.objects.all().delete()
        self._photo(_noise(50))
        second = _photos_in(self._generate('b.pdf'))
        self.assertEqual((len(first), len(second)), (1, 1))
        self.assertNotEqual(first, second)
        self.assertEqual(_photos_in(os.path.join(self.folder, 'a.pdf')), first)

    def test_photos_are_reduced_to_what_the_page_needs(self):
        out = io.BytesIO()
        PILImage.new('RGB', (2400, 1800), '#88aacc').save(out, 'JPEG')
        self._photo(out.getvalue())
        photo, = _photos_in(self._generate())
        self.assertEqual(PILImage.open(io.BytesIO(photo)).size, (900, 675))

    def test_the_photo_file_is_closed_even_if_the_report_fails(self):
        # Celery no se reinicia entre actas: cada archivo abierto seguiría ocupando disco
        self._photo(_noise(0))
        closed = []
        real = pdf_generator.PhotoSpool.close

        def close(spool):
            real(spool)
            closed.append(spool._file.closed)

        with mock.patch.object(pdf_generator.PhotoSpool, 'close', close):
            self._generate()
            with mock.patch.object(pdf_generator.NumberedCanvas, '_draw_frame', side_effect=ValueError('x')):
                with self.assertRaises(RuntimeError):
                    self._generate('b.pdf')
        self.assertEqual(closed, [True, True])

    def test_a_failed_report_leaves_nothing_behind(self):
        self._photo(_noise(0))
        before = set(os.listdir(tempfile.gettempdir()))
        with mock.patch.object(pdf_generator.NumberedCanvas, '_draw_frame', side_effect=ValueError('x')):
            with self.assertRaises(RuntimeError):
                self._generate()
        self.assertEqual(os.listdir(self.folder), [])
        left = {n for n in set(os.listdir(tempfile.gettempdir())) - before if n.startswith('foto-')}
        self.assertEqual(left, set())
