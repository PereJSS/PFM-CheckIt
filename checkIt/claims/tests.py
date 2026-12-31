"""Reclamaciones de daños (ADR-009): quién las ve, qué se puede cambiar y cuándo, y los archivos."""
import datetime
import io
import threading
import time
from unittest.mock import patch

from django.core.cache import cache
from django.core.files.storage import default_storage, storages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, connection
from django.test import SimpleTestCase, TransactionTestCase, skipUnlessDBFeature
from django.test.utils import CaptureQueriesContext
from PIL import Image
from rest_framework.test import APIClient, APITestCase

from inspecciones.models import Inspeccion, PuntoInspeccion
from inspecciones.services.manifiesto import reabrir_manifiesto
from inspecciones.tests_comparison import _WithBaseline
from propiedades.models import Propiedad
from users.models import User

from .deadlines import deadlines, local_today
from .models import Claim, ClaimDocument, ClaimItem, FileDeletion
from .tasks import delete_dropped_files

URL = '/api/v1/claims/'
PDF = b'%PDF-1.7\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n'
SECRET = 'Lo rompió Marta Gil'


def _image(fmt='JPEG'):
    out = io.BytesIO()
    Image.new('RGB', (40, 30), 'red').save(out, fmt)
    return out.getvalue()


class DeadlinesTest(SimpleTestCase):
    def _dates(self, *checkout):
        found = deadlines(datetime.date(*checkout), today=datetime.date(2028, 1, 1))
        return found['request']['date'].isoformat(), found['evidence']['date'].isoformat()

    def test_change_of_month_year_and_leap_day(self):
        self.assertEqual(self._dates(2026, 12, 20), ('2027-01-03', '2027-01-19'))
        self.assertEqual(self._dates(2028, 2, 15), ('2028-02-29', '2028-03-16'))
        self.assertEqual(self._dates(2027, 2, 15), ('2027-03-01', '2027-03-17'))

    def test_last_day_and_overdue(self):
        checkout = datetime.date(2027, 3, 1)
        for today, expected in ((15, (0, 16)), (16, (-1, 15)), (1, (14, 30))):
            found = deadlines(checkout, today=datetime.date(2027, 3, today))
            self.assertEqual((found['request']['days_left'], found['evidence']['days_left']), expected)

    def test_without_checkout_date_there_are_none(self):
        self.assertIsNone(deadlines(None))

    def test_today_is_the_day_in_spain(self):
        late = datetime.datetime(2027, 6, 30, 22, 30, tzinfo=datetime.timezone.utc)
        with patch('django.utils.timezone.now', return_value=late):
            self.assertEqual(local_today(), datetime.date(2027, 7, 1))


