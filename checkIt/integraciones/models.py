import hashlib
import secrets
import uuid

from django.conf import settings
from django.db import models, transaction
from django.utils import timezone

API_KEY_PREFIX = 'ck'


def hash_api_key(clave: str) -> str:
    return hashlib.sha256(clave.encode('utf-8')).hexdigest()


class ApiKey(models.Model):
    """
    Clave para que un sistema externo (PMS/ERP) llame a CheckIt en nombre de un admin.
    Solo se guarda el hash SHA-256: la clave en claro se muestra una única vez al crearla.
    Alcance actual: únicamente el endpoint de webhooks.
    """
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='api_keys',
        verbose_name="Propietario (admin)",
    )
    nombre = models.CharField(max_length=100, verbose_name="Nombre descriptivo")
    prefijo = models.CharField(max_length=8, unique=True, editable=False)
    hash_sha256 = models.CharField(max_length=64, unique=True, editable=False)
    creada = models.DateTimeField(auto_now_add=True)
    ultimo_uso = models.DateTimeField(blank=True, null=True)
    revocada = models.BooleanField(default=False)

    @classmethod
    def generar(cls, owner, nombre):
        # Formato: ck_<prefijo>_<secreto>. El prefijo permite localizar la clave sin
        # recorrer todos los hashes; el secreto aporta 256 bits de entropía.
        prefijo = secrets.token_hex(4)
        while cls.objects.filter(prefijo=prefijo).exists():
            prefijo = secrets.token_hex(4)
        clave = f"{API_KEY_PREFIX}_{prefijo}_{secrets.token_urlsafe(32)}"
        api_key = cls.objects.create(
            owner=owner,
            nombre=nombre,
            prefijo=prefijo,
            hash_sha256=hash_api_key(clave),
        )
        return api_key, clave

    def __str__(self):
        estado = 'revocada' if self.revocada else 'activa'
        return f"{self.nombre} ({API_KEY_PREFIX}_{self.prefijo}_…) - {estado}"


class WebhookEvent(models.Model):
    """
    Registro de cada evento recibido de un PMS. Sirve de idempotencia
    (owner + proveedor + event_id únicos) y de traza de auditoría.
    """
    class Estado(models.TextChoices):
        RECIBIDO = 'RECIBIDO', 'Recibido'
        PROCESADO = 'PROCESADO', 'Procesado'
        IGNORADO = 'IGNORADO', 'Ignorado'
        ERROR = 'ERROR', 'Error'

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='webhook_events',
    )
    api_key = models.ForeignKey(ApiKey, on_delete=models.SET_NULL, null=True, related_name='eventos')
    proveedor = models.CharField(max_length=50, default='generico')
    event_id = models.CharField(max_length=100)
    tipo = models.CharField(max_length=64)
    payload = models.JSONField(default=dict)
    estado = models.CharField(max_length=10, choices=Estado.choices, default=Estado.RECIBIDO)
    error = models.TextField(blank=True, default='')
    inspeccion = models.ForeignKey(
        'inspecciones.Inspeccion',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='webhook_events',
    )
    recibido = models.DateTimeField(auto_now_add=True)
    procesado = models.DateTimeField(blank=True, null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['owner', 'proveedor', 'event_id'],
                name='webhook_event_unico_por_owner',
            ),
        ]

    def __str__(self):
        return f"{self.proveedor}:{self.event_id} ({self.tipo}) - {self.estado}"


# --- Webhooks salientes (CheckIt -> PMS del cliente) ---

EVENTO_INSPECCION_COMPLETADA = 'inspeccion.completada'
EVENTO_PDF_LISTO = 'pdf.listo'
# Copia de la raíz sellada fuera de CheckIt: si se rehace o se borra la inspección, se nota
EVENTO_MANIFIESTO_SELLADO = 'manifiesto.sellado'
# La raíz que el PMS guardó deja de ser la vigente (la sellada queda archivada)
EVENTO_INSPECCION_REABIERTA = 'inspeccion.reabierta'
EVENTOS_SALIENTES = (
    EVENTO_INSPECCION_COMPLETADA, EVENTO_PDF_LISTO, EVENTO_MANIFIESTO_SELLADO, EVENTO_INSPECCION_REABIERTA,
)
SECRETO_PREFIX = 'whsec'


def _eventos_por_defecto():
    return list(EVENTOS_SALIENTES)


def generar_secreto_webhook():
    return f"{SECRETO_PREFIX}_{secrets.token_hex(32)}"


def _esperar_despachos(manager, pks):
    """Bloquea los destinos antes de borrarlos. Un despacho que ya tomó el número de uno
    lo tiene bloqueado hasta confirmar su entrega: así el borrado espera a que termine y
    se lleva también esa entrega (si no, el borrado falla por la clave ajena)."""
    list(manager.select_for_update().filter(pk__in=pks).order_by('pk').values_list('pk', flat=True))


class WebhookDestinoQuerySet(models.QuerySet):
    def delete(self):
        # Borrado masivo (acción del admin). El de un usuario en cascada no pasa por aquí
        with transaction.atomic(using=self.db):
            _esperar_despachos(self.model._base_manager.using(self.db), list(self.values_list('pk', flat=True)))
            return super().delete()

    delete.alters_data = True
    delete.queryset_only = True


