"""Si el almacén de fotos falla, el acta espera: no se firma sin fotos que sí existen."""
from unittest.mock import patch

from django.core.files.storage import default_storage
from django.test import TestCase

from .models import Evidencia, Inspeccion
from .services import pdf_generator
from .services.manifiesto import congelar_manifiesto
from .tasks import generar_pdf_async
from .tests_report_design import _WithInspection

PdfEstado = Inspeccion.PdfEstado


class StorageDown(Exception):
    """Como los errores de red de R2, que no heredan de OSError."""


@patch('inspecciones.services.manifiesto.solicitar_sello_tiempo', return_value=None)
class ReportWithStorageDownTest(_WithInspection, TestCase):
    def setUp(self):
        super().setUp()
        self.photo = self._photo()
        self.insp.estado = Inspeccion.Estado.COMPLETADA
        self.insp.save()
        congelar_manifiesto(self.insp.pk)

    def test_the_report_is_not_signed_and_can_be_requested_again(self, _tsa):
        with patch.object(default_storage, 'open', side_effect=StorageDown), \
                patch('inspecciones.services.almacen.guardar_pdf', return_value='x.pdf') as saved:
            result = generar_pdf_async.apply(args=[self.insp.pk])
        self.insp.refresh_from_db()
        self.assertEqual((result.failed(), self.insp.pdf_estado), (True, PdfEstado.ERROR))
        saved.assert_not_called()

        generar_pdf_async.apply(args=[self.insp.pk]).get()
        self.insp.refresh_from_db()
        self.assertEqual(self.insp.pdf_estado, PdfEstado.LISTO)

    def test_a_brief_failure_is_retried_and_the_photo_is_there(self, _tsa):
        real, calls = default_storage.open, []

        def fails_once(*args, **kwargs):
            calls.append(args)
            if len(calls) == 1:
                raise StorageDown
            return real(*args, **kwargs)

        with patch.object(default_storage, 'open', side_effect=fails_once):
            generar_pdf_async.apply(args=[self.insp.pk])
        self.insp.refresh_from_db()
        self.assertEqual(self.insp.pdf_estado, PdfEstado.LISTO)
        self.assertGreater(len(calls), 1)

    def test_a_photo_that_no_longer_exists_leaves_a_notice_and_a_trace(self, _tsa):
        missing = Evidencia.objects.create(inspeccion=self.insp, foto='evidencias/no-existe.jpg')
        with self.assertLogs('inspecciones.services.pdf_generator', level='ERROR') as logs:
            self.assertIsNone(pdf_generator._leer_foto(missing))
        self.assertIn(str(missing.pk), logs.output[0])
        self.assertNotIn('no-existe', logs.output[0])
