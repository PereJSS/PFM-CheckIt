"""Un JPEG progresivo puede repetir el último barrido miles de veces: pocos KB, minutos de CPU."""
import io
import time

from django.test import SimpleTestCase
from PIL import Image

from .images import MAX_JPEG_SCANS, is_unsafe_jpeg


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
        self.assertFalse(is_unsafe_jpeg(data))

    def test_repeated_scans_are_detected_and_were_a_valid_image(self):
        data = jpeg_with_repeated_scans(MAX_JPEG_SCANS + 1)
        Image.open(io.BytesIO(data)).load()
        self.assertTrue(is_unsafe_jpeg(data))

    def test_other_formats_are_not_counted(self):
        # En los datos de un PNG esos dos bytes salen por azar
        self.assertFalse(is_unsafe_jpeg(b'\x89PNG' + b'\xff\xda' * 500))

    def test_a_run_of_ff_costs_little(self):
        # Con 40 KB tardaba 8 s sin soltar el intérprete: la web entera esperaba
        data = b'\xff\xd8' + b'\xff' * 40_000 + b'\x00'
        start = time.process_time()
        self.assertFalse(is_unsafe_jpeg(data))
        self.assertLess(time.process_time() - start, 1)

    def test_a_marker_is_found_after_any_padding(self):
        for padding in (0, 1, 7):
            data = b'\xff\xd8' + b'\xff' * padding + b'\xff\xda\x00\x02' * (MAX_JPEG_SCANS + 1)
            self.assertTrue(is_unsafe_jpeg(data), padding)