class WebhookDestino(models.Model):
    """
    URL del PMS del cliente a la que CheckIt notifica eventos. El secreto se guarda
    en claro porque hace falta para firmar (HMAC); solo se muestra al crearlo.
    """
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='webhook_destinos',
        verbose_name="Propietario (admin)",
    )
    nombre = models.CharField(max_length=100, blank=True, default='')
    url = models.URLField(max_length=500)
    secreto = models.CharField(max_length=80, default=generar_secreto_webhook, editable=False)
    eventos = models.JSONField(default=_eventos_por_defecto)
    activo = models.BooleanField(default=True)
    # Último número de secuencia asignado a una entrega de este destino
    ultima_secuencia = models.PositiveBigIntegerField(default=0, editable=False)
    creado = models.DateTimeField(auto_now_add=True)
    actualizado = models.DateTimeField(auto_now=True)

    objects = WebhookDestinoQuerySet.as_manager()

    @property
    def secreto_prefijo(self):
        # Pista para identificarlo: últimos 4 caracteres (no reduce la entropía útil)
        return f"{SECRETO_PREFIX}_…{self.secreto[-4:]}"

    def save(self, *args, **kwargs):
        # ultima_secuencia solo la escribe salientes._siguiente_secuencia (UPDATE con F()):
        # un save() completo con una instancia leída antes de un despacho la haría retroceder
        if not self._state.adding and kwargs.get('update_fields') is None and not kwargs.get('force_insert'):
            kwargs['update_fields'] = [
                f.name for f in self._meta.concrete_fields if not f.primary_key and f.name != 'ultima_secuencia'
            ]
        super().save(*args, **kwargs)

    def delete(self, using=None, keep_parents=False):
        # La API y el admin borran un destino así
        with transaction.atomic(using=using):
            _esperar_despachos(type(self)._base_manager.using(using), [self.pk])
            return super().delete(using=using, keep_parents=keep_parents)

    def rotar_secreto(self):
        self.secreto = generar_secreto_webhook()
        self.save(update_fields=['secreto', 'actualizado'])
        return self.secreto

    def __str__(self):
        estado = 'activo' if self.activo else 'inactivo'
        return f"{self.nombre or self.url} - {estado}"


class EntregaWebhook(models.Model):
    """Un envío de un evento a un destino, con su historial de intentos."""
    class Estado(models.TextChoices):
        PENDIENTE = 'PENDIENTE', 'Pendiente'
        ENTREGADA = 'ENTREGADA', 'Entregada'
        FALLIDA = 'FALLIDA', 'Fallida'

    destino = models.ForeignKey(WebhookDestino, on_delete=models.CASCADE, related_name='entregas')
    evento = models.CharField(max_length=64)
    # event_id identifica el evento (compartido entre destinos); entrega_id, este envío
    event_id = models.UUIDField()
    entrega_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    inspeccion = models.ForeignKey(
        'inspecciones.Inspeccion',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='entregas_webhook',
    )
    # Evento del outbox que originó la entrega (NULL en las anteriores al outbox)
    evento_saliente = models.ForeignKey(
        'EventoSaliente', on_delete=models.SET_NULL, null=True, blank=True, related_name='entregas',
    )
    payload = models.JSONField(default=dict)
    # Número consecutivo por destino (NULL en las anteriores): el PMS detecta huecos
    secuencia = models.PositiveBigIntegerField(blank=True, null=True)
    estado = models.CharField(max_length=10, choices=Estado.choices, default=Estado.PENDIENTE)
    intentos = models.PositiveIntegerField(default=0)
    ultimo_codigo = models.PositiveSmallIntegerField(blank=True, null=True)
    error = models.TextField(blank=True, default='')
    creada = models.DateTimeField(auto_now_add=True)
    actualizada = models.DateTimeField(auto_now=True)
    entregada = models.DateTimeField(blank=True, null=True)

    class Meta:
        indexes = [models.Index(fields=['destino', '-creada'])]
        constraints = [
            # Idempotencia del despacho: un evento del outbox se reparte una sola vez por destino
            models.UniqueConstraint(fields=['destino', 'evento_saliente'], name='entrega_unica_por_destino_y_evento'),
            # Un número de secuencia por destino: un hueco o un duplicado confundiría al PMS.
            # Las entregas anteriores a la secuencia (NULL) no chocan entre sí.
            models.UniqueConstraint(fields=['destino', 'secuencia'], name='secuencia_unica_por_destino'),
        ]

    def __str__(self):
        return f"{self.evento} -> {self.destino_id} ({self.estado}, {self.intentos} intentos)"


class EventoSaliente(models.Model):
    """
    Outbox de webhooks salientes: el evento se guarda en la misma transacción que el
    cambio que lo origina y se reparte entre los destinos al confirmar. Si el reparto
    falla o el proceso muere antes, queda PENDIENTE y lo recoge el barrido periódico.
    """
    class Estado(models.TextChoices):
        PENDIENTE = 'PENDIENTE', 'Pendiente'
        DESPACHADO = 'DESPACHADO', 'Despachado'
        DESCARTADO = 'DESCARTADO', 'Descartado'

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='eventos_salientes')
    tipo = models.CharField(max_length=64)
    event_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    inspeccion = models.ForeignKey(
        'inspecciones.Inspeccion',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='eventos_salientes',
    )
    # Foto de `data` tomada en la transacción del cambio; NULL si falló (se rehace al despachar)
    datos = models.JSONField(blank=True, null=True)
    estado = models.CharField(max_length=10, choices=Estado.choices, default=Estado.PENDIENTE)
    intentos = models.PositiveSmallIntegerField(default=0)
    error = models.TextField(blank=True, default='')
    creado = models.DateTimeField(default=timezone.now)
    despachado = models.DateTimeField(blank=True, null=True)

    class Meta:
        indexes = [
            models.Index(
                fields=['creado'], condition=models.Q(estado='PENDIENTE'), name='evento_saliente_pendiente',
            ),
        ]

    def __str__(self):
        return f"{self.tipo} ({self.estado}, {self.intentos} intentos)"
