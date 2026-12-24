import base64

from django.contrib.auth import get_user, login as django_login, logout as django_logout
from django.utils import timezone
from rest_framework.authentication import SessionAuthentication
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework import status
from rest_framework.throttling import ScopedRateThrottle
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from rest_framework_simplejwt.serializers import TokenBlacklistSerializer
from rest_framework_simplejwt.views import TokenBlacklistView, TokenObtainPairView, TokenRefreshView
from typing import cast
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema, inline_serializer
from rest_framework import serializers
from .branding import InvalidLogo, process_logo
from .permissions import IsAdmin
from .throttles import LoginUsuarioThrottle
from .models import ClientBrand, User
from .serializers import (
    AdminRegisterSerializer, BrandNameSerializer, LogoUploadSerializer, LoginSerializer, OperarioCreateSerializer, RefrescoUsuarioActivoSerializer,
    ValidarInvitacionSerializer,
)


# Límite de peticiones de los endpoints de sesión: 429 con Retry-After (segundos)
_429 = OpenApiResponse(
    response=inline_serializer('DemasiadasPeticiones', {'detail': serializers.CharField()}),
    description='Demasiadas peticiones. Reintentar pasados los segundos de Retry-After.',
)
_RETRY_AFTER = OpenApiParameter(
    'Retry-After', OpenApiTypes.INT, OpenApiParameter.HEADER, response=[429],
    description='Segundos que faltan para poder reintentar.',
)
_401_TOKEN = OpenApiResponse(description='Refresh token no válido, caducado, ya usado o de un usuario dado de baja')


@extend_schema(
    responses={200: LoginSerializer, 401: OpenApiResponse(description='Credenciales incorrectas'), 429: _429},
    parameters=[_RETRY_AFTER],
)
class ThrottledTokenObtainPairView(TokenObtainPairView):
    """Login con límite de peticiones (scope 'auth') contra fuerza bruta. Devuelve el
    JWT y además abre una sesión de Django (cookie httpOnly; ADR-004, paso 2)."""
    throttle_classes = [ScopedRateThrottle, LoginUsuarioThrottle]
    throttle_scope = 'auth_login'
    # Solo JSON: un formulario de otra web no puede enviarlo sin CORS, así que no puede
    # abrir en el navegador de la víctima la sesión de la cuenta del atacante (login CSRF)
    parser_classes = [JSONParser]

    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        try:
            serializer.is_valid(raise_exception=True)
        except TokenError as e:
            raise InvalidToken(e.args[0])
        # Rota la clave de sesión y el token CSRF; si había otro usuario, la vacía antes
        django_login(request._request, serializer.user, backend='django.contrib.auth.backends.ModelBackend')
        return Response(serializer.validated_data, status=status.HTTP_200_OK)


@extend_schema(
    responses={200: RefrescoUsuarioActivoSerializer, 401: _401_TOKEN, 429: _429},
    parameters=[_RETRY_AFTER],
)
class ThrottledTokenRefreshView(TokenRefreshView):
    """Devuelve un access token y un refresh token nuevos; el refresh enviado queda
    anulado (rotación): guarda siempre el que llega en la respuesta. Con demasiadas
    peticiones desde la misma IP responde 429 con la cabecera Retry-After."""
    # Sin límite se pueden probar refresh tokens filtrados sin freno. Cuota propia
    # para no bloquear a quien acaba de fallar el login.
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth_refresh'


