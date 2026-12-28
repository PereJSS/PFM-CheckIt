"""La comparación con la inspección de referencia en el acta (#17)."""
import hashlib
from unittest import mock

from celery.exceptions import SoftTimeLimitExceeded
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import TestCase
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from propiedades.models import Propiedad

from .models import Evidencia, Inspeccion
from .services import comparison, pdf_generator
from .services.manifiesto import reabrir_manifiesto
from .tests_comparison import _WithBaseline
from .tests_report_design import _jpeg, _text, _walk

NOT_SEALED = 'no es el que se selló'
GONE = 'ya no está en esa inspección'
ORIGINALS = 'Las originales pertenecen a esa inspección'


class ReportComparisonTest(_WithBaseline, TestCase):
    def _report(self):
        self.story = self._story()
        return ' '.join(_text(self.story).split())

    def _compared(self):
        """Las fotos de la sección de comparación: una de 4:3 mide ahí menos que en su ficha."""
        return [f for f in _walk(self.story)
                if isinstance(f, pdf_generator.ReportPhoto) and f.drawHeight < pdf_generator.PAIR_H + 1]

    def _comparison_text(self):
        text = ' '.join(_text(self.story).split())
        return text[text.index('Comparación con el acta'):text.index(' Checklist Plantilla')]

    def _number(self):
        return f'RPT-{self.base.pk:06d}'

    def test_a_damage_shows_both_photos_and_the_previous_state(self):
        self._both({'Encimera': 'OK'}, {'Encimera': 'DANO'})
        text = self._report()
        self.assertIn(f'Comparación con el acta {self._number()}', text)
        self.assertIn(f'En el acta {self._number()}: OK', text)  # primera página
        self.assertIn(f'Antes (acta {self._number()}): OK Ahora: Daño', text)
        self.assertEqual(len(self._compared()), 2)
        self.assertIn('No dice cuándo ni quién causó un daño', text)
        self.assertIn(ORIGINALS, text)

    def test_a_damage_that_was_already_there(self):
        self._both({'Encimera': 'DANO'}, {'Encimera': 'DANO'})
        text = self._report()
        self.assertEqual(text.count('ya constaba un daño'), 2)

    def test_a_point_that_was_not_in_the_baseline(self):
        self._both({}, {'Horno': 'DANO'}, rooms={'Cocina': ['Encimera']})
        text = self._report()
        self.assertIn(f'En el acta {self._number()}: este punto no figura', text)
        self.assertIn(f'Sin fotos selladas de este punto en el acta {self._number()}', text)
        self.assertNotIn(ORIGINALS, text)
        self.assertEqual(len(self._compared()), 1)

    def test_other_changes_go_in_a_table_without_photos(self):
        self._both({'Encimera': 'DANO', 'Horno': 'OK'}, {'Encimera': 'OK', 'Horno': 'OK'})
        text = self._report()
        self.assertIn('Cocina · Encimera Ya constaba un daño OK', text)
        self.assertNotIn('Cocina · Horno OK OK', text)
        self.assertEqual(self._compared(), [])

    def test_added_and_removed_points_are_told(self):
        self._both({}, {'Horno': 'OK'}, rooms={'Cocina': ['Encimera', 'Nevera']})
        text = self._report()
        self.assertIn('Cocina · Horno Este punto no figura OK', text)
        self.assertIn('Cocina · Nevera Sin marcar Este punto ya no figura', text)

    def test_no_changes(self):
        self._both({'Encimera': 'OK'}, {'Encimera': 'OK'})
        self.assertIn('Según lo sellado, ningún punto cambió de resultado', self._report())

    def test_never_shows_the_free_text_of_the_baseline(self):
        self._both({'Encimera': 'DANO'}, {'Encimera': 'DANO'}, notes={'Encimera': 'Lo rompió Fulano'})
        self.assertNotIn('Fulano', self._report())

    def test_says_why_it_cannot_compare(self):
        self._both({'Encimera': 'OK'}, {'Encimera': 'DANO'})
        Inspeccion.objects.get(pk=self.base.pk).delete()
        text = self._report()
        self.assertIn('No se puede comparar punto por punto: esa versión', text)
        self.assertNotIn('Antes (acta', text)
        self.assertNotIn(f'En el acta {self._number()}:', text)

    def test_without_a_baseline_the_report_does_not_mention_it(self):
        Inspeccion.objects.filter(pk=self.insp.pk).update(baseline=None)
        self.insp.refresh_from_db()
        self._fill({'Encimera': 'DANO'})
        self._freeze()
        text = self._report()
        self.assertNotIn('Comparación con', text)
        self.assertNotIn('En el acta', text)

    def _replace_file(self, evidencia, content):
        name = default_storage.save('evidencias/otra.jpg', ContentFile(content))
        # También la huella de la BD: quien cambia el archivo puede cambiarla
        Evidencia.objects.filter(pk=evidencia.pk).update(
            foto=name, hash_sha256=hashlib.sha256(content).hexdigest(),
        )

    def test_a_replaced_file_is_not_shown(self):
        old, new = self._both({'Encimera': 'OK'}, {'Encimera': 'DANO'})
        for evidencia in (old['Encimera'], new['Encimera']):
            self._replace_file(evidencia, _jpeg(size=(800, 600)))
        with self.assertLogs('inspecciones.services.pdf_generator', level='ERROR'):
            text = self._report()
        self.assertEqual(self._comparison_text().count(NOT_SEALED), 2)
        self.assertEqual(self._compared(), [])
        self.assertNotIn('sello TSA', self._comparison_text())

    def _cover(self):
        text = self._report()
        return text[:text.index('Comparación con el acta')]

    def test_a_replaced_file_of_the_baseline_is_warned_on_the_first_page(self):
        old, _ = self._both({'Encimera': 'OK'}, {'Encimera': 'DANO'})
        self.assertNotIn('Atención', self._cover())
        self._replace_file(old['Encimera'], _jpeg(size=(800, 600)))
        with self.assertLogs('inspecciones.services.pdf_generator', level='ERROR'):
            self.assertIn('alguna foto del acta de referencia no es el que se selló', self._cover())

    def test_a_replaced_file_and_hash_of_this_inspection_is_warned_on_the_first_page(self):
        _, new = self._both({'Encimera': 'OK'}, {'Encimera': 'DANO'})
        self._replace_file(new['Encimera'], _jpeg(size=(800, 600)))
        with self.assertLogs('inspecciones.services.pdf_generator', level='ERROR'):
            cover = self._cover()
        self.assertIn('el archivo de alguna foto no coincide con lo sellado', cover)
        text = ' '.join(_text(self.story).split())
        self.assertIn('no coincide con su huella', text)  # la ficha
        self.assertIn(f"la huella de la evidencia {new['Encimera'].pk}", text)  # el anexo

    def test_an_altered_manifest_does_not_blame_a_genuine_photo(self):
        self._both({'Encimera': 'OK'}, {'Encimera': 'DANO'})
        manifest = Inspeccion.objects.values_list('manifiesto', flat=True).get(pk=self.insp.pk)
        next(leaf for leaf in manifest['hojas'] if leaf['tipo'] == 'foto')['sha256'] = 'a' * 64
        Inspeccion.objects.filter(pk=self.insp.pk).update(manifiesto=manifest)
        with self.assertLogs('inspecciones.services.pdf_generator', level='ERROR'):
            text = self._report()
        self.assertNotIn('no coincide con su huella', text)
        self.assertNotIn('el archivo de alguna foto', text)
        self.assertIn('lo que muestra esta acta ya no coincide con lo sellado', text)

    def test_each_photo_and_the_baseline_are_read_once(self):
        old, new = self._both({'Encimera': 'OK'}, {'Encimera': 'DANO'})
        with mock.patch.object(pdf_generator, '_leer_foto', wraps=pdf_generator._leer_foto) as read, \
                mock.patch.object(comparison, 'find_sealed_root', wraps=comparison.find_sealed_root) as find:
            self._report()
        self.assertCountEqual(
            [call.args[0].pk for call in read.call_args_list], [old['Encimera'].pk, new['Encimera'].pk],
        )
        self.assertEqual(find.call_count, 1)
        self.assertEqual(len(self._compared()), 2)

    def test_the_time_limit_stops_the_report(self):
        # Es una Exception: tragarla dejaría firmada un acta con fotos «ilegibles»
        self._both({'Encimera': 'OK'}, {'Encimera': 'DANO'})
        for target in ('django.db.models.fields.files.FieldFile.open', 'core.images.Image.open'):
            with self.subTest(target), mock.patch(target, side_effect=SoftTimeLimitExceeded()):
                with self.assertRaises(SoftTimeLimitExceeded):
                    self._report()

    def test_the_time_is_the_one_in_the_seal_and_not_the_stored_one(self):
        old, new = self._both({'Encimera': 'OK'}, {'Encimera': 'DANO'})
        Evidencia.objects.filter(pk=old['Encimera'].pk).update(
            tsa_token=b'sello', tsa_timestamp=timezone.now().replace(year=2001),
        )
        with mock.patch.object(pdf_generator, 'sealed_time', return_value='2026-12-01T09:30:00+00:00'), \
                mock.patch.object(pdf_generator, 'huella_sellada', side_effect=[old['Encimera'].hash_sha256, 'f' * 64]):
            self._report()
            text = self._comparison_text()
            self._report()
            self.assertIn('sello TSA no corresponde a esta foto', self._comparison_text())
        self.assertIn(pdf_generator._datetime(parse_datetime('2026-12-01T09:30:00+00:00')), text)
        self.assertNotIn('2001', text)
        self.assertIn('sello TSA pendiente', text)  # la de ahora, sin sello
        # Un sello que no se puede leer no impide el acta ni enseña la hora guardada
        self._report()
        self.assertIn('sello TSA ilegible', self._comparison_text())
        self.assertNotIn('2001', self._comparison_text())

    def test_a_storage_failure_is_not_told_as_a_deleted_photo(self):
        self._both({'Encimera': 'OK'}, {'Encimera': 'DANO'})
        with mock.patch.object(pdf_generator, '_leer_foto', return_value=None):
            text = self._report()
        self.assertEqual(text.count('no se pudo leer al generar este informe'), 2)
        self.assertNotIn(GONE, text)

    def test_a_photo_deleted_after_reopening_the_baseline(self):
        old, _ = self._both({'Encimera': 'OK'}, {'Encimera': 'DANO'})
        reabrir_manifiesto(self.base.pk)
        Evidencia.objects.filter(pk=old['Encimera'].pk).delete()
        text = self._report()
        self.assertIn(f'Foto sellada que {GONE}', text)
        # Ni sello pendiente, ni originales que prometer si no se enseña ninguna
        self.assertNotIn(f'Acta {self._number()} · sello TSA', text)
        self.assertNotIn(ORIGINALS, text)
        self.assertEqual(len(self._compared()), 1)

    def test_a_photo_moved_to_another_client_is_not_shown(self):
        old, _ = self._both({'Encimera': 'OK'}, {'Encimera': 'DANO'})
        stranger = type(self.admin).objects.create_user(username='otro', password='x', role='ADMINISTRADOR')
        flat = Propiedad.objects.create(owner=stranger, nombre='Ajena', direccion='Ajena')
        other = Inspeccion.objects.create(propiedad=flat)
        Evidencia.objects.filter(pk=old['Encimera'].pk).update(inspeccion=other, punto=None)
        text = self._report()
        self.assertIn(GONE, text)
        self.assertEqual(len(self._compared()), 1)

    def test_an_unreadable_photo_does_not_break_the_report(self):
        self._on_base(self._fill, {})
        point = self.base.puntos_checklist.get(texto='Encimera')
        self._on_base(self._photo, b'no es una foto', punto=point)
        self._on_base(self._seal)
        self._fill({'Encimera': 'DANO'})
        self._freeze()
        self.assertIn('Este informe no puede mostrar la foto', self._report())

    def test_limits_are_told(self):
        self._both({'Encimera': 'OK', 'Horno': 'OK'}, {'Encimera': 'DANO', 'Horno': 'DANO'})
        with mock.patch.object(pdf_generator, 'MAX_COMPARED_POINTS', 1):
            text = self._report()
        self.assertIn('Puntos con daño que no se comparan aquí: 1', text)
        self.assertEqual(len(self._compared()), 2)
        # El que no se compara con fotos sigue diciendo en la primera página cómo estaba
        self.assertEqual(text.count(f'En el acta {self._number()}: OK'), 2)

    def test_more_photos_than_the_limit_per_point(self):
        self._on_base(self._fill, {'Encimera': 'OK'})
        point = self.base.puntos_checklist.get(texto='Encimera')
        for n in range(4):
            self._on_base(self._photo, _jpeg(size=(400 + n, 300)), punto=point)
        self._on_base(self._seal)
        self._fill({'Encimera': 'DANO'})
        self._freeze()
        text = self._report()
        self.assertIn('solo se comparan 2 fotos por acta', text)
        self.assertEqual(len(self._compared()), 3)  # dos de antes y la única de ahora

    def test_it_renders_with_long_names_and_many_photos(self):
        rooms = {'Habitación con un nombre muy largo ' * 3: [f'Punto número {n} ' * 8 for n in range(6)]}
        rooms = {k.strip()[:60].strip(): [t.strip() for t in v] for k, v in rooms.items()}
        results = {t: 'DANO' for texts in rooms.values() for t in texts}
        self._on_base(self._fill, results, rooms=rooms)
        Evidencia.objects.update(tsa_timestamp=timezone.now())
        self._on_base(self._seal)
        self._fill(results, rooms=rooms)
        self._freeze()
        self.assertTrue(self._render().startswith(b'%PDF'))
