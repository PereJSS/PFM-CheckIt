from rest_framework import serializers
from drf_spectacular.utils import extend_schema_field

from .models import Inspeccion, Evidencia
from .services.check_in_out import BASELINE_NOT_FOUND, LOCKED_FIELDS, baseline_problem
from .services.checklist import resumen

# Serializador para las inspecciones que se usará en la API, incluyendo las evidencias asociadas

class ChecklistResumenSerializer(serializers.Serializer):
    puntos = serializers.IntegerField()
    ok = serializers.IntegerField()
    danos = serializers.IntegerField()
    no_aplica = serializers.IntegerField()
    sin_marcar = serializers.IntegerField()


class EvidenciaSerializer(serializers.ModelSerializer):
    class Meta:
        model = Evidencia
        fields = '__all__'

class BaselineField(serializers.PrimaryKeyRelatedField):
    """Solo encuentra inspecciones del propio cliente; una ajena y una que no existe dan lo mismo."""

    default_error_messages = {
        'does_not_exist': BASELINE_NOT_FOUND,
        'incorrect_type': BASELINE_NOT_FOUND,
    }

    def get_queryset(self):
        request = self.context.get('request')
        if request is None:
            return Inspeccion.objects.none()
        return Inspeccion.objects.filter(propiedad__owner_id=request.user.pk).only(
            'pk', 'propiedad_id', 'estado',
        )


class InspeccionSerializer(serializers.ModelSerializer):
    evidencias = EvidenciaSerializer(many=True, read_only=True)
    propiedad_nombre = serializers.CharField(source='propiedad.nombre', read_only=True)
    operario_nombre = serializers.SerializerMethodField(read_only=True)
    checklist_resumen = serializers.SerializerMethodField()
    baseline = BaselineField(
        queryset=Inspeccion.objects.all(), required=False, allow_null=True,
        help_text='Inspección anterior con la que se compara una salida. Al crear una salida sin '
                  'este campo se elige la última completada de la propiedad; con null, ninguna.',
    )
    compared_by_count = serializers.SerializerMethodField(
        help_text='Cuántas inspecciones usan esta como referencia.',
    )

    class Meta:
        model = Inspeccion
        # El manifiesto completo y los tokens van en el PDF y en el paquete probatorio, no en cada listado
        exclude = (
            'manifiesto', 'manifiesto_tsa_token', 'manifiesto_tsa_ultimo_intento', 'manifiestos_anteriores',
            'clave_verificacion',
        )
        # Solo los escribe el servidor: claim-report abre lo que diga pdf_ruta
        read_only_fields = ('pdf_estado', 'pdf_ruta')

    def validate_kind(self, value):
        # Vacío se guarda como NULL: el manifiesto v3 no admite ''
        return value or None

    def validate(self, attrs):
        attrs = super().validate(attrs)
        instance = self.instance
        # Completada: la vista responde 409 a cualquier cambio, no 400
        if instance is not None and instance.estado == Inspeccion.Estado.COMPLETADA:
            return attrs
        old = {field: getattr(instance, field, None) for field in LOCKED_FIELDS}
        new = {field: attrs.get(field, old[field]) for field in LOCKED_FIELDS}
        # Solo si algo cambia: completar no se bloquea porque hayan reabierto la referencia
        if new != old:
            problem = baseline_problem(
                new['kind'], new['baseline'], getattr(new['propiedad'], 'pk', None), getattr(instance, 'pk', None),
            )
            if problem:
                raise serializers.ValidationError({'baseline': [problem]})
        return attrs

    def get_compared_by_count(self, obj) -> int:
        # En el listado viene anotado, como el resumen del checklist
        count = getattr(obj, 'cb_count', None)
        return obj.compared_by.count() if count is None else count

    @extend_schema_field(ChecklistResumenSerializer(allow_null=True))
    def get_checklist_resumen(self, obj):
        # En el listado viene anotado (sin consultas por fila); en el resto, se calcula
        tiene = getattr(obj, 'ck_tiene', None)
        if tiene is None:
            return resumen(obj.pk)
        if not tiene:
            return None
        puntos, ok, danos, no_aplica = obj.ck_puntos, obj.ck_ok, obj.ck_danos, obj.ck_no_aplica
        return {
            'puntos': puntos, 'ok': ok, 'danos': danos, 'no_aplica': no_aplica,
            'sin_marcar': puntos - ok - danos - no_aplica,
        }

    def get_operario_nombre(self, obj):
        if obj.operario:
            return obj.operario.get_full_name() or obj.operario.username
        return None