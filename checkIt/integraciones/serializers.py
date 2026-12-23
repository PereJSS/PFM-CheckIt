from rest_framework import serializers

from propiedades.models import Propiedad

from .models import EVENTOS_SALIENTES, ApiKey, EntregaWebhook, WebhookDestino, WebhookEvent
from .salientes import UrlNoPermitida, validar_esquema_url
from .services import EVENTO_CHECKOUT


class ApiKeySerializer(serializers.ModelSerializer):
    class Meta:
        model = ApiKey
        fields = ('id', 'nombre', 'prefijo', 'creada', 'ultimo_uso', 'revocada')
        read_only_fields = ('id', 'prefijo', 'creada', 'ultimo_uso', 'revocada')


class WebhookEventListSerializer(serializers.ModelSerializer):
    class Meta:
        model = WebhookEvent
        fields = ('id', 'proveedor', 'event_id', 'tipo', 'estado', 'error', 'inspeccion', 'recibido', 'procesado')


class WebhookEventDetalleSerializer(WebhookEventListSerializer):
    api_key = serializers.SerializerMethodField()

    class Meta(WebhookEventListSerializer.Meta):
        fields = WebhookEventListSerializer.Meta.fields + ('payload', 'api_key')

    def get_api_key(self, evento) -> dict | None:
        # Null si la clave se eliminó después de recibir el evento
        if evento.api_key is None:
            return None
        return {'id': evento.api_key.pk, 'nombre': evento.api_key.nombre, 'prefijo': evento.api_key.prefijo}


class PmsWebhookSerializer(serializers.Serializer):
    """
    Formato genérico de evento PMS:
    {"event_id": "evt_123", "event_type": "reservation.checkout",
     "provider": "guesty", "data": {"property_id": "LISTING-42", ...}}

    De `data` solo sale lo que CheckIt usa: el PMS puede mandar datos del huésped (RGPD).
    """
    event_id = serializers.CharField(max_length=100)
    event_type = serializers.CharField(max_length=64)
    provider = serializers.CharField(max_length=50, required=False, default='generico')
    data = serializers.DictField(required=False, default=dict)

    def validate(self, attrs):
        if attrs['event_type'] == EVENTO_CHECKOUT:
            property_id = attrs['data'].get('property_id')
            # bool es subclase de int: se excluye explícitamente
            if isinstance(property_id, bool) or not isinstance(property_id, (str, int)):
                property_id = None
            property_id = str(property_id).strip() if property_id is not None else ''
            if not property_id:
                raise serializers.ValidationError(
                    {'data': {'property_id': 'Obligatorio (texto o número) para reservation.checkout.'}}
                )
            # Más largo que external_id no puede enlazar con nada; el nulo no cabe en JSONB
            max_length = Propiedad._meta.get_field('external_id').max_length
            if len(property_id) > max_length or '\x00' in property_id:
                raise serializers.ValidationError(
                    {'data': {'property_id': f'Máximo {max_length} caracteres, sin caracteres nulos.'}}
                )
            # Misma normalización que PropiedadSerializer.validate_external_id
            attrs['data'] = {'property_id': property_id}
        else:
            attrs['data'] = {}
        return attrs


class WebhookDestinoSerializer(serializers.ModelSerializer):
    # El secreto nunca se serializa aquí: la vista lo añade solo al crear
    secreto_prefijo = serializers.CharField(read_only=True)
    eventos = serializers.ListField(
        child=serializers.ChoiceField(choices=EVENTOS_SALIENTES),
        allow_empty=False,
        required=False,
    )

    class Meta:
        model = WebhookDestino
        fields = ('id', 'nombre', 'url', 'eventos', 'activo', 'secreto_prefijo', 'creado', 'actualizado')
        read_only_fields = ('id', 'creado', 'actualizado')

    def validate_url(self, valor):
        try:
            validar_esquema_url(valor)
        except UrlNoPermitida as exc:
            raise serializers.ValidationError(str(exc))
        return valor

    def validate_eventos(self, valor):
        # Sin duplicados y en orden estable
        return [e for e in EVENTOS_SALIENTES if e in valor]


class EntregaWebhookSerializer(serializers.ModelSerializer):
    destino_url = serializers.CharField(source='destino.url', read_only=True)

    class Meta:
        model = EntregaWebhook
        fields = (
            'id', 'destino', 'destino_url', 'evento', 'event_id', 'entrega_id', 'inspeccion',
            'payload', 'secuencia', 'estado', 'intentos', 'ultimo_codigo', 'error', 'creada', 'actualizada',
            'entregada',
        )
