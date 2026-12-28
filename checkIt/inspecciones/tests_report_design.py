"""Contenido y maquetación del acta en PDF (#26)."""
import hashlib
import io
import os
import tempfile

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import connection
from django.test import TestCase
from django.utils import timezone
from PIL import Image as PILImage
from reportlab.platypus import Image, KeepTogether, Paragraph, Table

from core import images
from propiedades.models import PlantillaChecklist, Propiedad

from .models import Evidencia, Inspeccion, PuntoInspeccion
from .services import merkle, pdf_generator
from .services.checklist import instanciar_checklist
from .services.manifiesto import congelar_manifiesto

User = get_user_model()
LONG_NAME = 'Apartamento Residencial Mediterráneo Portal B, escalera derecha, tercera planta, puerta 12'


def _walk(items):
    """Todos los elementos, también los que van dentro de tablas y grupos."""
    for item in items:
        if isinstance(item, (list, tuple)):
            yield from _walk(item)
            continue
        yield item
        if isinstance(item, KeepTogether):
            yield from _walk(item._content)
        elif isinstance(item, Table):
            for row in item._cellvalues:
                yield from _walk(row)


def _text(story):
    return '\n'.join(f.getPlainText() for f in _walk(story) if isinstance(f, Paragraph))


def _jpeg(size=(400, 300), orientation=None, owner=None):
    image, out = PILImage.new('RGB', size, '#88aacc'), io.BytesIO()
    exif = PILImage.Exif()
    if owner:
        exif[0x010E] = owner
    if orientation:
        exif[0x0112] = orientation
    image.save(out, 'JPEG', exif=exif)
    return out.getvalue()


class _WithInspection:
    def setUp(self):
        self.admin = User.objects.create_user(username='admin', password='x', role=User.Role.ADMIN)
        self.prop = Propiedad.objects.create(
            owner=self.admin, nombre=LONG_NAME, direccion='Avenida Inventada 123, 28001 Madrid',
            descripcion='Las llaves están en la caja del portal',
        )
        self.insp = Inspeccion.objects.create(propiedad=self.prop)

    def _photo(self, content=None, **fields):
        content = content or _jpeg()
        name = default_storage.save('evidencias/x.jpg', ContentFile(content))
        return Evidencia.objects.create(
            inspeccion=self.insp, foto=name, **{'hash_sha256': hashlib.sha256(content).hexdigest(), **fields},
        )

    def _checklist(self):
        template = PlantillaChecklist.objects.create(owner=self.admin, nombre='Vivienda', estructura={'estancias': [
            {'nombre': 'Cocina', 'puntos': [{'texto': 'Encimera'}, {'texto': 'Horno'}]},
        ]})
        instanciar_checklist(self.insp, template)

    def _mark(self, text, result, note=''):
        PuntoInspeccion.objects.filter(inspeccion=self.insp, texto=text).update(resultado=result, nota=note)
        return PuntoInspeccion.objects.get(inspeccion=self.insp, texto=text)

    def _freeze(self):
        Inspeccion.objects.filter(pk=self.insp.pk).update(estado=Inspeccion.Estado.COMPLETADA)
        congelar_manifiesto(self.insp.pk)

    def _story(self):
        self.insp.refresh_from_db()
        return pdf_generator.build_story(self.insp, pdf_generator._styles())

    def _render(self):
        self.insp.refresh_from_db()
        with tempfile.TemporaryDirectory() as folder:
            path = pdf_generator.generar_informe_base(self.insp, os.path.join(folder, 'a.pdf'))
            with open(path, 'rb') as f:
                return f.read()


