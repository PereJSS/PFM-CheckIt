"""Inspecciones de entrada y salida (ADR-008): tipo, referencia y quién puede usarla."""
from unittest.mock import patch

from django.contrib.admin.sites import site
from django.db import connection
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework import status
from rest_framework.test import APITestCase

from propiedades.models import Propiedad
from users.models import User

from .models import Inspeccion

COMPLETED = Inspeccion.Estado.COMPLETADA


class _TwoClients:
    def setUp(self):
        self.admin = User.objects.create_user(username='client_a', password='Pass1234!', role=User.Role.ADMIN)
        self.other = User.objects.create_user(username='client_b', password='Pass1234!', role=User.Role.ADMIN)
        self.operario = User.objects.create_user(
            username='worker_a', password='Pass1234!', role=User.Role.OPERARIO, administrador=self.admin,
        )
        self.flat = Propiedad.objects.create(owner=self.admin, nombre='Piso A', direccion='Calle 1')
        self.flat2 = Propiedad.objects.create(owner=self.admin, nombre='Piso A2', direccion='Calle 2')
        self.foreign_flat = Propiedad.objects.create(owner=self.other, nombre='Piso B', direccion='Calle 3')

    def _inspection(self, flat=None, done=True, **fields):
        inspection = Inspeccion.objects.create(propiedad=flat or self.flat, operario=self.operario, **fields)
        if done:
            # Con UPDATE: aquí no hace falta manifiesto ni sello
            Inspeccion.objects.filter(pk=inspection.pk).update(estado=COMPLETED)
            inspection.refresh_from_db()
        return inspection


class _Api(_TwoClients, APITestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.admin)

    def _create(self, **data):
        return self.client.post(
            '/api/v1/inspecciones/', {'propiedad': self.flat.pk, 'operario': self.operario.pk, **data}, format='json',
        )

    def _patch(self, inspection, **data):
        return self.client.patch(f'/api/v1/inspecciones/{inspection.pk}/', data, format='json')


