"""Marca del cliente (nombre y logotipo) que sale en sus actas."""
import base64
import io

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from PIL import Image
from rest_framework.test import APIClient

from core.tests_images import jpeg_with_repeated_scans

from .branding import MAX_LOGO_BYTES, MAX_STORED_BYTES
from .models import ClientBrand, User

URL = '/api/v1/brand/'
LOGO_URL = '/api/v1/brand/logo/'


def image_bytes(size=(300, 100), kind='PNG', mode='RGB', color='#0f766e', **options):
    out = io.BytesIO()
    Image.new(mode, size, color).save(out, kind, **options)
    return out.getvalue()


def upload(content, name='logo.png', content_type='image/png'):
    return {'logo': SimpleUploadedFile(name, content, content_type=content_type)}


class BrandApiTest(TestCase):
    def setUp(self):
        cache.clear()  # el límite de peticiones se guarda en la caché
        self.admin = User.objects.create_user('uno', password='x', role=User.Role.ADMIN)
        self.other = User.objects.create_user('dos', password='x', role=User.Role.ADMIN)
        self.client = self._client(self.admin)

    def _client(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def _put(self, content, **options):
        return self.client.put(LOGO_URL, upload(content, **options), format='multipart')

    def _stored(self):
        return Image.open(io.BytesIO(ClientBrand.objects.get(user=self.admin).logo))

    def test_without_a_brand_it_is_empty(self):
        response = self.client.get(URL)
        self.assertEqual((response.status_code, response.data), (200, {'display_name': '', 'logo': None}))

    def test_saves_the_name_and_the_logo(self):
        response = self.client.patch(URL, {'display_name': '  Casa Ejemplo '}, format='json')
        self.assertEqual((response.status_code, response.data['display_name']), (200, 'Casa Ejemplo'))
        response = self._put(image_bytes())
        self.assertEqual(response.status_code, 200)
        data = self.client.get(URL).data
        self.assertEqual(data['display_name'], 'Casa Ejemplo')
        head, encoded = data['logo'].split(',')
        self.assertEqual(head, 'data:image/png;base64')
        self.assertEqual(Image.open(io.BytesIO(base64.b64decode(encoded))).size, (300, 100))

    def test_each_client_only_sees_and_changes_its_own(self):
        self.client.patch(URL, {'display_name': 'Uno'}, format='json')
        self._put(image_bytes())
        other = self._client(self.other)
        self.assertEqual(other.get(URL).data, {'display_name': '', 'logo': None})
        other.patch(URL, {'display_name': 'Dos'}, format='json')
        other.delete(LOGO_URL)
        data = self.client.get(URL).data
        self.assertEqual(data['display_name'], 'Uno')
        self.assertIsNotNone(data['logo'])

    def test_operators_and_anonymous_users_stay_out(self):
        operator = User.objects.create_user('op', password='x', role=User.Role.OPERARIO, administrador=self.admin)
        for client, expected in ((self._client(operator), 403), (APIClient(), 401)):
            self.assertEqual(client.get(URL).status_code, expected)
            self.assertEqual(client.patch(URL, {'display_name': 'x'}, format='json').status_code, expected)
            self.assertEqual(client.put(LOGO_URL, upload(image_bytes()), format='multipart').status_code, expected)
            self.assertEqual(client.delete(LOGO_URL).status_code, expected)
        self.assertFalse(ClientBrand.objects.exists())

    def test_the_logo_can_be_removed_and_the_name_stays(self):
        self.client.patch(URL, {'display_name': 'Uno'}, format='json')
        self._put(image_bytes())
        self.assertEqual(self.client.delete(LOGO_URL).status_code, 204)
        self.assertEqual(self.client.get(URL).data, {'display_name': 'Uno', 'logo': None})
        self.assertEqual(self.client.delete(LOGO_URL).status_code, 204)

    def test_rejects_names_that_are_not_plain_short_text(self):
        for value in ('a\u202eb', 'a\nb', 'x' * 121, 5, None, ['a']):
            response = self.client.patch(URL, {'display_name': value}, format='json')
            self.assertEqual(response.status_code, 400, value)
            self.assertIn('display_name', response.data)
        self.assertFalse(ClientBrand.objects.exists())

    def test_rejects_what_is_not_a_png_or_jpeg(self):
        svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
        whole = image_bytes((600, 400), mode='RGB')
        animated = io.BytesIO()
        Image.new('RGB', (20, 20), 'red').save(
            animated, 'PNG', save_all=True, append_images=[Image.new('RGB', (20, 20), 'blue')],
        )
        cases = {
            'barridos repetidos': jpeg_with_repeated_scans(200),
            'EXIF preparado para gastar memoria': image_bytes(exif=b'Exif\x00\x00II*\x00\x08\x00\x00\x00' + bytes(70_000)),
            'svg': svg, 'gif con extensión png': image_bytes(kind='GIF'), 'webp': image_bytes(kind='WEBP'),
            'rota': whole[:len(whole) // 2], 'vacía': b'', 'animada': animated.getvalue(),
            'transparente': image_bytes(mode='RGBA', color=(0, 0, 0, 0)),
            'demasiados píxeles': image_bytes((5000, 5000), mode='1', color=1),
            'demasiado pesada': image_bytes() + b'0' * MAX_LOGO_BYTES,
        }
        for name, content in cases.items():
            with self.subTest(name):
                response = self._put(content)
                self.assertEqual(response.status_code, 400)
                self.assertIn('logo', response.data)
        self.assertEqual(self.client.put(LOGO_URL, {}, format='multipart').status_code, 400)
        self.assertEqual(self.client.put(LOGO_URL, {'logo': 'texto'}, format='multipart').status_code, 400)
        self.assertFalse(ClientBrand.objects.exists())

    def test_a_rejected_logo_keeps_the_previous_one(self):
        self._put(image_bytes())
        self._put(b'no es una imagen')
        self.assertEqual(self._stored().size, (300, 100))

    def test_the_logo_is_reencoded_small_and_without_metadata(self):
        exif = Image.Exif()
        exif[0x010E] = 'dato-privado'
        exif[0x0112] = 6
        self._put(image_bytes((2000, 1000), kind='JPEG', exif=exif), name='l.jpg', content_type='image/jpeg')
        stored = self._stored()
        self.assertEqual(stored.format, 'PNG')
        self.assertGreater(stored.height, stored.width)  # enderezado según el giro EXIF
        self.assertLessEqual(max(stored.size), 800)
        self.assertNotIn(b'dato-privado', bytes(ClientBrand.objects.get().logo))

    def test_a_16_bit_grey_logo_does_not_turn_white(self):
        out = io.BytesIO()
        Image.new('I;16', (100, 50), 20000).save(out, 'PNG')
        self.assertEqual(self._put(out.getvalue()).status_code, 200)
        self.assertEqual(self._stored().convert('RGB').getpixel((5, 5)), (78, 78, 78))

    def test_a_jpeg_with_a_second_image_inside_is_not_an_animation(self):
        # Algunos móviles los generan y Pillow los llama MPO
        out = io.BytesIO()
        image = Image.new('RGB', (100, 50), 'red')
        image.save(out, 'MPO', save_all=True, append_images=[image])
        self.assertEqual(self._put(out.getvalue(), name='l.jpg', content_type='image/jpeg').status_code, 200)

    def test_changing_or_clearing_the_name_keeps_the_logo(self):
        self._put(image_bytes())
        for body, expected in (({'display_name': 'Casa'}, 'Casa'), ({}, 'Casa'), ({'display_name': ''}, '')):
            response = self.client.patch(URL, body, format='json')
            self.assertEqual((response.status_code, response.data['display_name']), (200, expected))
            self.assertIsNotNone(response.data['logo'])

    def test_an_empty_change_creates_nothing(self):
        self.assertEqual(self.client.patch(URL, {}, format='json').status_code, 200)
        self.assertFalse(ClientBrand.objects.exists())

    def test_has_a_request_limit(self):
        from unittest.mock import patch
        from rest_framework.throttling import ScopedRateThrottle
        with patch.dict(ScopedRateThrottle.THROTTLE_RATES, {'brand': '2/min'}):
            codes = [self.client.get(URL).status_code for _ in range(3)]
        self.assertEqual(codes, [200, 200, 429])

    def test_keeps_transparency(self):
        image = Image.new('RGBA', (100, 50), (0, 0, 0, 0))
        image.paste((200, 0, 0, 255), (0, 0, 50, 50))
        out = io.BytesIO()
        image.save(out, 'PNG')
        self._put(out.getvalue())
        self.assertEqual(self._stored().convert('RGBA').getpixel((90, 10))[3], 0)

    def test_even_the_worst_logo_fits(self):
        import random
        noise = Image.frombytes('RGB', (900, 600), random.Random(1).randbytes(900 * 600 * 3))
        out = io.BytesIO()
        noise.save(out, 'PNG')
        self.assertEqual(self._put(out.getvalue()).status_code, 200)
        self.assertLessEqual(len(ClientBrand.objects.get().logo), MAX_STORED_BYTES)
