import hashlib
import math
import threading
import unicodedata
from functools import wraps

from django.http import HttpResponse
from rest_framework.throttling import ScopedRateThrottle, SimpleRateThrottle

_count_lock = threading.Lock()


class _CountsOneByOne:
    """DRF lee el contador y luego lo guarda: con la web en hilos, varios intentos enviados a la
    vez leían el mismo valor y pasaban todos. Vale porque la web es un solo proceso (start.sh)."""

    def allow_request(self, request, view):
        # Leer el usuario espera a que llegue el cuerpo: con el candado cogido, una petición a
        # medias dejaba a todos sin poder entrar. Aquí ya queda leído
        self.get_cache_key(request, view)
        with _count_lock:
            return super().allow_request(request, view)


class AuthScopedThrottle(_CountsOneByOne, ScopedRateThrottle):
    """El límite por `throttle_scope` de las vistas de acceso."""


class LoginUsuarioThrottle(_CountsOneByOne, SimpleRateThrottle):
    """
    Límite de intentos de login por username, independiente de la IP: frena la
    fuerza bruta contra una cuenta aunque el atacante rote de IP.
    """
    scope = 'auth_usuario'

    def _username(self, request):
        return request.data.get('username') if hasattr(request.data, 'get') else None

    def get_cache_key(self, request, view):
        username = self._username(request)
        if not isinstance(username, str) or not username.strip():
            return None
        # NFKC como el formulario del admin: si no, «ｓｕ» entraría como «su» con otro contador
        normalized = unicodedata.normalize('NFKC', username).strip().lower()
        # Huella de tamaño fijo: el nombre lo escribe quien ataca y puede medir megabytes.
        # surrogatepass: JSON admite sustitutos sueltos, que UTF-8 rechaza
        ident = hashlib.sha256(normalized.encode('utf-8', 'surrogatepass')).hexdigest()
        return self.cache_format % {'scope': self.scope, 'ident': ident}


class _LoginAdminUsuarioThrottle(LoginUsuarioThrottle):
    def _username(self, request):
        return request.POST.get('username')


class _LoginAdminIpThrottle(_CountsOneByOne, SimpleRateThrottle):
    # Mismo scope y misma clave que el login de la API: comparten contador. Siempre por IP,
    # también con otra sesión abierta (DRF contaría entonces por usuario)
    scope = 'auth_login'

    def get_cache_key(self, request, view):
        return self.cache_format % {'scope': self.scope, 'ident': self.get_ident(request)}


def limitar_login_admin(vista):
    """Los límites del login de la API para el del admin de Django, que no pasa por DRF."""
    @wraps(vista)
    def envoltura(request, *args, **kwargs):
        if request.method != 'POST':
            return vista(request, *args, **kwargs)
        # Todos, sin parar en el primero que bloquee, como hace DRF
        limites = [_LoginAdminIpThrottle(), _LoginAdminUsuarioThrottle()]
        bloqueados = [limite for limite in limites if not limite.allow_request(request, None)]
        if not bloqueados:
            return vista(request, *args, **kwargs)
        espera = max(math.ceil(limite.wait() or 1) for limite in bloqueados)
        return HttpResponse(
            '<!doctype html><html lang="es"><meta charset="utf-8"><title>Demasiados intentos</title>'
            f'<h1>Demasiados intentos</h1><p>Vuelve a probar dentro de {espera} s.</p></html>',
            status=429,
            headers={'Retry-After': str(espera)},
        )
    return envoltura
