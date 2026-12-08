from django.contrib import messages
from django.db import transaction
from django.http import HttpResponseRedirect

from .signals import BorradoOcupado


class BorradoOcupadoAdminMiddleware:
    """En el admin, BorradoOcupado (un despacho de webhooks tiene bloqueado lo que se borra)
    sale como aviso y vuelta a la misma página, no como 500. La API ya responde 503 (DRF).

    Cada POST del admin va en una transacción: la acción «Borrar seleccionados» apunta el
    borrado en el historial (LogEntry) antes de borrar y fuera de la transacción del borrado;
    sin esto, el historial diría que se borró algo que sigue ahí. Todos los POST y no solo los
    de borrado: una cascada nueva (un inline, una acción propia) queda cubierta sin tocar esto;
    en el admin escribe una sola persona, así que alargar la transacción no bloquea a nadie.

    Va el último de MIDDLEWARE. Como ejecuta la vista en process_view, otra excepción de la
    vista no pasa por los process_exception de los demás middlewares (hoy no hay ninguno).
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        # resolver_match ya está resuelto aquí; vale con cualquier URLconf (también sin admin)
        if request.method != 'POST' or getattr(request.resolver_match, 'app_name', None) != 'admin':
            return None
        try:
            with transaction.atomic():
                return view_func(request, *view_args, **view_kwargs)
        except BorradoOcupado as exc:
            messages.error(request, str(exc.detail))
            return HttpResponseRedirect(request.get_full_path())
