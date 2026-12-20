"""Tope de fotos por inspección y límite de subidas por usuario: el manifiesto y el acta se
construyen en memoria, y cada subida consulta la TSA."""
from unittest.mock import patch

from django.core.cache import cache
from django.test import override_settings
from rest_framework import status

from core.testing import limitar

from .models import Evidencia, Inspeccion
from .tests_checklist_api import BaseChecklistApi


@override_settings(EVIDENCIAS_MAX_POR_INSPECCION=2)
class TopeDeFotosTest(BaseChecklistApi):
    def _llenar(self):
        for n in (1, 2):
            self.assertEqual(self._foto(descripcion=f'Foto {n}').status_code, status.HTTP_201_CREATED)

    def test_al_llegar_al_tope_se_rechaza_con_un_mensaje_claro(self):
        self._llenar()
        with patch('inspecciones.views.solicitar_sello_tiempo', return_value=None) as tsa:
            resp = self._foto(descripcion='Foto 3')
        # 409 con `error`: el móvil la aparta con este motivo en vez de reintentarla sin fin
        self.assertEqual(resp.status_code, status.HTTP_409_CONFLICT)
        self.assertIn('2 fotos', resp.data['error'])
        self.assertEqual(Evidencia.objects.count(), 2)
        tsa.assert_not_called()

    def test_reenviar_una_ya_guardada_no_choca_con_el_tope(self):
        self._llenar()
        self.assertEqual(self._foto(descripcion='Foto 2').status_code, status.HTTP_200_OK)

    def test_otra_inspeccion_tiene_su_propio_tope(self):
        otra = Inspeccion.objects.create(propiedad=self.prop, operario=self.op)
        for n in (1, 2):
            Evidencia.objects.create(inspeccion=otra, foto='evidencias/x.jpg', descripcion=str(n))
        self.assertEqual(self._foto().status_code, status.HTTP_201_CREATED)

    def test_si_se_llena_mientras_se_consulta_la_tsa_tampoco_entra(self):
        self._foto(descripcion='Foto 1')

        def otra(_hash):
            Evidencia.objects.create(inspeccion=self.insp, foto='evidencias/x.jpg', descripcion='Otra')

        with patch('inspecciones.views.solicitar_sello_tiempo', side_effect=otra):
            self.assertEqual(self._foto(descripcion='Foto 2').status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(Evidencia.objects.count(), 2)


class LimiteDeSubidasTest(BaseChecklistApi):
    def setUp(self):
        super().setUp()
        cache.clear()  # el throttle guarda contadores en caché
        self.addCleanup(cache.clear)

    def test_por_encima_del_limite_da_429_y_dice_cuanto_esperar(self):
        with limitar(evidencias='2/min'):
            for n in (1, 2):
                self.assertEqual(self._foto(descripcion=str(n)).status_code, status.HTTP_201_CREATED)
            resp = self._foto(descripcion='3')
            self.assertEqual(resp.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
            self.assertIn('Retry-After', resp.headers)
            # El resto de la API sigue: el operario puede marcar puntos y ver la inspección
            self.assertEqual(self.client.get(self._url()).status_code, status.HTTP_200_OK)
            # Es por usuario, no por inspección ni por IP
            self.client.force_authenticate(user=self.admin)
            self.assertEqual(self._foto(descripcion='4').status_code, status.HTTP_201_CREATED)
        self.assertEqual(Evidencia.objects.count(), 3)