class _WithDamage(_WithBaseline):
    """Una salida sellada con dos daños; otro cliente y un operario propio."""

    def setUp(self):
        super().setUp()
        cache.clear()
        self.other = User.objects.create_user(username='other', password='x', role=User.Role.ADMIN)
        self.operator = User.objects.create_user(
            username='operator', password='x', role=User.Role.OPERARIO, administrador=self.admin)
        self._fill({'Encimera': 'DANO', 'Horno': 'DANO', 'Mampara': 'OK'}, notes={'Encimera': SECRET})
        self._seal()
        self.insp.refresh_from_db()
        self.point = {p.texto: p.pk for p in PuntoInspeccion.objects.filter(inspeccion=self.insp)}
        self.client.force_authenticate(user=self.admin)
        # Sin worker: la tarea corre al encolarla
        run = patch('claims.tasks.delete_dropped_files.apply_async', side_effect=lambda **_: delete_dropped_files())
        run.start()
        self.addCleanup(run.stop)

    def _open(self, **data):
        return self.client.post(URL, {'inspeccion': self.insp.pk, **data}, format='json')

    def _claim(self):
        response = self._open(guest_checkout_date='2026-12-01')
        self.assertEqual(response.status_code, 201, response.content)
        return response.data['id']

    def _add(self, claim, point='Encimera', **data):
        return self.client.post(f'{URL}{claim}/items/', {
            'point_id': self.point[point], 'kind': 'BREAKAGE', 'cause': 'Golpe', 'cost_basis': 'REPAIR',
            'cost': '120.50', **data,
        }, format='json')

    def _attach(self, claim, item, content=PDF, name='factura.pdf', content_type='application/pdf', kind='INVOICE'):
        return self.client.post(
            f'{URL}{claim}/items/{item}/documents/',
            {'file': SimpleUploadedFile(name, content, content_type=content_type), 'kind': kind}, format='multipart',
        )

    def _ready(self):
        """Una reclamación lista para emitir: (id, id del daño, id del documento)."""
        claim = self._claim()
        item = self._add(claim).data['id']
        document = self._attach(claim, item)
        self.assertEqual(document.status_code, 201, document.content)
        return claim, item, document.data['id']

    def _post(self, claim, action):
        return self.client.post(f'{URL}{claim}/{action}/')

    def _get(self, claim):
        return self.client.get(f'{URL}{claim}/')

    def _delete(self, path):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.delete(f'{URL}{path}')


class AccessTest(_WithDamage, APITestCase):
    def _routes(self, claim, item, document):
        yield 'get', f'{claim}/'
        yield 'patch', f'{claim}/'
        yield 'get', f'{claim}/damages/'
        yield 'post', f'{claim}/issue/'
        yield 'post', f'{claim}/correct/'
        yield 'post', f'{claim}/items/'
        yield 'patch', f'{claim}/items/{item}/'
        yield 'post', f'{claim}/items/{item}/documents/'
        yield 'get', f'{claim}/documents/{document}/'
        yield 'delete', f'{claim}/documents/{document}/'
        yield 'delete', f'{claim}/items/{item}/'
        yield 'delete', f'{claim}/'

    def _each(self, user, ids):
        self.client.force_authenticate(user=user)
        for method, path in self._routes(*ids):
            fmt = 'multipart' if path.endswith('documents/') and method == 'post' else 'json'
            kwargs = {} if method == 'get' else {'format': fmt}
            yield method, path, getattr(self.client, method)(URL + path, **kwargs)

    def test_another_client_gets_the_same_404_as_for_what_does_not_exist(self):
        ids = self._ready()
        missing = {(m, i): r for i, (m, _, r) in enumerate(self._each(self.other, (999999, 999999, 999999)))}
        for i, (method, path, response) in enumerate(self._each(self.other, ids)):
            with self.subTest(method=method, path=path):
                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.content, missing[method, i].content)
        self.assertEqual(self.client.get(URL).data, [])
        self.assertTrue(ClaimDocument.objects.filter(pk=ids[2]).exists())

    def test_another_client_cannot_open_one_nor_learn_that_the_inspection_exists(self):
        self.client.force_authenticate(user=self.other)
        foreign = self._open()
        missing = self.client.post(URL, {'inspeccion': 999999}, format='json')
        self.assertEqual((foreign.status_code, missing.status_code), (400, 400))
        self.assertEqual(foreign.content.replace(str(self.insp.pk).encode(), b'999999'), missing.content)

    def test_an_operator_gets_a_403(self):
        ids = self._ready()
        for method, path, response in self._each(self.operator, ids):
            with self.subTest(method=method, path=path):
                self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.get(URL).status_code, 403)

    def test_without_a_session_it_is_a_401(self):
        ids = self._ready()
        for method, path, response in self._each(None, ids):
            with self.subTest(method=method, path=path):
                self.assertEqual(response.status_code, 401)

    def test_items_and_documents_of_another_claim_are_a_404(self):
        claim, item, document = self._ready()
        self._post(claim, 'issue')
        draft = self._post(claim, 'correct').data['id']
        self.assertEqual(self.client.patch(f'{URL}{draft}/items/{item}/', {}, format='json').status_code, 404)
        self.assertEqual(self._attach(draft, item).status_code, 404)
        self.assertEqual(self.client.get(f'{URL}{draft}/documents/{document}/').status_code, 404)
        self.assertEqual(self._delete(f'{draft}/documents/{document}/').status_code, 404)

    def test_the_list_brings_the_total_without_items_nor_manifests(self):
        claim = self._claim()
        self._add(claim)
        self._add(claim, 'Horno', cost='0.50')
        with CaptureQueriesContext(connection) as queries:
            row, = self.client.get(URL).data
        self.assertEqual((row['total'], row['root_is_current']), ('121.00', True))
        self.assertNotIn('items', row)
        self.assertFalse([q for q in queries if '"manifiesto"' in q['sql']])

    def test_the_list_filters_by_inspection(self):
        claim = self._claim()
        self.assertEqual([c['id'] for c in self.client.get(URL, {'inspeccion': self.insp.pk}).data], [claim])
        self.assertEqual(self.client.get(URL, {'inspeccion': self.base.pk}).data, [])
        for bad in ('x', '-1', '٣', '9' * 30):
            self.assertEqual(self.client.get(URL, {'inspeccion': bad}).status_code, 400, bad)


