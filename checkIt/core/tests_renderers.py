"""La API responde solo en JSON, también a un navegador; la documentación sigue en HTML."""
from django.test import SimpleTestCase, TestCase
from django.urls import URLPattern, get_resolver
from rest_framework.renderers import BrowsableAPIRenderer
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from inspecciones.models import Inspeccion
from propiedades.models import Propiedad
from users.models import User

BROWSER_ACCEPT = 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8'


class JsonOnlyTest(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(username='admin_a', password='x', role=User.Role.ADMIN)
        self.operario = User.objects.create_user(
            username='operario_a', password='x', role=User.Role.OPERARIO, administrador=self.admin,
        )
        flat = Propiedad.objects.create(owner=self.admin, nombre='Piso A', direccion='Calle A')
        self.inspection = Inspeccion.objects.create(propiedad=flat, operario=self.operario)
        other = User.objects.create_user(username='cliente_ajeno', password='x', role=User.Role.ADMIN)
        Propiedad.objects.create(owner=other, nombre='Piso ajeno', direccion='Calle ajena')

    def test_browser_requests_get_json(self):
        detail = f'/api/v1/inspecciones/{self.inspection.pk}/'
        for user in (self.admin, self.operario):
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f'Bearer {AccessToken.for_user(user)}')
            for path in ('/api/v1/inspecciones/', detail):
                with self.subTest(user=user.username, path=path):
                    response = client.get(path, HTTP_ACCEPT=BROWSER_ACCEPT)
                    self.assertEqual((response.status_code, response['Content-Type']), (200, 'application/json'))
                    self.assertContains(response, 'Piso A')
                    for extra in ({'HTTP_ACCEPT': BROWSER_ACCEPT}, {'HTTP_ACCEPT': 'text/html'}, {'data': {'format': 'api'}}):
                        body = client.get(path, **extra).content.decode()
                        self.assertNotIn('ajen', body)
                        self.assertNotIn('<form', body)


class NoBrowsableApiTest(SimpleTestCase):
    def _views(self, patterns):
        for pattern in patterns:
            if isinstance(pattern, URLPattern):
                view = getattr(pattern.callback, 'cls', None) or getattr(pattern.callback, 'view_class', None)
                if view is not None:
                    yield str(pattern.pattern), view
            else:
                yield from self._views(pattern.url_patterns)

    def test_no_view_offers_the_html_form(self):
        views = [(path, v) for path, v in self._views(get_resolver().url_patterns) if hasattr(v, 'renderer_classes')]
        self.assertGreater(len(views), 20)
        for path, view in views:
            with self.subTest(path):
                self.assertFalse([r for r in view.renderer_classes if issubclass(r, BrowsableAPIRenderer)])

    def test_the_documentation_still_opens_in_a_browser(self):
        response = self.client.get('/api/v1/docs/', HTTP_ACCEPT=BROWSER_ACCEPT)
        self.assertEqual(response.status_code, 200)
        self.assertIn('text/html', response['Content-Type'])
