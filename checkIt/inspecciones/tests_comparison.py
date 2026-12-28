"""Comparación de una salida con su referencia, solo con lo sellado (#17)."""
import copy

from django.test import TestCase

from propiedades.models import PlantillaChecklist, Propiedad

from .models import Inspeccion, PuntoInspeccion
from .services import comparison
from .services.checklist import instanciar_checklist
from .services.manifiesto import reabrir_manifiesto
from .tests_report_design import _WithInspection


class _WithBaseline(_WithInspection):
    """self.base, la referencia; self.insp, la salida. Cada una se rellena con `_fill`."""
    ROOMS = {'Cocina': ['Encimera', 'Horno'], 'Baño': ['Mampara']}

    def setUp(self):
        super().setUp()
        self.base = self.insp
        self.insp = Inspeccion.objects.create(propiedad=self.prop, kind='CHECK_OUT', baseline=self.base)

    def _on_base(self, action, *args, **kwargs):
        target, self.insp = self.insp, self.base
        try:
            return action(*args, **kwargs)
        finally:
            self.insp = target

    def _fill(self, results=None, rooms=None, notes=None):
        """Checklist con esos resultados por punto, y una foto en cada punto marcado."""
        template = PlantillaChecklist.objects.create(owner=self.admin, nombre=f'P{self.insp.pk}', estructura={
            'estancias': [
                {'nombre': room, 'puntos': [{'texto': t} for t in texts]}
                for room, texts in (rooms or self.ROOMS).items()
            ],
        })
        instanciar_checklist(self.insp, template)
        photos = {}
        for text, result in (results or {}).items():
            point = PuntoInspeccion.objects.filter(inspeccion=self.insp, texto=text).order_by('pk').first()
            PuntoInspeccion.objects.filter(pk=point.pk).update(resultado=result, nota=(notes or {}).get(text, ''))
            photos[text] = self._photo(punto=point, descripcion=(notes or {}).get(text))
        return photos

    def _seal(self, **fields):
        self._freeze()
        Inspeccion.objects.filter(pk=self.insp.pk).update(**{'manifiesto_tsa_token': b'token', **fields})

    def _both(self, before, after, **kwargs):
        old = self._on_base(self._fill, before, **kwargs)
        self._on_base(self._seal)
        new = self._fill(after)
        self._freeze()
        return old, new

    def _compare(self):
        self.insp = Inspeccion.objects.get(pk=self.insp.pk)
        return comparison.compare_with_baseline(self.insp)