class OpenTest(_WithDamage, APITestCase):
    def test_a_completed_check_out_with_damages(self):
        response = self._open(guest_checkout_date='2026-12-01')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['root'], self.insp.manifiesto_raiz)
        self.assertEqual((response.data['version'], response.data['status']), (1, 'DRAFT'))
        self.assertTrue(response.data['root_is_current'])
        self.assertEqual(response.data['deadlines']['request']['date'], datetime.date(2026, 12, 15))
        self.assertEqual(response.data['total'], '0.00')

    def test_only_the_sealed_damages_are_offered_without_their_notes(self):
        claim = self._claim()
        # Lo que cambie en la base de datos después del sello no cuenta
        PuntoInspeccion.objects.filter(pk=self.point['Mampara']).update(resultado='DANO')
        response = self.client.get(f'{URL}{claim}/damages/')
        self.assertEqual([(d['text'], d['photos']) for d in response.data], [('Encimera', 1), ('Horno', 1)])
        self.assertNotIn(SECRET.encode(), response.content)

    def test_what_cannot_be_claimed(self):
        rows = Inspeccion.objects.filter(pk=self.insp.pk)
        for name, fields in {
            'abierta': {'estado': 'EN_PROGRESO'}, 'sin sellar': {'manifiesto_raiz': None},
            'entrada': {'kind': 'CHECK_IN'}, 'sin tipo': {'kind': None},
            'manifiesto que no da la raíz': {'manifiesto_raiz': 'a' * 64},
        }.items():
            with self.subTest(name):
                before = rows.values(*fields).get()
                rows.update(**fields)
                self.assertEqual(self._open().status_code, 409)
                rows.update(**before)
        self.assertFalse(Claim.objects.exists())

    def test_without_checklist_there_is_nothing_to_claim(self):
        self.insp = Inspeccion.objects.create(propiedad=self.prop, kind='CHECK_OUT')
        self._photo()
        self._seal()
        response = self._open()
        self.assertEqual(response.status_code, 409)
        self.assertIn('ningún daño', response.json()['error'])

    def test_one_draft_per_inspection(self):
        self._claim()
        self.assertEqual(self._open().status_code, 409)

    def test_checkout_date_cannot_be_in_the_future(self):
        tomorrow = local_today() + datetime.timedelta(days=1)
        for date in (tomorrow.isoformat(), '1899-12-31', '2026-02-30', 'ayer'):
            self.assertEqual(self._open(guest_checkout_date=date).status_code, 400, date)
        self.assertEqual(self._open(guest_checkout_date=local_today().isoformat()).status_code, 201)

    def test_patch_only_changes_the_checkout_date(self):
        claim = self._claim()
        response = self.client.patch(f'{URL}{claim}/', {
            'guest_checkout_date': '2026-12-02', 'inspeccion': self.base.pk, 'status': 'ISSUED', 'version': 9,
        }, format='json')
        self.assertEqual(response.status_code, 200)
        row = Claim.objects.get()
        self.assertEqual((row.inspeccion_id, row.status, row.version), (self.insp.pk, 'DRAFT', 1))
        self.assertEqual(row.guest_checkout_date, datetime.date(2026, 12, 2))


