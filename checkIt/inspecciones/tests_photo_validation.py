"""La foto se comprueba al subirla: una rota o imposible de mostrar se rechaza cuando el
operario aún puede repetirla, no al generar el acta."""
import hashlib
from io import BytesIO
from unittest.mock import patch
from zlib import crc32

from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image
from rest_framework import status

from core import images
from .models import Evidencia, Inspeccion
from .tests_checklist_api import BaseChecklistApi


def encoded(format, size=(120, 90), **options):
    out = BytesIO()
    Image.effect_noise(size, 60).convert('RGB').save(out, format, **options)
    return out.getvalue()


def heic(major=b'heic', compatible=(b'mif1', b'heic')):
    brands = b''.join(compatible)
    return (16 + len(brands)).to_bytes(4, 'big') + b'ftyp' + major + bytes(4) + brands + b'\x00\x00\x00\x08mdat'


def jpeg_with_app1(*payloads):
    data = encoded('JPEG')
    segments = b''.join(b'\xff\xe1' + (len(p) + 2).to_bytes(2, 'big') + p for p in payloads)
    return data[:2] + segments + data[2:]


def png_with_chunk(kind, content, before=b'IEND'):
    data = encoded('PNG')
    at = data.index(before) - 4
    chunk = len(content).to_bytes(4, 'big') + kind + content + crc32(kind + content).to_bytes(4, 'big')
    return data[:at] + chunk + data[at:]


