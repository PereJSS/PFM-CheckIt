"""Un JPEG progresivo puede repetir el último barrido miles de veces: pocos KB, minutos de CPU."""
import io

from django.test import SimpleTestCase
from PIL import Image

from .images import MAX_JPEG_SCANS, has_too_many_scans


def jpeg_with_repeated_scans(times, size=(64, 48)):
    out = io.BytesIO()
    Image.effect_noise(size, 50).save(out, 'JPEG', progressive=True)
    data = out.getvalue()
    start = data.rindex(b'\xff\xda')
    return data[:start] + data[start:-2] * times + data[-2:]


class JpegScansTest(SimpleTestCase):
    def test_a_normal_progressive_jpeg_is_accepted(self):
        data = jpeg_with_repeated_scans(1)
        self.assertGreater(data.count(b'\xff\xda'), 1)
        self.assertFalse(has_too_many_scans(data))

    def test_repeated_scans_are_detected_and_were_a_valid_image(self):
        data = jpeg_with_repeated_scans(MAX_JPEG_SCANS + 1)
        Image.open(io.BytesIO(data)).load()
        self.assertTrue(has_too_many_scans(data))

    def test_other_formats_are_not_counted(self):
        # En los datos de un PNG esos dos bytes salen por azar
        self.assertFalse(has_too_many_scans(b'\x89PNG' + b'\xff\xda' * 500))