class ItemsTest(_WithDamage, APITestCase):
    def test_copies_the_sealed_text_and_adds_up(self):
        claim = self._claim()
        response = self._add(claim, room='Otra', text='Otro')
        self.assertEqual(response.status_code, 201)
        self.assertEqual((response.data['room'], response.data['text']), ('Cocina', 'Encimera'))
        self._add(claim, 'Horno', cost='0.10')
        self._add(claim, 'Horno', cost='0.20')
        self.assertEqual(self._get(claim).data['total'], '120.80')

    def test_only_a_sealed_damage_of_this_inspection(self):
        claim = self._claim()
        PuntoInspeccion.objects.filter(pk=self.point['Mampara']).update(resultado='DANO')
        self.assertEqual(self._add(claim, 'Mampara').status_code, 400)
        self.assertEqual(self._add(claim, point_id=999999).status_code, 400)
        item = self._add(claim).data['id']
        url = f'{URL}{claim}/items/{item}/'
        self.assertEqual(self.client.patch(url, {'point_id': 999999}, format='json').status_code, 400)
        response = self.client.patch(url, {'point_id': self.point['Horno']}, format='json')
        self.assertEqual(response.data['text'], 'Horno')

    def test_invalid_data(self):
        claim = self._claim()
        for data in (
            {'cost': '-1'}, {'cost': '0'}, {'cost': '1.005'}, {'cost': '99999999.00'}, {'cost': 'NaN'},
            {'kind': 'x'}, {'cost_basis': 'x'}, {'purchase_date': '2999-01-01'}, {'object_name': 'a\u202eb'},
            {'object_name': 'x' * 201}, {'cause': 'a\u202eb'}, {'cause': 'x' * 1001},
        ):
            with self.subTest(data):
                self.assertEqual(self._add(claim, **data).status_code, 400)
        self.assertFalse(ClaimItem.objects.exists())

    def test_the_maximum(self):
        claim = self._claim()
        with patch('claims.views.MAX_ITEMS', 1):
            self.assertEqual(self._add(claim).status_code, 201)
            self.assertEqual(self._add(claim, 'Horno').status_code, 409)

    def test_deleting_one_deletes_its_files(self):
        claim, item, document = self._ready()
        name = ClaimDocument.objects.get().file.name
        self.assertEqual(self._delete(f'{claim}/items/{item}/').status_code, 204)
        self.assertFalse(default_storage.exists(name))