class ComparisonTest(_WithBaseline, TestCase):
    def _results(self, result):
        return [
            (p.after.room, p.after.text, p.before and p.before.result, p.after.result) for p in result.pairs
        ]

    def test_pairs_points_with_their_sealed_result_and_photos(self):
        old, new = self._both({'Encimera': 'OK', 'Horno': 'DANO'}, {'Encimera': 'DANO', 'Horno': 'DANO'})
        result = self._compare()
        self.assertIsNone(result.problem)
        self.assertEqual(result.baseline_id, self.base.pk)
        self.assertEqual(self._results(result), [
            ('Cocina', 'Encimera', 'OK', 'DANO'), ('Cocina', 'Horno', 'DANO', 'DANO'), ('Baño', 'Mampara', None, None),
        ])
        first = result.pairs[0]
        self.assertEqual(
            first.before.photos, (comparison.SealedPhoto(old['Encimera'].pk, old['Encimera'].hash_sha256),),
        )
        self.assertEqual([p.evidencia_id for p in first.after.photos], [new['Encimera'].pk])
        self.assertEqual(result.removed, ())

    def test_matching_ignores_case_accents_and_spaces(self):
        self._both({}, {}, rooms={' BANO ': ['mampara'], 'cocina': ['  Encimera', 'HORNO']})
        result = self._compare()
        self.assertTrue(all(pair.before for pair in result.pairs))
        self.assertEqual(result.removed, ())

    def test_added_and_removed_points(self):
        self._both({}, {}, rooms={'Cocina': ['Encimera', 'Nevera'], 'Salón': ['Mampara']})
        result = self._compare()
        # «Mampara» está en las dos, pero en otra estancia: no es el mismo punto
        self.assertEqual([p.after.text for p in result.pairs if p.before is None], ['Horno', 'Mampara'])
        self.assertEqual([(p.room, p.text) for p in result.removed], [('Cocina', 'Nevera'), ('Salón', 'Mampara')])

    def test_repeated_points_pair_in_order(self):
        # Las plantillas no admiten dos textos iguales, pero sí dos que solo cambian en la tilde
        rooms = {'Dormitorio': ['Cómoda', 'Comoda']}
        self._on_base(self._fill, {}, rooms=rooms)
        old = list(PuntoInspeccion.objects.filter(inspeccion=self.base).order_by('pk').values_list('pk', flat=True))
        self._on_base(self._seal)
        for texts, expected in (
            (['Comodá', 'Còmoda', 'Cömoda'], [*old, None]),  # ninguno igual: por orden
            (['Comoda', 'Cómoda'], old[::-1]),  # iguales, en otro orden: cada uno con el suyo
            (['Comodá', 'Cómoda'], old[::-1]),  # el igual se empareja antes que el parecido
            (['Cómoda'], old[:1]),  # y no se cambia por el parecido que sobra
        ):
            with self.subTest(texts):
                self.insp = Inspeccion.objects.create(propiedad=self.prop, kind='CHECK_OUT', baseline=self.base)
                self._fill({}, rooms={'Dormitorio': texts})
                self._freeze()
                result = self._compare()
                self.assertEqual([p.before and p.before.point_id for p in result.pairs], expected)

    def test_uses_what_was_sealed_even_if_the_baseline_was_reopened_and_changed(self):
        self._both({'Encimera': 'OK'}, {'Encimera': 'DANO'})
        reabrir_manifiesto(self.base.pk)
        PuntoInspeccion.objects.filter(inspeccion=self.base).update(resultado='DANO')
        self.assertEqual(self._results(self._compare())[0], ('Cocina', 'Encimera', 'OK', 'DANO'))

    def test_uses_the_sealed_check_out_and_not_the_database(self):
        self._both({'Encimera': 'OK'}, {'Encimera': 'DANO'})
        PuntoInspeccion.objects.filter(inspeccion=self.insp).update(resultado='OK')
        self.assertEqual(self._results(self._compare())[0][3], 'DANO')

    def test_never_carries_notes_nor_descriptions(self):
        self._both({'Encimera': 'DANO'}, {'Encimera': 'DANO'}, notes={'Encimera': 'Lo rompió Fulano'})
        self.assertNotIn('Fulano', repr(self._compare()))

    def test_nothing_from_another_client(self):
        self._both({'Encimera': 'OK'}, {'Encimera': 'DANO'})
        stranger = type(self.admin).objects.create_user(username='otro', password='x', role='ADMINISTRADOR')
        flat = Propiedad.objects.create(owner=stranger, nombre='Ajena', direccion='Ajena')
        Inspeccion.objects.filter(pk=self.base.pk).update(propiedad=flat)
        result = self._compare()
        self.assertEqual((result.problem, result.pairs), (comparison.NOT_AVAILABLE, ()))

    def test_deleted_baseline(self):
        self._both({'Encimera': 'OK'}, {'Encimera': 'DANO'})
        Inspeccion.objects.get(pk=self.base.pk).delete()
        self.assertEqual(self._compare().problem, comparison.NOT_AVAILABLE)

    def test_baseline_sealed_without_a_root(self):
        self._on_base(self._fill, {'Encimera': 'OK'})
        self._on_base(self._seal, manifiesto_tsa_token=None)
        self._fill({'Encimera': 'DANO'})
        self._freeze()
        self.assertEqual(self._compare().problem, comparison.NO_ROOT)

    def test_without_a_checklist_in_either(self):
        self._on_base(self._photo)
        self._on_base(self._seal)
        self._fill({'Encimera': 'DANO'})
        self._freeze()
        self.assertEqual(self._compare().problem, comparison.NO_BASELINE_CHECKLIST)

        other = Inspeccion.objects.create(propiedad=self.prop, kind='CHECK_OUT', baseline=self.base)
        self.insp = other
        self._photo()
        self._freeze()
        self.assertEqual(self._compare().problem, comparison.NO_CHECKLIST)

    def test_altered_baseline_manifest_is_not_used(self):
        self._both({'Encimera': 'DANO'}, {'Encimera': 'DANO'})
        manifest = copy.deepcopy(Inspeccion.objects.get(pk=self.base.pk).manifiesto)
        manifest['hojas'][-1]['checklist']['estancias'][0]['puntos'][0]['resultado'] = 'OK'
        Inspeccion.objects.filter(pk=self.base.pk).update(manifiesto=manifest)
        with self.assertLogs('inspecciones.services.comparison', level='ERROR') as logs:
            result = self._compare()
        self.assertEqual((result.problem, result.pairs), (comparison.UNREADABLE, ()))
        self.assertNotIn('Encimera', ' '.join(logs.output))

    def test_altered_check_out_manifest_compares_nothing(self):
        self._both({'Encimera': 'OK'}, {'Encimera': 'DANO'})
        manifest = Inspeccion.objects.get(pk=self.insp.pk).manifiesto
        manifest['hojas'][-1]['checklist']['estancias'][0]['puntos'][0]['resultado'] = 'OK'
        Inspeccion.objects.filter(pk=self.insp.pk).update(manifiesto=manifest)
        self.assertIsNone(self._compare())

    def test_older_formats(self):
        """Una referencia v2 lleva el checklist sellado y sirve; una v1 solo sella fotos."""
        from .services import merkle
        from .services.verificador_paquete import hojas_del_manifiesto

        self._on_base(self._fill, {'Encimera': 'OK'})
        self._on_base(self._seal)
        manifest = Inspeccion.objects.get(pk=self.base.pk).manifiesto
        leaves = manifest['hojas']
        v2 = {**manifest, 'version': 2, 'hojas': [h for h in leaves if h['tipo'] != 'inspeccion']}
        v1 = {**manifest, 'hojas': [
            {'evidencia': h['evidencia'], 'sha256': h['sha256']} for h in leaves if h['tipo'] == 'foto'
        ]}
        del v1['version']
        for old, problem in ((v2, None), (v1, comparison.OLD_FORMAT)):
            with self.subTest(old.get('version', 1)):
                root = merkle.raiz(hojas_del_manifiesto(old)).hex()
                Inspeccion.objects.filter(pk=self.base.pk).update(manifiesto={**old, 'raiz': root}, manifiesto_raiz=root)
                self.insp = Inspeccion.objects.create(propiedad=self.prop, kind='CHECK_OUT', baseline=self.base)
                self._fill({'Encimera': 'DANO'})
                self._freeze()
                result = self._compare()
                self.assertEqual(result.problem, problem)
                if problem is None:
                    self.assertEqual(self._results(result)[0], ('Cocina', 'Encimera', 'OK', 'DANO'))

    def test_without_a_sealed_baseline_there_is_nothing_to_compare(self):
        self.assertIsNone(self._compare())  # sin completar
        Inspeccion.objects.filter(pk=self.insp.pk).update(baseline=None)
        self.insp.refresh_from_db()
        self._fill({'Encimera': 'DANO'})
        self._freeze()
        self.assertIsNone(self._compare())