class CreateTest(_Api):
    def test_without_kind_nothing_changes(self):
        self._inspection()
        r = self._create()
        self.assertEqual(r.status_code, status.HTTP_201_CREATED, r.data)
        self.assertEqual((r.data['kind'], r.data['baseline']), (None, None))

    def test_empty_kind_is_stored_as_null(self):
        r = self._create(kind='')
        self.assertEqual(r.status_code, status.HTTP_201_CREATED, r.data)
        self.assertIsNone(Inspeccion.objects.get(pk=r.data['id']).kind)

    def test_unknown_kind_is_rejected(self):
        self.assertEqual(self._create(kind='OTRA').status_code, status.HTTP_400_BAD_REQUEST)

    def test_check_out_gets_the_last_completed_of_the_same_flat(self):
        self._inspection()
        last = self._inspection()
        self._inspection(done=False)
        self._inspection(flat=self.flat2)
        self._inspection(flat=self.foreign_flat)
        r = self._create(kind='CHECK_OUT')
        self.assertEqual(r.status_code, status.HTTP_201_CREATED, r.data)
        self.assertEqual(r.data['baseline'], last.pk)
        self.assertEqual(Inspeccion.objects.get(pk=r.data['id']).baseline_id, last.pk)

    def test_check_out_without_previous_or_with_null_has_no_baseline(self):
        self.assertIsNone(self._create(kind='CHECK_OUT').data['baseline'])
        self._inspection()
        r = self._create(kind='CHECK_OUT', baseline=None)
        self.assertEqual(r.status_code, status.HTTP_201_CREATED, r.data)
        self.assertIsNone(r.data['baseline'])

    def test_check_in_never_gets_a_suggestion(self):
        self._inspection()
        self.assertIsNone(self._create(kind='CHECK_IN').data['baseline'])

    def test_any_kind_can_be_a_baseline(self):
        for kind in (None, 'CHECK_IN', 'CHECK_OUT'):
            with self.subTest(kind):
                base = self._inspection(kind=kind)
                r = self._create(kind='CHECK_OUT', baseline=base.pk)
                self.assertEqual((r.status_code, r.data['baseline']), (status.HTTP_201_CREATED, base.pk))

    def test_only_a_check_out_has_a_baseline(self):
        base = self._inspection()
        for kind in (None, 'CHECK_IN'):
            with self.subTest(kind):
                r = self._create(kind=kind, baseline=base.pk)
                self.assertEqual(r.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn('baseline', r.data)

    def test_missing_and_foreign_baselines_get_the_same_answer(self):
        foreign = self._inspection(flat=self.foreign_flat)
        answers = [self._create(kind='CHECK_OUT', baseline=value) for value in (foreign.pk, 999999, 'x', True)]
        self.assertEqual({r.status_code for r in answers}, {status.HTTP_400_BAD_REQUEST})
        self.assertEqual(len({r.content for r in answers}), 1, [r.content for r in answers])
        self.assertEqual(Inspeccion.objects.filter(kind='CHECK_OUT').count(), 0)

    def test_baseline_of_another_flat_or_not_completed_is_rejected(self):
        for label, base in (('other flat', self._inspection(flat=self.flat2)), ('open', self._inspection(done=False))):
            with self.subTest(label):
                self.assertEqual(
                    self._create(kind='CHECK_OUT', baseline=base.pk).status_code, status.HTTP_400_BAD_REQUEST,
                )


class UpdateTest(_Api):
    def test_open_inspection_can_change(self):
        base, target = self._inspection(), self._inspection(done=False)
        r = self._patch(target, kind='CHECK_OUT', baseline=base.pk)
        self.assertEqual((r.status_code, r.data['kind'], r.data['baseline']), (200, 'CHECK_OUT', base.pk))
        self.assertEqual(self._patch(target, baseline=None).data['baseline'], None)

    def test_baseline_must_be_earlier_and_not_itself(self):
        target = self._inspection(done=False)
        later = self._inspection()
        for base in (later, target):
            with self.subTest(base.pk):
                r = self._patch(target, kind='CHECK_OUT', baseline=base.pk)
                self.assertEqual(r.status_code, status.HTTP_400_BAD_REQUEST)

    def test_changing_kind_or_flat_requires_removing_the_baseline(self):
        base = self._inspection()
        target = self._inspection(done=False, kind='CHECK_OUT', baseline=base)
        for change in ({'kind': 'CHECK_IN'}, {'propiedad': self.flat2.pk}):
            with self.subTest(change):
                self.assertEqual(self._patch(target, **change).status_code, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(self._patch(target, **change, baseline=None).status_code, status.HTTP_200_OK)
                Inspeccion.objects.filter(pk=target.pk).update(propiedad=self.flat, kind='CHECK_OUT', baseline=base)

    def test_completed_inspection_is_locked(self):
        base, other_base = self._inspection(), self._inspection()
        target = self._inspection(kind='CHECK_OUT', baseline=base)
        for change in (
            {'kind': None}, {'kind': 'CHECK_IN', 'baseline': None}, {'baseline': None},
            {'baseline': other_base.pk}, {'propiedad': self.flat2.pk},
            # Ni reabriéndola en la misma petición
            {'estado': 'PENDIENTE', 'kind': None, 'baseline': None},
        ):
            with self.subTest(change):
                self.assertEqual(self._patch(target, **change).status_code, status.HTTP_409_CONFLICT)
        target.refresh_from_db()
        self.assertEqual(
            (target.kind, target.baseline_id, target.propiedad_id, target.estado),
            ('CHECK_OUT', base.pk, self.flat.pk, COMPLETED),
        )

    def test_sending_the_same_values_to_a_completed_one_is_fine(self):
        base = self._inspection()
        target = self._inspection(kind='CHECK_OUT', baseline=base)
        r = self._patch(target, kind='CHECK_OUT', baseline=base.pk, propiedad=self.flat.pk)
        self.assertEqual(r.status_code, status.HTTP_200_OK, r.data)

    def test_completed_while_the_change_was_on_its_way(self):
        target = self._inspection(done=False)
        from .views import InspeccionViewSet
        original = InspeccionViewSet.perform_update

        def complete_first(view, serializer):
            Inspeccion.objects.filter(pk=target.pk).update(estado=COMPLETED)
            return original(view, serializer)
        with patch.object(InspeccionViewSet, 'perform_update', complete_first):
            r = self._patch(target, kind='CHECK_IN')
        self.assertEqual(r.status_code, status.HTTP_409_CONFLICT)
        target.refresh_from_db()
        self.assertEqual((target.kind, target.estado), (None, COMPLETED))

    def _patch_meanwhile(self, target, meanwhile, **data):
        """PATCH que leyó la inspección antes de que otra petición hiciera `meanwhile`."""
        from .views import InspeccionViewSet
        original = InspeccionViewSet.perform_update

        def other_first(view, serializer):
            meanwhile()
            return original(view, serializer)
        with patch.object(InspeccionViewSet, 'perform_update', other_first):
            return self._patch(target, **data)

    def _set(self, inspection, **fields):
        return lambda: Inspeccion.objects.filter(pk=inspection.pk).update(**fields)

    def test_completing_seals_what_was_changed_meanwhile(self):
        base, target = self._inspection(), self._inspection(done=False)
        self.client.force_authenticate(self.operario)
        r = self._patch_meanwhile(target, self._set(target, kind='CHECK_OUT', baseline=base), estado=COMPLETED)
        self.assertEqual(r.status_code, status.HTTP_200_OK, r.data)
        target.refresh_from_db()
        self.assertEqual((target.kind, target.baseline_id), ('CHECK_OUT', base.pk))
        sealed = next(h for h in target.manifiesto['hojas'] if h['tipo'] == 'inspeccion')['metadatos']
        self.assertEqual((sealed['kind'], sealed['baseline']['inspeccion']), ('CHECK_OUT', base.pk))

    def test_an_unrelated_change_keeps_what_others_changed(self):
        target = self._inspection(done=False)
        second = User.objects.create_user(
            username='worker_a2', password='x', role=User.Role.OPERARIO, administrador=self.admin,
        )
        changes = {'kind': 'CHECK_IN', 'propiedad': self.flat2, 'estado': COMPLETED}
        r = self._patch_meanwhile(target, self._set(target, **changes), operario=second.pk)
        self.assertEqual(r.status_code, status.HTTP_200_OK, r.data)
        target.refresh_from_db()
        self.assertEqual({f: getattr(target, f) for f in changes}, changes)
        self.assertEqual(target.operario_id, second.pk)

    def test_two_changes_that_do_not_fit_together(self):
        base = self._inspection()
        target = self._inspection(done=False, kind='CHECK_OUT')
        r = self._patch_meanwhile(target, self._set(target, kind='CHECK_IN'), baseline=base.pk)
        self.assertEqual(r.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('baseline', r.data)
        target.refresh_from_db()
        self.assertEqual((target.kind, target.baseline_id), ('CHECK_IN', None))

    def test_reopened_meanwhile_still_checks_the_rules(self):
        foreign_kind = self._inspection(flat=self.flat2)
        target = self._inspection(kind='CHECK_OUT')
        r = self._patch_meanwhile(target, self._set(target, estado='EN_PROGRESO'), baseline=foreign_kind.pk)
        self.assertEqual(r.status_code, status.HTTP_400_BAD_REQUEST)

    def test_baseline_deleted_or_moved_meanwhile(self):
        for label in ('deleted', 'moved'):
            base = self._inspection()
            target = self._inspection(done=False, kind='CHECK_OUT')
            change = base.delete if label == 'deleted' else self._set(base, propiedad=self.flat2)
            with self.subTest(label):
                r = self._patch_meanwhile(target, change, baseline=base.pk)
                self.assertEqual(r.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn('baseline', r.data)

    def test_baseline_deleted_while_creating(self):
        from .views import InspeccionViewSet
        original = InspeccionViewSet.perform_create
        base = self._inspection()

        def delete_first(view, serializer):
            Inspeccion.objects.filter(pk=base.pk).delete()
            return original(view, serializer)
        with patch.object(InspeccionViewSet, 'perform_create', delete_first):
            r = self._create(kind='CHECK_OUT', baseline=base.pk)
        self.assertEqual(r.status_code, status.HTTP_400_BAD_REQUEST)

    def test_deleted_meanwhile_is_a_404(self):
        target = self._inspection(done=False)
        r = self._patch_meanwhile(target, Inspeccion.objects.filter(pk=target.pk).delete, kind='CHECK_IN')
        self.assertEqual(r.status_code, status.HTTP_404_NOT_FOUND)

    def test_list_counts_once_per_inspection(self):
        # En el GROUP BY, la subconsulta se repetiría por cada punto del checklist
        self._inspection()
        with CaptureQueriesContext(connection) as queries:
            self.client.get('/api/v1/inspecciones/')
        listing = next(q['sql'] for q in queries if 'ck_puntos' in q['sql'])
        self.assertNotRegex(listing.split('GROUP BY')[-1], r'cb_count|COUNT|, \d')
        self.assertEqual(listing.count('GROUP BY'), 1)

    def test_a_baseline_in_use_cannot_change_flat(self):
        base = self._inspection()
        self._inspection(done=False, kind='CHECK_OUT', baseline=base)
        Inspeccion.objects.filter(pk=base.pk).update(estado='PENDIENTE')
        self.assertEqual(self._patch(base, propiedad=self.flat2.pk).status_code, status.HTTP_409_CONFLICT)

    def test_completing_does_not_depend_on_the_baseline(self):
        base = self._inspection()
        target = self._inspection(done=False, kind='CHECK_OUT', baseline=base)
        Inspeccion.objects.filter(pk=base.pk).update(estado='PENDIENTE')
        self.client.force_authenticate(self.operario)
        self.assertEqual(self._patch(target, estado=COMPLETED).status_code, status.HTTP_200_OK)

    def test_operario_cannot_change_them(self):
        base, target = self._inspection(), self._inspection(done=False)
        self.client.force_authenticate(self.operario)
        for change in ({'kind': 'CHECK_IN'}, {'baseline': base.pk}, {'estado': COMPLETED, 'kind': 'CHECK_IN'}):
            with self.subTest(change):
                self.assertEqual(self._patch(target, **change).status_code, status.HTTP_403_FORBIDDEN)

    def test_the_other_client_gets_404(self):
        target = self._inspection(done=False)
        self.client.force_authenticate(self.other)
        self.assertEqual(self._patch(target, kind='CHECK_IN').status_code, status.HTTP_404_NOT_FOUND)


class ComparedByCountTest(_Api):
    def test_tells_how_many_check_outs_use_it(self):
        base = self._inspection()
        for _ in range(2):
            self._inspection(done=False, kind='CHECK_OUT', baseline=base)
        detail = self.client.get(f'/api/v1/inspecciones/{base.pk}/').data
        self.assertEqual(detail['compared_by_count'], 2)
        listed = {row['id']: row['compared_by_count'] for row in self.client.get('/api/v1/inspecciones/').data}
        self.assertEqual(listed[base.pk], 2)
        self.assertEqual(sum(listed.values()), 2)

    def test_deleting_the_baseline_keeps_the_check_out(self):
        base = self._inspection()
        target = self._inspection(kind='CHECK_OUT', baseline=base)
        self.assertEqual(self.client.delete(f'/api/v1/inspecciones/{base.pk}/').status_code, 204)
        target.refresh_from_db()
        self.assertEqual((target.kind, target.baseline_id), ('CHECK_OUT', None))


class AdminFormTest(_TwoClients, TestCase):
    def setUp(self):
        super().setUp()
        self.root = User.objects.create_superuser(username='root', password='Pass1234!')
        self.request = RequestFactory().get('/')
        self.request.user = self.root

    def _form(self, inspection, **data):
        form = site._registry[Inspeccion].get_form(self.request, inspection, change=True)
        return form(instance=inspection, data={
            'propiedad': inspection.propiedad_id, 'operario': self.operario.pk, 'estado': inspection.estado,
            'pdf_estado': inspection.pdf_estado, 'kind': inspection.kind or '', **data,
        })

    def test_same_rules_as_the_api(self):
        base = self._inspection(flat=self.foreign_flat)
        target = self._inspection(done=False)
        form = self._form(target, kind='CHECK_OUT', baseline=base.pk)
        self.assertFalse(form.is_valid())
        self.assertIn('otra propiedad', str(form.errors['baseline']))

    def test_valid_change_stores_null_and_not_empty(self):
        target = self._inspection(done=False)
        form = self._form(target, kind='')
        self.assertTrue(form.is_valid(), form.errors)
        self.assertIsNone(form.save(commit=False).kind)

    def test_completed_is_read_only(self):
        fields = site._registry[Inspeccion].get_readonly_fields
        self.assertLessEqual({'kind', 'baseline', 'propiedad'}, set(fields(self.request, self._inspection())))
        self.assertNotIn('kind', fields(self.request, self._inspection(done=False)))

    def test_a_baseline_in_use_cannot_change_flat(self):
        base = self._inspection()
        self._inspection(done=False, kind='CHECK_OUT', baseline=base)
        Inspeccion.objects.filter(pk=base.pk).update(estado='PENDIENTE')
        base.refresh_from_db()
        form = self._form(base, propiedad=self.flat2.pk)
        self.assertFalse(form.is_valid())
        self.assertIn('propiedad', form.errors)