class DocumentsTest(_WithDamage, APITestCase):
    def setUp(self):
        super().setUp()
        self.claim = self._claim()
        self.item = self._add(self.claim).data['id']

    def _send(self, *args, **kwargs):
        return self._attach(self.claim, self.item, *args, **kwargs)

    def test_is_downloaded_as_an_attachment_with_the_same_bytes(self):
        for content, name, extension in ((PDF, 'a.pdf', 'pdf'), (_image(), 'b.png', 'jpg'), (_image('PNG'), 'c', 'png')):
            with self.subTest(name):
                document = self._send(content, name).data
                self.assertTrue(document['filename'].endswith('.' + extension))
                response = self.client.get(f"{URL}{self.claim}/documents/{document['id']}/")
                self.assertEqual(b''.join(response.streaming_content), content)
                self.assertTrue(response['Content-Disposition'].startswith('attachment;'))
                self.assertEqual(response['Content-Type'], 'application/octet-stream')
                self.assertEqual(response['X-Content-Type-Options'], 'nosniff')
                self.assertEqual(response['Cache-Control'], 'private, no-store')

    def test_the_server_chooses_the_stored_name(self):
        document = self._send(name='../../evidencias/1/x.pdf').data
        self.assertEqual(document['filename'], 'x.pdf')
        row = ClaimDocument.objects.get()
        self.assertRegex(row.file.name, rf'^claims/{self.insp.pk}/[0-9a-f]{{32}}\.pdf$')
        self.assertNotIn(row.file.name.encode(), self._get(self.claim).content)

    def test_the_visible_name_cannot_disguise_the_file(self):
        for name, clean in (('factura\u202efdp.exe', 'facturafdp.pdf'), ('.pdf', 'pdf.pdf'), ('a.html', 'a.pdf'),
                            ('C:\\fotos\\b.pdf', 'b.pdf'), ('x' * 200 + '.pdf', 'x' * 116 + '.pdf')):
            with self.subTest(name), patch('claims.views.MAX_DOCUMENTS', 99):
                self.assertEqual(self._send(name=name).data['filename'], clean)

    def test_what_is_not_a_pdf_or_a_photo_is_refused(self):
        for name, content in {
            'html': b'<html><script>alert(1)</script></html>', 'html con PDF dentro': b'<html>' + PDF,
            'ejecutable': b'MZ\x90\x00' + b'\x00' * 100, 'PDF cortado': PDF[:20], 'webp': _image('WEBP'),
            'JPG cortado': _image()[:60], 'svg': b'<svg xmlns="http://www.w3.org/2000/svg"/>',
        }.items():
            with self.subTest(name):
                self.assertEqual(self._send(content).status_code, 400)
        self.assertFalse(ClaimDocument.objects.exists())

    def test_too_big(self):
        with patch('claims.files.MAX_DOCUMENT_BYTES', len(PDF)):
            self.assertEqual(self._send().status_code, 201)
            self.assertEqual(self._send(PDF + b'\n').status_code, 400)

    def test_five_per_damage(self):
        for _ in range(5):
            self.assertEqual(self._send().status_code, 201)
        self.assertEqual(self._send().status_code, 409)
        other = self._add(self.claim, 'Horno').data['id']
        self.assertEqual(self._attach(self.claim, other).status_code, 201)

    def _during_upload(self, action):
        storage, names = storages['default'], []
        original = storage.save

        def save(name, content, **kwargs):
            self.savepoints = len(connection.savepoint_ids)
            names.append(original(name, content, **kwargs))
            action()
            return names[-1]

        with patch.object(storage, 'save', side_effect=save):
            return self._send, names, patch.object(storage, 'save', side_effect=save)

    def test_the_upload_does_not_hold_the_claim_and_leaves_nothing_if_refused(self):
        before = len(connection.savepoint_ids)
        send, names, during = self._during_upload(lambda: Claim.objects.update(status='ISSUED'))
        with during:
            self.assertEqual(send().status_code, 409)
        self.assertEqual(self.savepoints, before)
        delete_dropped_files()
        self.assertFalse(default_storage.exists(names[0]))
        self.assertFalse(ClaimDocument.objects.exists())

    def test_the_file_is_kept_if_the_database_fails_when_saving(self):
        send, names, during = self._during_upload(lambda: None)
        with during, patch.object(ClaimDocument, 'save', side_effect=DatabaseError), \
                self.assertRaises(DatabaseError), self.assertLogs('claims.views', level='WARNING') as logs:
            send()
        self.assertTrue(default_storage.exists(names[0]))
        self.assertIn(names[0], logs.output[0])

    def test_storage_down_is_a_503(self):
        document = self._send().data['id']
        storage = storages['default']
        for method in ('save', 'open'):
            with self.subTest(method), patch.object(storage, method, side_effect=OSError(SECRET)), \
                    patch('inspecciones.services.almacen.avisar') as notify, self.assertLogs(level='ERROR') as logs:
                response = self._send() if method == 'save' else self.client.get(f'{URL}{self.claim}/documents/{document}/')
                self.assertEqual(response.status_code, 503)
                notify.assert_called_once()
                self.assertNotIn(SECRET, ''.join(logs.output))
        self.assertEqual(ClaimDocument.objects.count(), 1)

    def test_a_missing_file_is_a_404(self):
        document = self._send().data['id']
        default_storage.delete(ClaimDocument.objects.get().file.name)
        self.assertEqual(self.client.get(f'{URL}{self.claim}/documents/{document}/').status_code, 404)

    def test_the_name_and_the_amounts_are_never_logged(self):
        with self.assertLogs(level='DEBUG') as logs:
            import logging
            logging.getLogger('claims').debug('inicio')
            self._send(name=f'{SECRET}.pdf')
            self.client.patch(f'{URL}{self.claim}/items/{self.item}/', {'cause': SECRET, 'cost': '777.77'}, format='json')
            self._post(self.claim, 'issue')
        written = ''.join(logs.output)
        self.assertNotIn('Marta', written)
        self.assertNotIn('777', written)