@extend_schema(
    request=TokenBlacklistSerializer,
    responses={
        200: OpenApiResponse(description='Sesión cerrada: el refresh queda anulado y la sesión de Django, cerrada'),
        400: OpenApiResponse(description='Falta el refresh token y no hay sesión de Django'),
        401: OpenApiResponse(description='Refresh token no válido, caducado o ya anulado'),
        403: OpenApiResponse(description='Cierre solo con la sesión de Django sin el token CSRF'),
        429: _429,
    },
    parameters=[_RETRY_AFTER],
)
class ThrottledLogoutView(TokenBlacklistView):
    """Cierra la sesión en el servidor: anula el refresh token enviado y cierra la sesión
    de Django. No exige el access token (puede haber caducado); el refresh es la
    credencial. El access sigue valiendo hasta que caduca. Sin refresh, cierra la sesión
    de Django si la hay, con el token CSRF (ADR-004, paso 2)."""
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth_logout'

    def post(self, request, *args, **kwargs):
        # Un cuerpo JSON que no es un objeto ([], null…) lo rechaza el serializer con 400
        datos = request.data if hasattr(request.data, 'get') else {}
        if not datos.get('refresh'):
            # El usuario de la cookie de sesión: las vistas de SimpleJWT no autentican y
            # DRF deja anónimo request._request.user
            if get_user(request._request).is_authenticated:
                # Sin esto, otra web podría cerrar la sesión del usuario
                SessionAuthentication().enforce_csrf(request)
                django_logout(request._request)
                return Response(status=status.HTTP_200_OK)
            return super().post(request, *args, **kwargs)  # 400: falta el refresh
        # Si el refresh no vale, salta la excepción y la sesión sigue abierta
        respuesta = super().post(request, *args, **kwargs)
        django_logout(request._request)
        return respuesta


class ValidarInvitacionView(APIView):
    """Comprueba una invitación de alta sin gastarla. POST y no GET: el token en la query
    quedaría en el log de acceso."""
    permission_classes = [AllowAny]
    # Público: un JWT viejo que mande el navegador no debe convertir la respuesta en un 401
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth_invitacion'

    @extend_schema(
        request=ValidarInvitacionSerializer,
        responses={
            200: inline_serializer('InvitacionValida', {'email': serializers.EmailField(allow_blank=True)}),
            400: OpenApiResponse(description='Invitación no válida, caducada o ya usada (mismo mensaje)'),
            429: _429,
        },
        parameters=[_RETRY_AFTER],
    )
    def post(self, request):
        serializer = ValidarInvitacionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        # Vacío si no es nominativa; si lo es, la pantalla de alta lo fija
        return Response({'email': serializer.invitacion_vigente.email})


class RegisterAdminView(APIView):
    """Alta de un administrador (cliente). Solo con una invitación de un solo uso."""
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth_register'

    @extend_schema(
        request=AdminRegisterSerializer,
        responses={
            201: inline_serializer('RegistroOk', {
                'detail': serializers.CharField(), 'username': serializers.CharField()}),
            400: OpenApiResponse(description='Datos no válidos o invitación no válida, caducada o ya usada'),
            429: _429,
        },
        parameters=[_RETRY_AFTER],
    )
    def post(self, request):
        serializer = AdminRegisterSerializer(data=request.data)
        if serializer.is_valid():
            user = cast(User, serializer.save())
            return Response(
                {"detail": "Cuenta creada correctamente.", "username": user.username},
                status=status.HTTP_201_CREATED,
            )
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class MeView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(responses=inline_serializer('Me', {'id': serializers.IntegerField(), 'username': serializers.CharField(), 'email': serializers.CharField(), 'role': serializers.CharField()}))
    def get(self, request):
        user = request.user
        return Response({
            "id": user.pk,
            "username": user.username,
            "email": user.email,
            "role": user.role,
        })


