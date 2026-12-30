"""
Verificador público: POST /api/v1/verificacion/, sin cuenta. Hacen falta la foto y la clave
de verificación que llega con el acta; la respuesta no lleva datos del cliente. La clave va en
el cuerpo porque los logs de acceso y los proxies guardan la URL.
"""
from io import BytesIO

from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.exceptions import ParseError
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from .services.manifiesto import _HASH_HEX
from .services.verificacion import buscar


class SelloIndividualSerializer(serializers.Serializer):
    token = serializers.CharField(help_text='TimeStampToken RFC 3161 en base64 (DER).')
    timestamp = serializers.DateTimeField(allow_null=True)


class SelloManifiestoSerializer(SelloIndividualSerializer):
    url = serializers.CharField(allow_blank=True)
    cualificada = serializers.BooleanField(
        help_text='Si la TSA estaba configurada como cualificada al sellar. No sustituye a validar el sello.',
    )
    verificado = serializers.BooleanField(help_text='Si CheckIt validó la firma del sello al recibirlo.')


class ManifiestoVerificacionSerializer(serializers.Serializer):
    vigente = serializers.BooleanField(help_text='False si la inspección se reabrió y este manifiesto se archivó.')
    version = serializers.IntegerField(allow_null=True)
    arbol = serializers.CharField(allow_null=True)
    raiz = serializers.CharField()
    indice = serializers.IntegerField()
    total = serializers.IntegerField()
    prueba = serializers.ListField(child=serializers.CharField(), help_text='Ruta de inclusión RFC 6962 en hex.')
    metadatos_sha256 = serializers.CharField(
        allow_null=True, min_length=64, max_length=64,
        help_text='Desde la versión 2: SHA-256 (hex) de los metadatos sellados de la foto, con sal, '
                  'sin revelarlos. La hoja es 0x01 ‖ SHA-256 de la foto ‖ este hash. En la versión 1, '
                  'null: la hoja es el SHA-256 de la foto.',
    )
    sello = SelloManifiestoSerializer(allow_null=True)


class VerificacionSerializer(serializers.Serializer):
    hash = serializers.CharField()
    manifiestos = ManifiestoVerificacionSerializer(
        many=True, help_text='Del más antiguo al vigente: el primer sello es el que prueba la anterioridad.',
    )
    sello_individual = SelloIndividualSerializer(allow_null=True)
    anomalias = serializers.IntegerField(
        help_text='Datos guardados que no se pudieron leer o no cuadran. Con 0, una lista de manifiestos '
                  'vacía significa que la foto aún no ha entrado en ninguno.',
    )
    truncado = serializers.BooleanField(help_text='True si hay más manifiestos de los devueltos.')


MAX_CUERPO = 512


class CuerpoAcotadoParser(JSONParser):
    """DRF admite cuerpos de hasta 2,5 MB (el límite de Django) y los lee con recursión: una
    consulta mide unos 160 bytes, y en este tope no cabe un anidamiento que agote la pila."""

    def parse(self, stream, media_type=None, parser_context=None):
        cuerpo = stream.read(MAX_CUERPO + 1)
        if len(cuerpo) > MAX_CUERPO:
            raise ParseError('Cuerpo demasiado grande.')
        return super().parse(BytesIO(cuerpo), media_type, parser_context)


class PeticionVerificacionSerializer(serializers.Serializer):
    clave = serializers.CharField(trim_whitespace=False, help_text='Clave de verificación del acta, en hex.')
    sha256 = serializers.CharField(trim_whitespace=False, help_text='SHA-256 de la foto, en hex.')


class VerificacionPublicaView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    parser_classes = [CuerpoAcotadoParser]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'verificacion'

    @extend_schema(
        summary='Prueba de inclusión y sellos de una foto, con la clave de verificación del acta',
        request=PeticionVerificacionSerializer,
        responses={
            200: VerificacionSerializer,
            400: OpenApiResponse(description='La clave o la foto no tienen 64 caracteres hexadecimales'),
            404: OpenApiResponse(description='Clave desconocida, o foto que no es de esa inspección'),
        },
    )
    def post(self, request):
        peticion = PeticionVerificacionSerializer(data=request.data)
        clave = hash_sha256 = ''
        if peticion.is_valid():
            clave = peticion.validated_data['clave'].lower()
            hash_sha256 = peticion.validated_data['sha256'].lower()
        if not (_HASH_HEX.fullmatch(clave) and _HASH_HEX.fullmatch(hash_sha256)):
            return Response(
                {"error": "La clave y la foto deben tener 64 caracteres hexadecimales."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        resultado = buscar(clave, hash_sha256)
        if resultado is None:
            return Response({"error": "Sin prueba de esa foto con esa clave."}, status=status.HTTP_404_NOT_FOUND)
        return Response(resultado)

    def finalize_response(self, request, response, *args, **kwargs):
        # Cambia al reabrir o al sellar: una copia intermedia daría por vigente lo archivado,
        # o por inexistente una prueba que ya existe. También en los errores.
        response = super().finalize_response(request, response, *args, **kwargs)
        response['Cache-Control'] = 'no-store'
        return response