class PhotoValidationTest(BaseChecklistApi):
    def _upload(self, data, content_type='image/jpeg', name='foto.jpg'):
        self.client.force_authenticate(user=self.op)
        with patch('inspecciones.views.solicitar_sello_tiempo', return_value=None) as self.tsa:
            return self.client.post(
                f'/api/v1/inspecciones/{self.insp.pk}/evidencias/',
                {'foto': SimpleUploadedFile(name, data, content_type=content_type)}, format='multipart',
            )

    def _assert_rejected(self, response, text):
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn(text, response.data['error'])
        self.assertFalse(Evidencia.objects.exists())
        self.tsa.assert_not_called()

    def _assert_stored_intact(self, response, data):
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        evidence = Evidencia.objects.get()
        with evidence.foto.open('rb') as stored:
            self.assertEqual(stored.read(), data)
        self.assertEqual(evidence.hash_sha256, hashlib.sha256(data).hexdigest())

    def test_valid_photos_are_stored_untouched(self):
        exif = Image.Exif()
        exif[0x0112] = 6
        cases = {
            'jpeg': (encoded('JPEG', exif=exif), 'image/jpeg'),
            'progressive': (encoded('JPEG', progressive=True), 'image/jpeg'),
            'mpo': (encoded('MPO', save_all=True, append_images=[Image.new('RGB', (120, 90))]), 'image/jpeg'),
            'png': (encoded('PNG'), 'image/png'),
            'webp': (encoded('WEBP'), 'image/webp'),
        }
        for name, (data, content_type) in cases.items():
            with self.subTest(name):
                Evidencia.objects.all().delete()
                self._assert_stored_intact(self._upload(data, content_type), data)

    def test_heic_is_still_accepted(self):
        for content_type in ('image/heic', 'image/heif'):
            with self.subTest(content_type):
                Evidencia.objects.all().delete()
                self._assert_stored_intact(self._upload(heic(), content_type), heic())

    def test_files_that_are_not_an_allowed_photo_are_rejected(self):
        cases = {
            'text': b'no es una foto',
            'pdf': b'%PDF-1.7 falso',
            'gif': encoded('GIF'),
            'video': heic(b'isom', (b'isom', b'mp42')),
            'avif': heic(b'avif', (b'mif1', b'avif')),
        }
        for name, data in cases.items():
            for content_type in ('image/jpeg', 'image/heic'):
                with self.subTest(name, content_type=content_type):
                    self._assert_rejected(self._upload(data, content_type), 'no es una foto')

    def test_a_photo_with_another_extension_is_stored_with_its_real_one(self):
        # El navegador deduce el tipo de la extensión: un PNG llamado .jpg llega como JPEG
        cases = {
            'png as jpeg': (encoded('PNG'), 'image/jpeg', '.png'),
            'jpeg as png': (encoded('JPEG'), 'image/png', '.jpg'),
            'webp as jpeg': (encoded('WEBP'), 'image/jpeg', '.webp'),
            'heic as jpeg': (heic(), 'image/jpeg', '.heic'),
            'jpeg as heic': (encoded('JPEG'), 'image/heic', '.jpg'),
            'heif': (heic(), 'image/heif', '.heif'),
        }
        for name, (data, content_type, extension) in cases.items():
            with self.subTest(name):
                Evidencia.objects.all().delete()
                self._assert_stored_intact(self._upload(data, content_type), data)
                self.assertTrue(Evidencia.objects.get().foto.name.endswith(extension))

    def test_broken_photos_are_rejected(self):
        for format in ('JPEG', 'PNG', 'WEBP'):
            data = encoded(format)
            with self.subTest(format):
                response = self._upload(data[:len(data) // 2], f'image/{format.lower()}')
                self._assert_rejected(response, 'dañada')

    def test_empty_file_is_rejected(self):
        response = self._upload(b'')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Evidencia.objects.exists())

    def test_too_many_pixels_are_rejected_without_decoding(self):
        for constant, format in (('MAX_JPEG_PIXELS', 'JPEG'), ('MAX_OTHER_PIXELS', 'PNG')):
            data = encoded(format)
            with self.subTest(format), patch.object(images, constant, 120 * 90 - 1), \
                    patch('PIL.ImageFile.ImageFile.load') as load:
                self._assert_rejected(self._upload(data, f'image/{format.lower()}'), 'demasiados píxeles')
                load.assert_not_called()

    def test_photo_at_the_pixel_limit_is_accepted(self):
        data = encoded('JPEG')
        with patch.object(images, 'MAX_JPEG_PIXELS', 120 * 90):
            self._assert_stored_intact(self._upload(data), data)

    def test_decompression_bomb_is_rejected_as_too_large(self):
        data = encoded('PNG')
        with patch('PIL.Image.MAX_IMAGE_PIXELS', 100):
            self._assert_rejected(self._upload(data, 'image/png'), 'demasiados píxeles')

    def test_repeated_scans_are_rejected(self):
        data = encoded('JPEG', progressive=True)
        start = data.rindex(b'\xff\xda')
        self._assert_rejected(self._upload(data[:-2] + data[start:-2] * 200 + data[-2:]), 'dañada')

    def test_resend_of_a_photo_already_stored_is_not_rejected(self):
        # Guardada antes de que existiera la comprobación: un 400 haría que el móvil la diese por perdida
        data = b'foto antigua'
        evidence = Evidencia.objects.create(
            inspeccion=self.insp, foto='evidencias/x.jpg', hash_sha256=hashlib.sha256(data).hexdigest(),
            descripcion='',
        )
        response = self._upload(data)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['id'], evidence.pk)

    def test_completed_inspection_still_answers_409(self):
        Inspeccion.objects.filter(pk=self.insp.pk).update(estado=Inspeccion.Estado.COMPLETADA)
        self.assertEqual(self._upload(b'rota').status_code, status.HTTP_409_CONFLICT)

    def test_a_video_after_the_jpeg_does_not_count_as_scans(self):
        # Foto en movimiento: en los datos del vídeo, FF DA sale por azar
        data = encoded('JPEG') + b'\xff\xda\x00\x02' * 500
        self._assert_stored_intact(self._upload(data), data)

    def test_oversized_exif_is_rejected_before_reading_it(self):
        # Muchas etiquetas que apuntan al mismo bloque: 7 MB de archivo ocupaban 800 MB
        big = b'II*\x00\x08\x00\x00\x00\x00\x00' + bytes(images.MAX_EXIF_BYTES)
        half = b'Exif\x00\x00' + big[:40_000]
        text = b'Raw profile type exif\x00' + b'\nexif\n  70000\n' + big.hex().encode()
        cases = {
            'jpeg': (jpeg_with_app1(half, half), 'image/jpeg'),
            'jpeg hidden behind a marker without length': (
                encoded('JPEG')[:2] + b'\xff\xf0' + jpeg_with_app1(half, half)[2:], 'image/jpeg'),
            # Pillow no se para en un fin de imagen anterior a los datos
            'jpeg hidden behind an end of image': (
                encoded('JPEG')[:2] + b'\xff\xd9' + jpeg_with_app1(half, half)[2:], 'image/jpeg'),
            'png': (png_with_chunk(b'eXIf', big, before=b'IDAT'), 'image/png'),
            'png after the pixels': (png_with_chunk(b'eXIf', big), 'image/png'),
            'png as text': (png_with_chunk(b'tEXt', text), 'image/png'),
            'webp': (encoded('WEBP', exif=big), 'image/webp'),
        }
        for name, (data, content_type) in cases.items():
            with self.subTest(name), patch('PIL.Image.Exif.load', side_effect=AssertionError('leído')) as load:
                self._assert_rejected(self._upload(data, content_type), 'dañada')
                load.assert_not_called()

    def test_normal_exif_and_xmp_are_accepted(self):
        data = jpeg_with_app1(b'Exif\x00\x00II*\x00\x08\x00\x00\x00' + bytes(60_000), *[b'http://ns.adobe.com/' + bytes(60_000)] * 3)
        self._assert_stored_intact(self._upload(data), data)

    def test_photos_that_need_too_much_memory_are_rejected(self):
        # Un progresivo guarda todos sus coeficientes: `draft` no lo evita
        size, pixels = (4800, 2400), 4800 * 2400
        baseline = encoded('JPEG', size, quality=30)
        progressive = encoded('JPEG', size, quality=30, progressive=True, subsampling=0)
        rgba = BytesIO()
        Image.new('RGBA', (120, 90)).save(rgba, 'PNG')
        with patch.object(images, 'MAX_DECODE_BYTES', pixels * 5):
            self._assert_rejected(self._upload(progressive), 'demasiados píxeles')
            self._assert_stored_intact(self._upload(baseline), baseline)
        Evidencia.objects.all().delete()
        with patch.object(images, 'MAX_DECODE_BYTES', 120 * 90 * 6):
            self._assert_rejected(self._upload(rgba.getvalue(), 'image/png'), 'demasiados píxeles')