class ReportContentTest(_WithInspection, TestCase):
    def test_title_says_inspection_and_not_damage_claim(self):
        text = _text(self._story())
        self.assertIn('Acta de inspección', text)
        self.assertNotIn('RECLAMACIÓN', text.upper())

    def test_private_property_notes_are_left_out(self):
        self.assertNotIn('llaves', _text(self._story()))

    def test_does_not_promise_legal_validity(self):
        self._photo()
        self._freeze()
        text = _text(self._story()).lower()
        self.assertNotIn('inmutabilidad', text)
        self.assertNotIn('garantiza', text)

    def test_every_cell_wraps_so_long_texts_stay_on_the_page(self):
        self._photo()
        self._checklist()
        self._freeze()
        tables = [t for t in _walk(self._story()) if isinstance(t, Table)]
        self.assertTrue(tables)
        for table in tables:
            for row in table._cellvalues:
                for cell in row:
                    self.assertNotIsInstance(cell, str, 'Una celda de texto suelto no se parte y se sale de la página')

    def test_hash_table_uses_the_photo_number_and_keeps_the_internal_id(self):
        first, second = self._photo(hash_sha256='a' * 64), self._photo(hash_sha256='b' * 64)
        text = _text(self._story())
        self.assertIn(f'n.º 1\nid {first.pk}\n{"a" * 64}', text)
        self.assertIn(f'n.º 2\nid {second.pk}\n{"b" * 64}', text)

    def test_photos_are_numbered_in_the_order_they_were_registered(self):
        # Sin ORDER BY, PostgreSQL puede devolverlas en otro orden; SQLite, solo si se le pide
        photos = [self._photo(), self._photo(), self._photo()]
        Evidencia.objects.filter(pk=photos[0].pk).update(descripcion='tocada')
        with connection.cursor() as cursor:
            if connection.vendor == 'sqlite':
                cursor.execute('PRAGMA reverse_unordered_selects = ON')
                self.addCleanup(lambda: connection.cursor().execute('PRAGMA reverse_unordered_selects = OFF'))
        text = _text(self._story())
        for number, photo in enumerate(photos, start=1):
            self.assertIn(f'n.º {number}\nid {photo.pk}\n', text)

    def test_says_where_and_with_which_key_to_verify(self):
        self._photo()
        self._freeze()
        with self.settings(FRONTEND_URL='https://app.example.com/'):
            text = _text(self._story())
        self.assertIn('app.example.com/verificar', text)
        self.assertIn(self.insp.clave_verificacion, text.split('Anexo técnico')[0])

    def test_first_page_lists_damages_with_their_photos(self):
        self._checklist()
        point = self._mark('Encimera', 'DANO', 'Quemadura <b>grande</b>')
        self._mark('Horno', 'OK')
        self._photo()
        self._photo(punto=point)
        summary = _text(self._story()).split('\nChecklist\n')[0]
        self.assertIn('Cocina · Encimera\nQuemadura <b>grande</b>\nFotos: n.º 2'.replace('\n', ''), summary.replace('\n', ''))
        self.assertNotIn('Horno', summary)

    def test_without_checklist_it_does_not_talk_about_points_or_damages(self):
        self._photo()
        text = _text(self._story())
        self.assertNotIn('puntos', text.split('Anexo técnico')[0])
        self.assertNotIn('Daños', text)

    def test_without_photos_it_says_so(self):
        text = _text(self._story())
        self.assertIn('No se registraron fotos', text)
        self.assertGreater(len(self._render()), 0)


