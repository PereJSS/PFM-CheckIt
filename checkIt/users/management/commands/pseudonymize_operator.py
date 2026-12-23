"""Seudonimiza a un operario ya dado de baja (RGPD, supresión).

`manage.py pseudonymize_operator <id>` enseña qué haría; con `--confirm`, lo hace. No se puede
deshacer. Borra nombre, correo y contraseña y cambia el usuario por `operario-<id>`; la cuenta y
sus inspecciones se conservan. El manifiesto sellado no lleva datos del operario, así que las
pruebas siguen siendo válidas. Los PDF ya emitidos y los paquetes descargados sí llevan su
nombre, y no se tocan.
"""
import secrets

from django.contrib.admin.models import LogEntry
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q
from rest_framework_simplejwt.token_blacklist.models import OutstandingToken

from inspecciones.models import Inspeccion
from users.models import User


def _free_pseudonym(user):
    pseudonym = f'operario-{user.pk}'
    if User.objects.filter(username=pseudonym).exclude(pk=user.pk).exists():
        pseudonym = f'{pseudonym}-{secrets.token_hex(4)}'
    return pseudonym


def _clean_admin_log(old, new):
    """El historial de /admin/ guarda el texto de cada objeto, que nombra al operario (los
    `__str__` de User, Inspeccion y Evidencia). Solo se cambia en esas frases completas:
    «ana» no debe tocar a «diana»."""
    LogEntry.objects.filter(object_repr=f'{old} - Operario').update(object_repr=f'{new} - Operario')
    phrases = {f'{before}{old}{after}': f'{before}{new}{after}'
               for before, after in (('asignada a ', ' - Estado'), ('tomada por ', ' el '))}
    named = Q()
    for phrase in phrases:
        named |= Q(object_repr__contains=phrase)
    for entry in LogEntry.objects.filter(named):
        for phrase, replacement in phrases.items():
            entry.object_repr = entry.object_repr.replace(phrase, replacement)
        entry.object_repr = entry.object_repr[:200]
        entry.save(update_fields=['object_repr'])


@transaction.atomic
def pseudonymize(user_id):
    user = User.objects.select_for_update().get(pk=user_id)
    old = user.username
    user.username = _free_pseudonym(user)
    user.first_name = user.last_name = user.email = ''
    user.last_login = None
    user.set_unusable_password()
    user.save()
    OutstandingToken.objects.filter(user=user).delete()
    if old != user.username:
        _clean_admin_log(old, user.username)
    return user.username


class Command(BaseCommand):
    help = 'Borra los datos personales de un operario dado de baja y conserva sus inspecciones (irreversible).'

    def add_arguments(self, parser):
        parser.add_argument('user_id', type=int)
        parser.add_argument('--confirm', action='store_true', help='Aplica el cambio; sin esto, solo lo enseña.')

    def handle(self, *args, user_id, confirm, **options):
        user = User.objects.filter(pk=user_id, role=User.Role.OPERARIO).first()
        if user is None:
            raise CommandError(f'No hay ningún operario con id {user_id}.')
        if user.is_active:
            raise CommandError('El operario sigue en activo: dalo de baja antes desde el panel.')

        inspections = Inspeccion.objects.filter(operario=user)
        pdfs = inspections.filter(pdf_estado=Inspeccion.PdfEstado.LISTO).count()
        self.stdout.write(f'Operario {user.pk} («{user.username}»): {inspections.count()} inspección(es), que se conservan.')
        self.stdout.write(f'{pdfs} PDF ya emitido(s) seguirá(n) llevando su nombre.')
        if not confirm:
            self.stdout.write('No se ha cambiado nada. Repite con --confirm para aplicarlo; no se puede deshacer.')
            return
        self.stdout.write(self.style.SUCCESS(f'Hecho: ahora es «{pseudonymize(user.pk)}».'))