class IssueTest(_WithDamage, APITestCase):
    def test_once_issued_nothing_can_be_edited(self):
        claim, item, document = self._ready()
        response = self._post(claim, 'issue')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.data['status'], 'ISSUED')
        self.assertIsNotNone(response.data['issued_at'])
        for name, again in {
            'emitir': self._post(claim, 'issue'),
            'día': self.client.patch(f'{URL}{claim}/', {'guest_checkout_date': '2026-11-01'}, format='json'),
            'añadir': self._add(claim, 'Horno'),
            'cambiar': self.client.patch(f'{URL}{claim}/items/{item}/', {'cost': '1.00'}, format='json'),
            'quitar': self._delete(f'{claim}/items/{item}/'),
            'adjuntar': self._attach(claim, item),
        }.items():
            with self.subTest(name):
                self.assertEqual(again.status_code, 409)
        self.assertEqual(self._get(claim).data, response.data)

    def test_what_is_missing(self):
        claim = self._claim()
        self.assertEqual(self._post(claim, 'issue').status_code, 409)  # sin daños
        item = self._add(claim).data['id']
        for field, empty in (('cause', ''), ('cost', None), ('cost_basis', '')):
            url = f'{URL}{claim}/items/{item}/'
            before = self.client.patch(url, {}, format='json').data[field]
            self.assertEqual(self.client.patch(url, {field: empty}, format='json').status_code, 200)
            self.assertEqual(self._post(claim, 'issue').status_code, 409, field)
            self.client.patch(url, {field: before}, format='json')
        Claim.objects.update(guest_checkout_date=None)
        self.assertEqual(self._post(claim, 'issue').status_code, 409)
        Claim.objects.update(guest_checkout_date='2026-12-01')
        Inspeccion.objects.filter(pk=self.insp.pk).update(manifiesto_tsa_token=None)
        self.assertEqual(self._post(claim, 'issue').status_code, 409)
        Inspeccion.objects.filter(pk=self.insp.pk).update(manifiesto_tsa_token=b't')
        self.assertEqual(self._post(claim, 'issue').status_code, 200)

    def test_correcting_creates_another_version_and_keeps_the_first(self):
        claim, _, document = self._ready()
        self.assertEqual(self._post(claim, 'correct').status_code, 409)  # aún en borrador
        issued = self._post(claim, 'issue').data
        response = self._post(claim, 'correct')
        self.assertEqual(response.status_code, 201)
        draft = response.data
        self.assertEqual((draft['version'], draft['status'], draft['total']), (2, 'DRAFT', '120.50'))
        self.assertEqual(draft['items'][0]['documents'][0]['sha256'], issued['items'][0]['documents'][0]['sha256'])
        self.assertEqual(self._post(claim, 'correct').status_code, 409)  # ya hay un borrador
        self.client.patch(f"{URL}{draft['id']}/items/{draft['items'][0]['id']}/", {'cost': '9.00'}, format='json')
        self.assertEqual(self._get(claim).data, issued)

        self.assertEqual(draft['items'][0]['documents'][0]['created_at'], issued['items'][0]['documents'][0]['created_at'])

        # El archivo es de las dos: se va con la última
        name = ClaimDocument.objects.get(pk=document).file.name
        self._delete(f"{draft['id']}/")
        self.assertTrue(default_storage.exists(name))
        self._delete(f'{claim}/')
        self.assertFalse(default_storage.exists(name))
        self.assertFalse(Claim.objects.exists())

    def test_erasing_an_invoice_of_an_issued_one_keeps_only_its_hash(self):
        claim, _, document = self._ready()
        self._post(claim, 'issue')
        name = ClaimDocument.objects.get().file.name
        self.assertEqual(self._delete(f'{claim}/documents/{document}/').status_code, 204)
        self.assertFalse(default_storage.exists(name))
        row = self._get(claim).data['items'][0]['documents'][0]
        self.assertEqual(row['filename'], '')
        self.assertEqual(len(row['sha256']), 64)
        self.assertIsNotNone(row['erased_at'])
        self.assertEqual(self.client.get(f'{URL}{claim}/documents/{document}/').status_code, 404)
        self.assertEqual(self._delete(f'{claim}/documents/{document}/').status_code, 404)
        self.assertEqual(self._post(claim, 'correct').data['items'][0]['documents'], [])

    def test_erasing_an_invoice_erases_it_from_every_version(self):
        for erase_from_draft in (False, True):
            with self.subTest(erase_from_draft=erase_from_draft):
                claim, _, document = self._ready()
                self._post(claim, 'issue')
                draft = self._post(claim, 'correct').data
                name = ClaimDocument.objects.get(pk=document).file.name
                copy = draft['items'][0]['documents'][0]['id']
                path = f"{draft['id']}/documents/{copy}/" if erase_from_draft else f'{claim}/documents/{document}/'
                self.assertEqual(self._delete(path).status_code, 204)
                self.assertFalse(default_storage.exists(name))
                self.assertIsNotNone(self._get(claim).data['items'][0]['documents'][0]['erased_at'])
                self.assertEqual(self._get(draft['id']).data['items'][0]['documents'], [])
                self._delete(f"{draft['id']}/")
                self._delete(f'{claim}/')

    def test_with_the_storage_down_the_file_is_deleted_later(self):
        claim, _, document = self._ready()
        name = ClaimDocument.objects.get().file.name
        with patch.object(storages['default'], 'delete', side_effect=OSError(SECRET)), \
                patch('claims.tasks.avisar') as notify, self.assertLogs('claims.tasks', level='ERROR') as logs:
            self.assertEqual(self._delete(f'{claim}/documents/{document}/').status_code, 204)
        notify.assert_called_once()
        self.assertNotIn(SECRET, logs.output[0])
        self.assertTrue(default_storage.exists(name))
        delete_dropped_files()
        self.assertFalse(default_storage.exists(name))
        self.assertFalse(FileDeletion.objects.exists())

    def test_without_the_broker_the_deletion_stays_pending(self):
        claim, _, document = self._ready()
        with patch('claims.tasks.delete_dropped_files.apply_async', side_effect=ConnectionError), \
                self.assertLogs('claims.files', level='WARNING'):
            self.assertEqual(self._delete(f'{claim}/documents/{document}/').status_code, 204)
        self.assertEqual(FileDeletion.objects.count(), 1)

    def test_a_deleted_version_does_not_free_its_number(self):
        claim, *_ = self._ready()
        self._post(claim, 'issue')
        second = self._post(claim, 'correct').data['id']
        self._delete(f'{second}/')
        self.assertEqual(self._post(claim, 'correct').data['version'], 3)

    def test_the_maximum_of_versions(self):
        claim, *_ = self._ready()
        self._post(claim, 'issue')
        with patch('claims.views.MAX_CLAIMS', 1):
            self.assertEqual(self._post(claim, 'correct').status_code, 409)
        self.assertEqual(self._post(claim, 'correct').status_code, 201)

    def test_a_draft_of_another_seal_cannot_be_issued(self):
        claim, *_ = self._ready()
        reabrir_manifiesto(self.insp.pk)
        self._seal()
        self.assertEqual(self._post(claim, 'issue').status_code, 409)

    def test_in_a_draft_the_document_disappears(self):
        claim, _, document = self._ready()
        self._delete(f'{claim}/documents/{document}/')
        self.assertFalse(ClaimDocument.objects.exists())

    def test_a_reopened_inspection_stops_the_claim(self):
        claim, item, _ = self._ready()
        reabrir_manifiesto(self.insp.pk)
        self.assertFalse(self._get(claim).data['root_is_current'])
        self.assertEqual(self._post(claim, 'issue').status_code, 409)
        self.assertEqual(self._add(claim, 'Horno').status_code, 409)
        self.assertEqual(self.client.get(f'{URL}{claim}/damages/').status_code, 409)
        self.assertEqual(self._delete(f'{claim}/').status_code, 204)

    def test_after_completing_it_again_an_issued_one_cannot_be_corrected_but_another_can_be_opened(self):
        claim, *_ = self._ready()
        self._post(claim, 'issue')
        reabrir_manifiesto(self.insp.pk)
        self._seal()
        self.assertEqual(self._post(claim, 'correct').status_code, 409)
        response = self._open()
        self.assertEqual((response.status_code, response.data['version']), (201, 2))