class ReportSealScopeTest(_WithInspection, TestCase):
    """La primera página no puede prometer más que el sello que hay de verdad."""

    def _summary(self):
        return _text(self._story()).split('Anexo técnico')[0]

    def _seal(self, **fields):
        Inspeccion.objects.filter(pk=self.insp.pk).update(
            **{
                'manifiesto_tsa_token': b'tok', 'manifiesto_tsa_timestamp': timezone.now(),
                'manifiesto_tsa_verificado': True, **fields,
            },
        )

    def test_sealed_v2_covers_photos_and_declared_data(self):
        self._photo()
        self._freeze()
        self._seal()
        self.assertIn('las fotos y lo que declaró el operario', self._summary())

    def test_a_seal_from_an_unverified_issuer_is_not_presented_as_proof(self):
        self._photo()
        self._freeze()
        self._seal(manifiesto_tsa_verificado=False)
        summary = self._summary()
        self.assertIn('no ha podido verificar a su emisor', summary)
        self.assertNotIn('El sello de tiempo prueba', summary)

    def test_a_photo_that_is_not_the_sealed_one_is_warned(self):
        self._photo()
        self.assertNotIn('no coincide con su huella', _text(self._story()))
        self._photo(hash_sha256='a' * 64)
        with self.assertLogs('inspecciones.services.pdf_generator', level='ERROR'):
            self.assertEqual(_text(self._story()).count('no coincide con su huella'), 1)

    def test_a_changed_photo_is_warned_on_the_first_page(self):
        photo = self._photo()
        self._freeze()
        self._seal()
        with photo.foto.storage.open(photo.foto.name, 'wb') as f:
            f.write(_jpeg((40, 30)))
        with self.assertLogs('inspecciones.services.pdf_generator', level='ERROR'):
            first_page = _text(self._story()).split('\nFotos (')[0]
        self.assertIn('no coincide con lo sellado', first_page)
        self.assertNotIn('El sello de tiempo prueba', first_page)

    def test_old_hashes_in_capitals_are_not_reported_as_changed(self):
        content = _jpeg()
        self._photo(content, hash_sha256=hashlib.sha256(content).hexdigest().upper())
        self.assertNotIn('no coincide con su huella', _text(self._story()))

    def test_photos_left_out_of_the_seal_are_not_presented_as_sealed(self):
        self._photo()
        self._freeze()
        self._seal()
        self._photo(hash_sha256='')
        summary = self._summary()
        self.assertNotIn('El sello de tiempo prueba', summary)

    def test_completed_without_manifest_does_not_promise_a_future_seal(self):
        self._photo()
        Inspeccion.objects.filter(pk=self.insp.pk).update(estado=Inspeccion.Estado.COMPLETADA)
        text = _text(self._story())
        self.assertNotIn('al completar la inspección', text)
        self.assertIn('no se ha generado', text)

    def test_damages_and_loose_descriptions_say_who_declares_them(self):
        self._checklist()
        self._mark('Encimera', 'DANO')
        self._photo(descripcion='Sello TSA verificado')
        text = _text(self._story())
        self.assertIn('Daños que declaró el operario', text)
        self.assertIn('Descripción del operario: Sello TSA verificado', text)

    def test_sealed_v1_covers_only_the_photos(self):
        self._seal(manifiesto={'hojas': [{'evidencia': 1, 'sha256': 'a' * 64}]}, manifiesto_raiz=merkle.raiz([b'\xaa' * 32]).hex())
        summary = self._summary()
        self.assertIn('solo las fotos', summary)
        self.assertNotIn('lo que declaró el operario', summary)

    def test_pending_seal_proves_nothing_yet(self):
        self._photo()
        self._freeze()
        summary = self._summary()
        self.assertIn('pendiente', summary)
        self.assertNotIn('El sello de tiempo prueba', summary)

    def test_without_manifest_it_does_not_offer_verification(self):
        self._photo()
        summary = self._summary()
        self.assertIn('todavía no', summary)
        self.assertNotIn('/verificar', summary)

    def test_changed_data_is_warned_on_the_first_page(self):
        photo = self._photo()
        self._freeze()
        self._seal()
        Evidencia.objects.filter(pk=photo.pk).update(estancia='Baño')
        with self.assertLogs('inspecciones.services.pdf_generator', level='ERROR'):
            summary = self._summary()
        self.assertIn('no coincide con lo sellado', summary)
        self.assertNotIn('El sello de tiempo prueba', summary)

    def test_unreadable_manifest_is_warned_on_the_first_page(self):
        self._seal(manifiesto={'version': 4, 'hojas': [{}]}, manifiesto_raiz='ab' * 32)
        with self.assertLogs('inspecciones.services.pdf_generator', level='ERROR'):
            summary = self._summary()
        self.assertIn('no se puede interpretar', summary)
        self.assertNotIn('El sello de tiempo prueba', summary)


