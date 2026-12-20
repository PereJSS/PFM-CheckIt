"""Reenvío de una foto que ya llegó: si el móvil pierde la respuesta de la subida, la cola la
manda otra vez y el acta no debe llevarla repetida."""
from unittest.mock import patch

from rest_framework import status

from .models import Evidencia, Inspeccion, PuntoInspeccion
from .tests import _make_image
from .tests_checklist_api import BaseChecklistApi

HORA = '2026-10-22T08:15:03.250Z'


class FotoReenviadaTest(BaseChecklistApi):
    def _datos(self, **cambios):
        datos = {
            'descripcion': 'Grieta junto a la ventana', 'estancia': 'Cocina', 'capturada_en': HORA, **cambios,
        }
        return {k: v for k, v in datos.items() if v is not None}

    def _comprobar_reenvio(self, **datos):
        primera = self._foto(**datos)
        self.assertEqual(primera.status_code, status.HTTP_201_CREATED)
        segunda = self._foto(**datos)
        self.assertEqual(segunda.status_code, status.HTTP_200_OK)
        self.assertEqual(Evidencia.objects.count(), 1)
        # audit_token lleva la hora de firma: puede cambiar entre respuestas
        sin_token = [{k: v for k, v in r.data.items() if k != 'audit_token'} for r in (primera, segunda)]
        self.assertEqual(sin_token[0], sin_token[1])
        self.assertTrue(segunda.data['audit_token'])

    def test_no_se_guarda_dos_veces(self):
        self._comprobar_reenvio(**self._datos())

    def test_tampoco_sin_hora_ni_textos(self):
        # Archivo elegido de la galería: el móvil no manda capturada_en
        self._comprobar_reenvio()

    def test_tampoco_con_punto(self):
        # Se guarda con la estancia del punto, no con la enviada
        self._comprobar_reenvio(**self._datos(estancia='Otra', punto=self.p['Grifo'].pk))

    def test_tampoco_con_un_punto_no_valido(self):
        # La segunda respuesta lleva el mismo aviso
        self._comprobar_reenvio(**self._datos(punto=999999))

    def test_el_reenvio_no_gasta_un_sello(self):
        self._foto(**self._datos())
        with patch('inspecciones.views.solicitar_sello_tiempo', return_value=None) as tsa:
            self._foto(**self._datos())
        tsa.assert_not_called()

    def test_con_la_inspeccion_ya_completada_no_se_rechaza(self):
        # Un 409 haría que el móvil apartase como rechazada una foto que sí está en el acta
        primera = self._foto(**self._datos())
        Inspeccion.objects.filter(pk=self.insp.pk).update(estado=Inspeccion.Estado.COMPLETADA)
        segunda = self._foto(**self._datos())
        self.assertEqual(segunda.status_code, status.HTTP_200_OK)
        self.assertEqual(segunda.data['id'], primera.data['id'])
        # Una foto nueva sigue sin admitirse
        self.assertEqual(self._foto(**self._datos(descripcion='Otra')).status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(Evidencia.objects.count(), 1)

    def _llega_durante_el_sello(self, completar):
        """El primer envío termina de guardarse mientras el reenvío consulta la TSA."""
        ids = []

        def tsa(hash_sha256):
            ids.append(Evidencia.objects.create(
                inspeccion=self.insp, foto='evidencias/x.jpg', hash_sha256=hash_sha256,
                descripcion='Grieta junto a la ventana', estancia='Cocina', capturada_en=HORA,
            ).pk)
            if completar:
                Inspeccion.objects.filter(pk=self.insp.pk).update(estado=Inspeccion.Estado.COMPLETADA)

        with patch('inspecciones.views.solicitar_sello_tiempo', side_effect=tsa):
            resp = self._foto(**self._datos())
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual([resp.data['id']], ids)
        self.assertEqual(Evidencia.objects.count(), 1)

    def test_el_primer_envio_seguia_en_curso(self):
        self._llega_durante_el_sello(completar=False)

    def test_el_primer_envio_seguia_en_curso_y_se_completo(self):
        self._llega_durante_el_sello(completar=True)


class FotoDistintaTest(BaseChecklistApi):
    """Lo que cambia cualquier dato declarado no es un reenvío: se guarda."""

    def test_la_misma_imagen_con_otros_datos_se_guarda(self):
        base = {'descripcion': 'Grieta', 'estancia': 'Cocina', 'capturada_en': HORA}
        self.assertEqual(self._foto(**base).status_code, status.HTTP_201_CREATED)
        casos = {
            'descripcion': {**base, 'descripcion': 'Mancha'},
            'estancia': {**base, 'estancia': 'Baño'},
            'capturada_en': {**base, 'capturada_en': '2026-10-22T08:15:04.250Z'},
            'sin capturada_en': {'descripcion': 'Grieta', 'estancia': 'Cocina'},
            'punto': {**base, 'punto': self.p['Encimera'].pk},
            'otro punto de la misma estancia': {**base, 'punto': self.p['Vista general'].pk},
        }
        for nombre, datos in casos.items():
            with self.subTest(nombre):
                self.assertEqual(self._foto(**datos).status_code, status.HTTP_201_CREATED)
        self.assertEqual(Evidencia.objects.count(), 1 + len(casos))

    def test_otra_imagen_con_los_mismos_datos_se_guarda(self):
        self._foto(capturada_en=HORA)
        otra = _make_image()
        otra.seek(0, 2)
        otra.write(b'\0')  # un byte de más tras la imagen: cambia el hash
        otra.seek(0)
        self.assertEqual(self._foto(capturada_en=HORA, foto=otra).status_code, status.HTTP_201_CREATED)

    def test_la_misma_foto_en_otra_inspeccion_se_guarda(self):
        otra = Inspeccion.objects.create(propiedad=self.prop, operario=self.op)
        self._foto(capturada_en=HORA)
        resp = self.client.post(
            self._url('evidencias/', otra), {'foto': _make_image(), 'capturada_en': HORA}, format='multipart',
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(otra.evidencias.count(), 1)


class CambiosDuranteElSelloTest(BaseChecklistApi):
    """La TSA se consulta sin bloquear: lo que cambie entretanto se ve al guardar."""

    def _subir_mientras(self, cambio, **datos):
        with patch('inspecciones.views.solicitar_sello_tiempo', side_effect=lambda _hash: cambio()):
            return self._foto(**datos)

    def test_si_se_completa_la_foto_nueva_no_entra(self):
        def completar():
            Inspeccion.objects.filter(pk=self.insp.pk).update(estado=Inspeccion.Estado.COMPLETADA)

        self.assertEqual(self._subir_mientras(completar).status_code, status.HTTP_409_CONFLICT)
        self.assertFalse(Evidencia.objects.exists())

    def test_si_se_borra_el_punto_la_foto_se_guarda_sin_enlazar(self):
        punto = self.p['Grifo']

        def borrar():
            PuntoInspeccion.objects.filter(pk=punto.pk).delete()

        with self.assertLogs('inspecciones.views', level='WARNING'):
            resp = self._subir_mientras(borrar, punto=punto.pk)
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertIn('aviso', resp.data)
        self.assertIsNone(Evidencia.objects.get().punto)

    def test_en_una_completada_una_foto_nueva_no_gasta_sello(self):
        Inspeccion.objects.filter(pk=self.insp.pk).update(estado=Inspeccion.Estado.COMPLETADA)
        with patch('inspecciones.views.solicitar_sello_tiempo', return_value=None) as tsa:
            self.assertEqual(self._foto().status_code, status.HTTP_409_CONFLICT)
        tsa.assert_not_called()
