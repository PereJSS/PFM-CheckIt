"""La foto se sube al almacén antes de bloquear la inspección: con R2 lento, la fila no queda
retenida y completar o subir otras fotos no espera."""
import datetime
from unittest.mock import patch

from botocore.exceptions import EndpointConnectionError
from django.core.files.storage import default_storage, storages
from django.db import DatabaseError, connection
from django.test import override_settings

from .models import Evidencia, Inspeccion
from .tests_checklist_api import BaseChecklistApi

UNREACHABLE = EndpointConnectionError(endpoint_url='https://r2.example.com/evidencias/1/x.jpg')


class UploadOutsideLockTest(BaseChecklistApi):
    def setUp(self):
        super().setUp()
        self.storage = storages['default']
        self.saved = []

    def _upload(self, during=None, **data):
        """Sube una foto y ejecuta `during` justo después de que llegue al almacén."""
        original = self.storage.save

        def save(name, content, **kwargs):
            # Dentro de un TestCase, cada atomic() de la vista abre un savepoint
            self.savepoints = len(connection.savepoint_ids)
            stored = original(name, content, **kwargs)
            self.saved.append(stored)
            if during:
                during()
            return stored

        with patch.object(self.storage, 'save', side_effect=save):
            return self._foto(**data)

    def _complete(self):
        Inspeccion.objects.filter(pk=self.insp.pk).update(estado=Inspeccion.Estado.COMPLETADA)

    def test_the_photo_is_uploaded_before_locking_the_inspection(self):
        before = len(connection.savepoint_ids)
        response = self._upload()
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.savepoints, before)
        self.assertEqual(len(self.saved), 1)
        evidence = Evidencia.objects.get()
        self.assertEqual(evidence.foto.name, self.saved[0])
        self.assertRegex(evidence.foto.name, rf'^evidencias/{self.insp.pk}/[0-9a-f]{{32}}\.jpg$')
        self.assertTrue(default_storage.exists(self.saved[0]))

    def test_the_timestamp_is_saved_with_the_photo(self):
        moment = datetime.datetime(2026, 12, 31, 12, tzinfo=datetime.timezone.utc)
        with patch('inspecciones.views.solicitar_sello_tiempo', return_value={'token': b'tst', 'timestamp': moment}):
            self.assertTrue(self._upload().data['tsa_applied'])
        evidence = Evidencia.objects.get()
        self.assertEqual((bytes(evidence.tsa_token), evidence.tsa_timestamp), (b'tst', moment))

    def test_a_photo_refused_after_uploading_does_not_stay_in_storage(self):
        before, original = len(connection.savepoint_ids), self.storage.delete
        savepoints = []

        def delete(name):
            savepoints.append(len(connection.savepoint_ids))
            original(name)

        with patch.object(self.storage, 'delete', side_effect=delete):
            response = self._upload(during=self._complete)
        self.assertEqual(response.status_code, 409)
        # Borrarla tampoco retiene la fila
        self.assertEqual(savepoints, [before])
        self.assertEqual(Evidencia.objects.count(), 0)
        self.assertFalse(default_storage.exists(self.saved[0]))

    @override_settings(EVIDENCIAS_MAX_POR_INSPECCION=1)
    def test_neither_does_one_over_the_limit(self):
        def another():
            Evidencia.objects.create(inspeccion=self.insp, foto='evidencias/x.jpg', hash_sha256='a' * 64)

        self.assertEqual(self._upload(during=another).status_code, 409)
        self.assertFalse(default_storage.exists(self.saved[0]))

    def test_a_resend_deletes_its_copy_and_keeps_the_first_photo(self):
        first = []

        def first_send_finishes():
            if not first:
                first.append(None)
                first[0] = self._foto(descripcion='Grieta').data['id']

        response = self._upload(during=first_send_finishes, descripcion='Grieta')
        self.assertEqual((response.status_code, response.data['id']), (200, first[0]))
        stored = Evidencia.objects.get().foto.name
        self.assertEqual(len(set(self.saved)), 2)
        for name in self.saved:
            self.assertEqual(default_storage.exists(name), name == stored)

    def test_a_failed_cleanup_does_not_change_the_response(self):
        with patch.object(self.storage, 'delete', side_effect=UNREACHABLE), \
                self.assertLogs('inspecciones', level='WARNING') as logs:
            response = self._upload(during=self._complete)
        self.assertEqual(response.status_code, 409)
        self.assertIn(self.saved[0], logs.output[0])
        self.assertNotIn('r2.example.com', logs.output[0])

    def test_the_file_is_kept_if_the_database_fails(self):
        # Si la conexión se corta en el commit, la fila puede haberse guardado
        with patch.object(Evidencia, 'save', side_effect=DatabaseError), self.assertRaises(DatabaseError), \
                self.assertLogs('inspecciones.views', level='WARNING') as logs:
            self._upload()
        self.assertTrue(default_storage.exists(self.saved[0]))
        self.assertIn(self.saved[0], logs.output[0])

    def test_the_file_is_deleted_if_it_fails_before_saving(self):
        with patch('inspecciones.views._tope_de_fotos', side_effect=[False, DatabaseError]), \
                self.assertRaises(DatabaseError):
            self._upload()
        self.assertFalse(default_storage.exists(self.saved[0]))

    def test_an_inspection_deleted_meanwhile_is_a_404_and_keeps_no_file(self):
        response = self._upload(during=lambda: Inspeccion.objects.filter(pk=self.insp.pk).delete())
        self.assertEqual(response.status_code, 404)
        self.assertFalse(default_storage.exists(self.saved[0]))

    def test_storage_down_is_a_503_and_saves_nothing(self):
        with patch.object(self.storage, 'save', side_effect=UNREACHABLE), \
                patch('inspecciones.services.almacen.avisar') as notify, \
                self.assertLogs('inspecciones.services', level='ERROR') as logs:
            response = self._foto()
        self.assertEqual(response.status_code, 503)
        self.assertIn('no responde', response.json()['error'])
        self.assertEqual(Evidencia.objects.count(), 0)
        self.assertNotIn('r2.example.com', logs.output[0])
        notify.assert_called_once_with('El almacén de archivos no responde', inspeccion_id=self.insp.pk)