class DeletingTheInspectionTest(_WithDamage, APITestCase):
    def test_is_a_409_until_its_claims_are_deleted(self):
        claim = self._claim()
        inspection, flat = f'/api/v1/inspecciones/{self.insp.pk}/', f'/api/v1/propiedades/{self.prop.pk}/'
        for url in (inspection, flat):
            response = self.client.delete(url)
            self.assertEqual(response.status_code, 409)
            self.assertIn('reclamaciones', response.json()['error'])
        self.assertTrue(Propiedad.objects.filter(pk=self.prop.pk).exists())
        self._delete(f'{claim}/')
        self.assertEqual(self.client.delete(inspection).status_code, 204)
        self.assertEqual(self.client.delete(flat).status_code, 204)


@skipUnlessDBFeature('has_select_for_update')
class DeletingWhileOpeningTest(_WithDamage, TransactionTestCase):
    """Solo en PostgreSQL: con SQLite no hay bloqueos de fila."""
    client_class = APIClient

    def test_the_deletion_waits_and_is_a_409(self):
        for path in (f'inspecciones/{self.insp.pk}', f'propiedades/{self.prop.pk}'):
            with self.subTest(path):
                Claim.objects.all().delete()
                codes = []

                def delete():
                    client = APIClient()
                    client.force_authenticate(user=self.admin)
                    try:
                        codes.append(client.delete(f'/api/v1/{path}/').status_code)
                    finally:
                        connection.close()

                thread = threading.Thread(target=delete)
                original = Claim.objects.create

                def create(**kwargs):
                    claim = original(**kwargs)
                    thread.start()
                    time.sleep(1)  # que llegue a esperar el bloqueo
                    return claim

                with patch.object(Claim.objects, 'create', side_effect=create):
                    self.assertEqual(self._open().status_code, 201)
                thread.join(10)
                self.assertEqual(codes, [409])
