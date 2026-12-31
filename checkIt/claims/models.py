import uuid
from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone

from inspecciones.models import ESTANCIA_MAX, Inspeccion, validar_descripcion

OBJECT_MAX = 200
FILENAME_MAX = 120


class Claim(models.Model):
    """Reclamación de los daños de una salida completada (ADR-009). La prepara el administrador
    después del sello: es una valoración suya y no cambia nada de lo sellado.

    Emitida, ya no se edita: corregirla crea la versión siguiente. PROTECT: para borrar la
    inspección hay que borrar antes sus reclamaciones."""

    class Status(models.TextChoices):
        DRAFT = 'DRAFT', 'Borrador'
        ISSUED = 'ISSUED', 'Emitida'

    inspeccion = models.ForeignKey(Inspeccion, on_delete=models.PROTECT, related_name='claims')
    version = models.PositiveIntegerField()
    # La raíz sellada con la que se abrió: si reabren la inspección, deja de ser la vigente
    root = models.CharField(max_length=64)
    # Un día, sin hora ni datos de la reserva: solo sirve para contar los plazos
    guest_checkout_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    created_at = models.DateTimeField(auto_now_add=True)
    issued_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-pk']
        constraints = [
            models.UniqueConstraint(fields=['inspeccion', 'version'], name='claim_version_unique'),
            models.UniqueConstraint(
                fields=['inspeccion'], condition=models.Q(status='DRAFT'), name='claim_one_draft_per_inspection',
            ),
        ]

    def __str__(self):
        return f'Reclamación {self.pk} de la inspección {self.inspeccion_id} (versión {self.version})'


class ClaimSequence(models.Model):
    """La última versión usada en cada inspección: borrar una reclamación no libera su número, que
    pudo salir ya en un documento enviado."""
    inspeccion = models.OneToOneField(Inspeccion, on_delete=models.CASCADE, primary_key=True, related_name='+')
    last = models.PositiveIntegerField(default=0)


class ClaimItem(models.Model):
    class Kind(models.TextChoices):
        BREAKAGE = 'BREAKAGE', 'Rotura'
        STAIN = 'STAIN', 'Mancha o suciedad'
        MISSING = 'MISSING', 'Falta'
        OTHER = 'OTHER', 'Otro'

    class CostBasis(models.TextChoices):
        REPAIR = 'REPAIR', 'Reparación'
        REPLACEMENT = 'REPLACEMENT', 'Reposición'

    claim = models.ForeignKey(Claim, on_delete=models.CASCADE, related_name='items')
    # Copia de lo sellado, no una clave: el checklist vigente puede cambiar si se reabre
    point_id = models.PositiveBigIntegerField()
    room = models.CharField(max_length=ESTANCIA_MAX)
    text = models.CharField(max_length=200)
    kind = models.CharField(max_length=12, choices=Kind.choices)
    cause = models.TextField(blank=True, default='', validators=[validar_descripcion])
    object_name = models.CharField(max_length=OBJECT_MAX, blank=True, default='')
    purchase_date = models.DateField(null=True, blank=True)
    cost_basis = models.CharField(max_length=12, choices=CostBasis.choices, blank=True, default='')
    cost = models.DecimalField(
        max_digits=9, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(Decimal('0.01'))],
    )

    class Meta:
        ordering = ['pk']

    def __str__(self):
        return f'Daño {self.pk} de la reclamación {self.claim_id}'


# Los tipos que se admiten, con la extensión que elige el servidor
DOCUMENT_TYPES = {'application/pdf': '.pdf', 'image/jpeg': '.jpg', 'image/png': '.png'}


def document_path(instance, filename):
    """Nombre elegido por el servidor, fuera de evidencias/ e informes/: esos se quieren bloquear
    durante años y una factura se tiene que poder borrar."""
    extension = DOCUMENT_TYPES[instance.content_type]
    return f'claims/{int(instance.item.claim.inspeccion_id)}/{uuid.uuid4().hex}{extension}'


class ClaimDocument(models.Model):
    """Factura o presupuesto. Puede llevar datos personales: se puede borrar siempre, y desaparece
    de todas las versiones, que comparten el archivo. En las emitidas queda la huella, sin archivo
    ni nombre."""

    class Kind(models.TextChoices):
        INVOICE = 'INVOICE', 'Factura o recibo'
        ESTIMATE = 'ESTIMATE', 'Presupuesto'

    item = models.ForeignKey(ClaimItem, on_delete=models.CASCADE, related_name='documents')
    kind = models.CharField(max_length=10, choices=Kind.choices)
    file = models.FileField(upload_to=document_path, max_length=200, blank=True)
    filename = models.CharField(max_length=FILENAME_MAX, blank=True, default='')
    content_type = models.CharField(max_length=20)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    # No auto_now_add: la copia de una corrección conserva la fecha de subida
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    erased_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['pk']

    def __str__(self):
        return f'Documento {self.pk} del daño {self.item_id}'


class FileDeletion(models.Model):
    """Un archivo que quizá haya que borrar del almacén. Se apunta en la misma transacción que deja
    de usarlo y se quita al borrarlo: con el almacén caído, la tarea periódica lo repite."""
    name = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)
