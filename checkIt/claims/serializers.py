import datetime

from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from core.textos import motivo_texto_corto_no_valido, normalizar_texto_corto

from inspecciones.models import Inspeccion

from .deadlines import deadlines, local_today
from .models import OBJECT_MAX, Claim, ClaimDocument, ClaimItem

OLDEST_DATE = datetime.date(1900, 1, 1)


def _past_date(value):
    if value is not None and not OLDEST_DATE <= value <= local_today():
        raise serializers.ValidationError('La fecha no puede ser futura ni anterior a 1900.')
    return value


class ClaimDocumentSerializer(serializers.ModelSerializer):
    class Meta:
        model = ClaimDocument
        # Sin la ruta en el almacén: se descarga por la API
        fields = ('id', 'kind', 'filename', 'content_type', 'size', 'sha256', 'created_at', 'erased_at')
        read_only_fields = fields


class ClaimItemSerializer(serializers.ModelSerializer):
    documents = ClaimDocumentSerializer(many=True, read_only=True)

    class Meta:
        model = ClaimItem
        fields = (
            'id', 'point_id', 'room', 'text', 'kind', 'cause', 'object_name', 'purchase_date', 'cost_basis', 'cost',
            'documents',
        )
        read_only_fields = ('id', 'room', 'text')

    def validate_object_name(self, value):
        value = normalizar_texto_corto(value)
        if reason := motivo_texto_corto_no_valido(value, OBJECT_MAX, 'object_name'):
            raise serializers.ValidationError(reason)
        return value

    def validate_purchase_date(self, value):
        return _past_date(value)


class ClaimSerializer(serializers.ModelSerializer):
    items = ClaimItemSerializer(many=True, read_only=True)
    total = serializers.SerializerMethodField()
    root_is_current = serializers.SerializerMethodField()
    deadlines = serializers.SerializerMethodField()

    class Meta:
        model = Claim
        fields = (
            'id', 'inspeccion', 'version', 'status', 'root', 'root_is_current', 'guest_checkout_date', 'deadlines',
            'items', 'total', 'created_at', 'issued_at',
        )
        read_only_fields = ('id', 'version', 'status', 'root', 'created_at', 'issued_at')
        # Las restricciones del modelo las comprueba la vista con la inspección bloqueada, y son un 409
        validators = []

    def get_fields(self):
        fields = super().get_fields()
        # Una inspección ajena responde lo mismo que una que no existe
        user = getattr(self.context.get('request'), 'user', None)
        fields['inspeccion'].queryset = Inspeccion.objects.filter(propiedad__owner=getattr(user, 'pk', None))
        return fields

    @extend_schema_field(serializers.DecimalField(max_digits=12, decimal_places=2))
    def get_total(self, claim):
        return f'{sum((item.cost or 0 for item in claim.items.all()), 0):.2f}'

    def get_root_is_current(self, claim) -> bool:
        """Falso si la inspección se reabrió después: habría que preparar otra reclamación."""
        return claim.inspeccion.manifiesto_raiz == claim.root

    @extend_schema_field(serializers.DictField(allow_null=True))
    def get_deadlines(self, claim):
        return deadlines(claim.guest_checkout_date)

    def validate_guest_checkout_date(self, value):
        return _past_date(value)


class ClaimSummarySerializer(ClaimSerializer):
    """Para el listado: sin los daños, y con el total ya sumado por la base de datos."""
    items = None
    total = serializers.DecimalField(max_digits=12, decimal_places=2, read_only=True)

    class Meta(ClaimSerializer.Meta):
        fields = tuple(f for f in ClaimSerializer.Meta.fields if f != 'items')


class SealedDamageSerializer(serializers.Serializer):
    point_id = serializers.IntegerField()
    room = serializers.CharField()
    text = serializers.CharField()
    photos = serializers.IntegerField(help_text='Cuántas fotos selladas tiene')


class DocumentUploadSerializer(serializers.Serializer):
    file = serializers.FileField()
    kind = serializers.ChoiceField(choices=ClaimDocument.Kind.choices)