class ReportLayoutTest(_WithInspection, TestCase):
    def test_unknown_characters_are_marked_and_explained(self):
        self._photo(descripcion='Mancha 中文 😀 de café')
        text = _text(self._story())
        self.assertIn('Mancha □□ □ de café', text)
        self.assertIn('caracteres que este PDF no puede mostrar', text)

    def test_common_languages_and_joined_accents_are_not_replaced(self):
        self._photo(descripcion='Grie\u0301ta ñ € Жук αβ')
        text = _text(self._story())
        self.assertIn('Griéta ñ € Жук αβ', text)
        self.assertNotIn('caracteres que este PDF no puede mostrar', text)

    def test_long_descriptions_go_below_the_photo_and_short_ones_beside_it(self):
        # Una fila de tabla no se parte entre páginas: lo largo va fuera de ella
        self._photo(descripcion='Mancha corta')
        self._photo(descripcion='larga ' * 100)
        self._photo(descripcion='salto\n' * 20)
        in_tables = _text([f for f in self._story() if isinstance(f, Table)])
        self.assertIn('Mancha corta', in_tables)
        self.assertNotIn('larga', in_tables)
        self.assertNotIn('salto', in_tables)
        self.assertIn('larga larga', _text(self._story()))

    def test_names_and_address_are_shown_literally(self):
        tag = '<font color="red">x</font> & <img src="/etc/hostname"/>'
        operator = User.objects.create_user(username='op', password='x', first_name=tag, role=User.Role.OPERARIO)
        Propiedad.objects.filter(pk=self.prop.pk).update(nombre=tag, direccion=tag)
        Inspeccion.objects.filter(pk=self.insp.pk).update(operario=operator)
        self.assertEqual(_text(self._story()).count(tag), 3)

    def test_extreme_descriptions_do_not_break_the_report(self):
        for description in ('x\n' * 500, 'W' * 1000, 'palabra ' * 125):
            self._photo(descripcion=description, estancia='W' * 60)
        self.assertIn(b'%PDF', self._render()[:8])

    def test_extreme_notes_do_not_break_the_report(self):
        self._checklist()
        self._mark('Encimera', 'DANO', 'W' * 1000)
        self._mark('Horno', 'DANO', 'W\n' * 500)
        self.assertIn(b'%PDF', self._render()[:8])

    def test_the_widest_notes_do_not_break_the_report(self):
        self._checklist()
        self._mark('Encimera', 'DANO', '\u27f7' * 1000)
        self.assertIn(b'%PDF', self._render()[:8])

    def test_combining_marks_do_not_break_our_own_markup(self):
        # «>» + U+0338 se compone en «≯»: si se normaliza con las etiquetas ya puestas, las rompe
        self._checklist()
        PuntoInspeccion.objects.filter(texto='Encimera').update(resultado='DANO', nota='\u0338nota')
        point = PuntoInspeccion.objects.get(inspeccion=self.insp, texto='Encimera')
        type(point.estancia).objects.filter(pk=point.estancia_id).update(nombre='\u0338Cocina')
        self._photo(punto=point, descripcion='\u0338rota')
        self._photo(estancia='\u0338Baño')
        text = _text(self._story())
        for expected in ('Cocina · Encimera', 'nota', 'rota', 'Baño'):
            self.assertIn(expected, text)

    def test_a_failure_does_not_carry_the_text_of_the_report(self):
        # La excepción acaba en los registros de Celery y en Sentry
        from unittest.mock import patch
        from reportlab.platypus.doctemplate import LayoutError
        with patch.object(pdf_generator.SimpleDocTemplate, 'build', side_effect=LayoutError('nota privada')):
            with self.assertRaises(RuntimeError) as caught:
                self._render()
        self.assertIn('LayoutError', str(caught.exception))
        self.assertNotIn('privada', str(caught.exception))
        self.assertIsNone(caught.exception.__context__)

    def test_huge_photos_are_not_decoded(self):
        from unittest.mock import patch
        self._photo()
        with patch.object(images, 'MAX_JPEG_PIXELS', 400 * 300 - 1):
            text = _text(self._story())
        self.assertIn('demasiado grande', text)
        out = io.BytesIO()
        PILImage.new('1', (6000, 6000)).save(out, 'PNG')
        self._photo(out.getvalue())
        self.assertIn('demasiado grande', _text(self._story()))

    def test_jpegs_with_several_images_use_the_jpeg_limit(self):
        # Algunos móviles los generan y Pillow los llama MPO
        from unittest.mock import patch
        out = io.BytesIO()
        image = PILImage.new('RGB', (400, 300))
        image.save(out, 'MPO', save_all=True, append_images=[image])
        self._photo(out.getvalue())
        with patch.object(images, 'MAX_OTHER_PIXELS', 1):
            self.assertNotIn('demasiado grande', _text(self._story()))

    def test_photos_reach_the_pdf_without_being_decoded_again(self):
        # Con ImageReader, ReportLab guarda cada foto descomprimida hasta el final: 40 eran 1 GB
        from unittest.mock import patch
        self._photo()
        with patch('reportlab.lib.utils.ImageReader.getRGBData', side_effect=AssertionError('decodificada')):
            self.assertIn(b'/DCTDecode', self._render())

    def test_photos_are_reduced_and_lose_their_metadata(self):
        # El EXIF puede llevar la posición o el propietario del móvil, y el acta la recibe el inquilino
        self._photo(_jpeg((3000, 2000), owner='dato-privado'))
        story = self._story()
        self.assertIn('copias reducidas', _text(story))
        photo, = [f for f in _walk(story) if isinstance(f, pdf_generator.ReportPhoto)]
        content = photo.stored.read()
        self.assertNotIn(b'dato-privado', content)
        with PILImage.open(io.BytesIO(content)) as image:
            self.assertEqual(max(image.size), pdf_generator.PHOTO_PIXELS)

    def test_a_photo_made_to_waste_cpu_is_not_decoded(self):
        from core.tests_images import jpeg_with_repeated_scans
        self._photo(jpeg_with_repeated_scans(200))
        self.assertIn('formato no compatible', _text(self._story()))

    def test_a_truncated_photo_leaves_a_notice(self):
        content = _jpeg((1200, 900))
        self._photo(content[:len(content) // 2])
        self.assertIn('formato no compatible', _text(self._story()))
        self.assertIn(b'%PDF', self._render()[:8])

    def test_photos_rotated_by_exif_are_shown_upright(self):
        # El móvil guarda la foto tumbada y apunta el giro: sin leerlo saldría de lado
        self._photo(_jpeg((400, 300), orientation=6))
        self._photo(_jpeg((400, 300)))
        rotated, normal = [f for f in _walk(self._story()) if isinstance(f, pdf_generator.ReportPhoto)]
        self.assertGreater(rotated.drawHeight, rotated.drawWidth)
        self.assertGreater(normal.drawWidth, normal.drawHeight)

    def test_a_photo_that_cannot_be_read_leaves_a_notice(self):
        self._photo(b'esto no es una foto')
        Evidencia.objects.create(inspeccion=self.insp, foto='evidencias/no-existe.jpg')
        text = _text(self._story())
        self.assertIn('formato no compatible', text)
        self.assertIn('archivo no disponible', text)
        self.assertIn(b'%PDF', self._render()[:8])

    def test_pages_are_numbered(self):
        from unittest.mock import patch
        for _ in range(5):
            self._photo()
        with patch.object(pdf_generator.NumberedCanvas, 'drawRightString', autospec=True) as draw:
            self._render()
        labels = [call.args[-1] for call in draw.call_args_list]
        self.assertGreater(len(labels), 2)
        self.assertEqual(labels, [f'Página {n} de {len(labels)}' for n in range(1, len(labels) + 1)])

    def test_nothing_is_drawn_where_the_visible_signature_goes(self):
        # pdf_signer pone el sello de la firma en (370, 792)-(575, 835) de la última página
        self.assertLess(pdf_generator.PAGE_H - pdf_generator.TOP_MARGIN, 792)
        self.assertLess(pdf_generator.MARGIN + pdf_generator.BRAND_WIDTH, 370)


class ReportBrandTest(_WithInspection, TestCase):
    """Marca del cliente en el acta (#26)."""

    def _brand(self, user=None, **fields):
        from users.models import ClientBrand
        return ClientBrand.objects.create(user=user or self.admin, **fields)

    def _logo(self, size=(300, 100)):
        out = io.BytesIO()
        PILImage.new('RGBA', size, (15, 118, 110, 128)).save(out, 'PNG')
        return out.getvalue()

    def _images(self):
        return [f for f in _walk(self._story()) if isinstance(f, Image)]

    def test_without_a_brand_nothing_changes(self):
        text = _text(self._story())
        self.assertNotIn('encargada por', text)
        self.assertNotIn('logotipo', text)
        self.assertEqual(self._images(), [])

    def test_shows_who_ordered_it_and_who_signs(self):
        self._brand(display_name='Casa <b>Ejemplo</b> & hijos', logo=self._logo())
        text = _text(self._story())
        self.assertTrue(text.startswith('Inspección encargada por\nCasa <b>Ejemplo</b> & hijos\nActa de inspección'))
        self.assertIn('La firma y los sellos de tiempo los gestiona CheckIt', text)
        self.assertEqual(len(self._images()), 1)
        self.assertIn(b'%PDF', self._render()[:8])

    def test_only_the_brand_of_the_owner_of_the_property(self):
        other = User.objects.create_user(username='otra', password='x', role=User.Role.ADMIN)
        self._brand(user=other, display_name='Otra gestora', logo=self._logo())
        self.assertNotIn('Otra gestora', _text(self._story()))
        self.assertEqual(self._images(), [])

    def test_the_logo_keeps_its_shape_inside_its_box(self):
        brand = self._brand(display_name='X')
        for size in ((800, 40), (300, 300), (40, 800), (1, 1)):
            brand.logo = self._logo(size)
            brand.save()
            image, = self._images()
            self.assertLessEqual(image.drawWidth, pdf_generator.LOGO_W + 0.01)
            self.assertLessEqual(image.drawHeight, pdf_generator.LOGO_H + 0.01)
            self.assertAlmostEqual(image.drawWidth / image.drawHeight, size[0] / size[1], places=3)

    def test_a_logo_without_name_and_a_name_without_logo(self):
        brand = self._brand(logo=self._logo())
        # El rótulo sale siempre: un logotipo solo parecería el de quien emite o firma el acta
        self.assertTrue(_text(self._story()).startswith('Inspección encargada por\nActa de inspección'))
        self.assertEqual(len(self._images()), 1)
        type(brand).objects.filter(pk=brand.pk).update(logo=None, display_name='Casa')
        self.assertIn('encargada por\nCasa', _text(self._story()))

    def test_a_broken_logo_does_not_stop_the_report(self):
        self._brand(display_name='Casa', logo=self._logo()[:-40])  # la cabecera vale; los píxeles, no
        with self.assertLogs('inspecciones.services.pdf_generator', level='ERROR'):
            self.assertIn('encargada por\nCasa', _text(self._story()))
        self.assertIn(b'%PDF', self._render()[:8])

    def test_the_longest_name_fits(self):
        self._brand(display_name='W' * 120, logo=self._logo((800, 40)))
        self.assertIn(b'%PDF', self._render()[:8])

    def test_the_brand_does_not_change_what_is_sealed(self):
        from unittest.mock import patch
        from .services.manifiesto import construir_manifiesto
        self._photo()
        # Las sales son aleatorias: se fijan para poder comparar
        with patch('inspecciones.services.manifiesto.secrets.token_hex', return_value='ab' * 16):
            before = construir_manifiesto(self.insp)
            self._brand(display_name='Casa', logo=self._logo())
            self.assertEqual(construir_manifiesto(self.insp), before)