class OperariosView(APIView):
    """Lista y crea usuarios operario. Solo accesible para admins."""
    permission_classes = [IsAuthenticated]

    @extend_schema(responses=inline_serializer('OperarioItem', {'id': serializers.IntegerField(), 'username': serializers.CharField(), 'email': serializers.CharField(), 'nombre': serializers.CharField()}, many=True))
    def get(self, request):
        if not request.user.is_admin():
            return Response({"error": "Sin permisos."}, status=403)
        # Solo los suyos: los de otros clientes no se ven (ni sus emails)
        operarios = User.objects.filter(
            role=User.Role.OPERARIO, administrador=request.user, is_active=True,
        ).order_by("first_name", "username")
        data = [
            {
                "id": u.pk,
                "username": u.username,
                "email": u.email,
                "nombre": u.get_full_name() or u.username,
            }
            for u in operarios
        ]
        return Response(data)

    @extend_schema(request=OperarioCreateSerializer, responses={201: inline_serializer('OperarioCreado', {'id': serializers.IntegerField(), 'username': serializers.CharField(), 'nombre': serializers.CharField()})})
    def post(self, request):
        if not request.user.is_admin():
            return Response({"error": "Sin permisos."}, status=403)
        serializer = OperarioCreateSerializer(data=request.data)
        if serializer.is_valid():
            user = cast(User, serializer.save(administrador=request.user))
            return Response(
                {"id": user.pk, "username": user.username, "nombre": user.get_full_name() or user.username},
                status=status.HTTP_201_CREATED,
            )
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class OperarioDetailView(APIView):
    """Da de baja a un operario (lo desactiva, no lo borra). Solo accesible para admins."""
    permission_classes = [IsAuthenticated]

    @extend_schema(request=None, responses={204: None})
    def delete(self, request, pk):
        if not request.user.is_admin():
            return Response({"error": "Sin permisos."}, status=403)
        try:
            # Uno ajeno da 404 como uno inexistente: no se revela que existe
            user = User.objects.get(
                pk=pk, role=User.Role.OPERARIO, administrador=request.user, is_active=True,
            )
        except User.DoesNotExist:
            return Response({"error": "Operario no encontrado."}, status=404)
        # Baja, no borrado: sus inspecciones conservan quién las hizo (PDF y paquete probatorio).
        # Inactivo no inicia sesión, sus tokens dejan de valer y no puede refrescarlos
        user.is_active = False
        user.save(update_fields=['is_active'])
        return Response(status=status.HTTP_204_NO_CONTENT)


_BRAND = inline_serializer('Brand', {
    'display_name': serializers.CharField(allow_blank=True),
    'logo': serializers.CharField(allow_null=True, help_text='PNG como `data:image/png;base64,…`, o null'),
})


def _brand_data(user):
    brand = ClientBrand.objects.filter(user=user).first()
    logo = brand and brand.logo
    return {
        'display_name': brand.display_name if brand else '',
        'logo': 'data:image/png;base64,' + base64.b64encode(logo).decode('ascii') if logo else None,
    }


class _BrandBase(APIView):
    """Siempre sobre la marca de quien pregunta: no hay id que probar."""
    permission_classes = [IsAuthenticated, IsAdmin]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'brand'


class BrandView(_BrandBase):
    """Nombre y logotipo del cliente que salen en las actas que se generen desde ahora."""
    parser_classes = [JSONParser]

    @extend_schema(responses={200: _BRAND, 429: _429}, parameters=[_RETRY_AFTER])
    def get(self, request):
        return Response(_brand_data(request.user))

    @extend_schema(request=BrandNameSerializer, responses={200: _BRAND, 400: OpenApiResponse(description='Nombre no válido'), 429: _429}, parameters=[_RETRY_AFTER])
    def patch(self, request):
        serializer = BrandNameSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        if serializer.validated_data:
            ClientBrand.objects.update_or_create(user=request.user, defaults=serializer.validated_data)
        return Response(_brand_data(request.user))


class BrandLogoView(_BrandBase):
    parser_classes = [MultiPartParser]

    @extend_schema(
        request={'multipart/form-data': LogoUploadSerializer},
        responses={200: _BRAND, 400: OpenApiResponse(description='No es un PNG o JPG válido de hasta 2 MB'), 429: _429},
        parameters=[_RETRY_AFTER],
    )
    def put(self, request):
        serializer = LogoUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            logo = process_logo(serializer.validated_data['logo'])
        except InvalidLogo as exc:
            return Response({'logo': [str(exc)]}, status=status.HTTP_400_BAD_REQUEST)
        ClientBrand.objects.update_or_create(user=request.user, defaults={'logo': logo})
        return Response(_brand_data(request.user))

    @extend_schema(request=None, responses={204: None, 429: _429}, parameters=[_RETRY_AFTER])
    def delete(self, request):
        ClientBrand.objects.filter(user=request.user).update(logo=None, updated_at=timezone.now())
        return Response(status=status.HTTP_204_NO_CONTENT)
