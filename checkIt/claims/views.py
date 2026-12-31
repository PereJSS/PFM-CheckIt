import logging

from django.db import transaction
from django.db.models import DecimalField, Sum, Value
from django.db.models.functions import Coalesce
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema, extend_schema_view
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

from inspecciones.models import Inspeccion, PuntoInspeccion
from inspecciones.services.almacen import StorageUnavailable
from inspecciones.services.comparison import sealed_points
from users.permissions import IsAdmin

from .files import InvalidDocument, drop_files, open_document, read_document, store_document
from .models import Claim, ClaimDocument, ClaimItem, ClaimSequence
from .serializers import (
    ClaimDocumentSerializer, ClaimItemSerializer, ClaimSerializer, ClaimSummarySerializer, DocumentUploadSerializer, SealedDamageSerializer,
)

logger = logging.getLogger(__name__)

MAX_ITEMS = 100
MAX_DOCUMENTS = 5
# Cada corrección copia todos los daños
MAX_CLAIMS = 20

ISSUED = 'La reclamación ya está emitida: para cambiarla, corrígela y se creará otra versión.'
NOT_CURRENT = 'La inspección se ha reabierto desde que se abrió esta reclamación: prepara otra.'


class Conflict(APIException):
    """409 con el cuerpo {"error": …} de las demás vistas. Lanzarla deshace la transacción."""
    status_code = status.HTTP_409_CONFLICT

    def __init__(self, message):
        super().__init__({'error': message})


def _damages(inspeccion):
    return [p for p in sealed_points(inspeccion) if p.result == PuntoInspeccion.Resultado.DANO]


_id = OpenApiParameter('id', OpenApiTypes.INT, OpenApiParameter.PATH)
_item = OpenApiParameter('item_id', OpenApiTypes.INT, OpenApiParameter.PATH)
_document = OpenApiParameter('document_id', OpenApiTypes.INT, OpenApiParameter.PATH)
_400 = OpenApiResponse(description='Datos no válidos')
_404 = OpenApiResponse(description='No existe o es de otro cliente')
_409 = OpenApiResponse(description='El estado de la reclamación o de la inspección no lo permite')
_503 = OpenApiResponse(description='El almacén de archivos no responde')


@extend_schema_view(
    list=extend_schema(
        summary='Reclamaciones del administrador, sin sus daños', responses={200: ClaimSummarySerializer(many=True)},
        parameters=[OpenApiParameter('inspeccion', OpenApiTypes.INT, description='Solo las de esa inspección')],
    ),
    retrieve=extend_schema(parameters=[_id], responses={200: ClaimSerializer, 404: _404}),
)
class ClaimViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """Reclamaciones de daños de una salida completada (ADR-009). Solo el administrador."""
    serializer_class = ClaimSerializer
    permission_classes = [IsAuthenticated, IsAdmin]
    parser_classes = [JSONParser]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'claims'
    lookup_value_regex = '[0-9]{1,18}'

    def get_queryset(self):  # type: ignore[override]
        claims = Claim.objects.filter(inspeccion__propiedad__owner=self.request.user)
        # Los manifiestos pesan, y aquí solo hace falta la raíz
        claims = claims.select_related('inspeccion').defer('inspeccion__manifiesto', 'inspeccion__manifiestos_anteriores')
        if self.action == 'list':
            return claims.annotate(total=Coalesce(Sum('items__cost'), Value(0), output_field=DecimalField()))
        return claims.prefetch_related('items__documents')

    def get_serializer_class(self):
        return ClaimSummarySerializer if self.action == 'list' else super().get_serializer_class()

    def filter_queryset(self, queryset):
        inspeccion = self.request.query_params.get('inspeccion')
        if self.action != 'list' or inspeccion is None:
            return queryset
        if not (inspeccion.isascii() and inspeccion.isdigit() and len(inspeccion) <= 18):
            raise ValidationError({'inspeccion': ['Debe ser un id numérico.']})
        return queryset.filter(inspeccion_id=int(inspeccion))

    def _locked(self, draft=True):
        """La reclamación bloqueada hasta el final de la transacción: dos cambios a la vez no se
        saltan los máximos ni tocan una que se acaba de emitir."""
        # of: sin él, PostgreSQL bloquea también la inspección y la propiedad del filtro
        claims = Claim.objects.select_for_update(of=('self',)).filter(
            inspeccion__propiedad__owner=self.request.user)
        claim = get_object_or_404(claims, pk=self.kwargs['pk'])
        if draft and claim.status != Claim.Status.DRAFT:
            raise Conflict(ISSUED)
        return claim

    def _inspection(self, pk):
        """La inspección bloqueada: no se reabre ni se abre otra reclamación mientras tanto."""
        inspections = Inspeccion.objects.select_for_update(of=('self',), no_key=True)
        return get_object_or_404(inspections, pk=pk, propiedad__owner=self.request.user)

    def _response(self, pk, code=status.HTTP_200_OK):
        return Response(self.get_serializer(self.get_queryset().get(pk=pk)).data, status=code)

    @extend_schema(
        summary='Abre un borrador para una salida completada', responses={201: ClaimSerializer, 400: _400, 409: _409},
    )
    def create(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with transaction.atomic():
            inspeccion = self._inspection(data['inspeccion'].pk)
            if inspeccion.estado != Inspeccion.Estado.COMPLETADA or not inspeccion.manifiesto_raiz:
                raise Conflict('La inspección no está completada.')
            if inspeccion.kind != Inspeccion.Kind.CHECK_OUT:
                raise Conflict('Solo se reclaman los daños de una salida.')
            if not _damages(inspeccion):
                raise Conflict('La inspección no tiene ningún daño sellado en su checklist.')
            claim = self._new_version(inspeccion, data.get('guest_checkout_date'))
        return self._response(claim.pk, status.HTTP_201_CREATED)

    def _new_version(self, inspeccion, checkout_date):
        claims = Claim.objects.filter(inspeccion=inspeccion)
        if claims.filter(status=Claim.Status.DRAFT).exists():
            raise Conflict('La inspección ya tiene una reclamación en borrador.')
        if claims.count() >= MAX_CLAIMS:
            raise Conflict(f'Una inspección no puede tener más de {MAX_CLAIMS} reclamaciones: borra alguna.')
        # Con la inspección bloqueada: nadie más toca el número
        sequence, _ = ClaimSequence.objects.get_or_create(inspeccion=inspeccion)
        sequence.last += 1
        sequence.save(update_fields=['last'])
        return Claim.objects.create(
            inspeccion=inspeccion, version=sequence.last, root=inspeccion.manifiesto_raiz, guest_checkout_date=checkout_date,
        )

    @extend_schema(
        summary='Cambia el día de salida del huésped', parameters=[_id],
        responses={200: ClaimSerializer, 400: _400, 404: _404, 409: _409},
    )
    def partial_update(self, request, pk=None):
        with transaction.atomic():
            claim = self._locked()
            serializer = self.get_serializer(claim, data=request.data, partial=True)
            serializer.is_valid(raise_exception=True)
            if 'guest_checkout_date' in serializer.validated_data:
                claim.guest_checkout_date = serializer.validated_data['guest_checkout_date']
                claim.save(update_fields=['guest_checkout_date'])
        return self._response(claim.pk)

    @extend_schema(
        summary='Borra la reclamación y sus documentos, también si está emitida', parameters=[_id],
        responses={204: None, 404: _404},
    )
    def destroy(self, request, pk=None):
        with transaction.atomic():
            claim = self._locked(draft=False)
            files = list(ClaimDocument.objects.filter(item__claim=claim).values_list('file', flat=True))
            claim.delete()
            drop_files(files)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @extend_schema(
        summary='Daños sellados que se pueden reclamar', parameters=[_id], filters=False,
        responses={200: SealedDamageSerializer(many=True), 404: _404, 409: _409},
    )
    @action(detail=True, methods=['get'], pagination_class=None)
    def damages(self, request, pk=None):
        claim = self.get_object()
        self._check_root(claim, claim.inspeccion)
        return Response([
            {'point_id': p.point_id, 'room': p.room, 'text': p.text, 'photos': len(p.photos)}
            for p in _damages(claim.inspeccion)
        ])

    @staticmethod
    def _check_root(claim, inspeccion):
        if inspeccion.manifiesto_raiz != claim.root:
            raise Conflict(NOT_CURRENT)

    @extend_schema(
        summary='Emite la reclamación: ya no se podrá editar', parameters=[_id], request=None,
        responses={200: ClaimSerializer, 404: _404, 409: _409},
    )
    @action(detail=True, methods=['post'])
    def issue(self, request, pk=None):
        inspeccion_id = self.get_object().inspeccion_id
        with transaction.atomic():
            inspeccion = self._inspection(inspeccion_id)
            claim = self._locked()
            self._check_root(claim, inspeccion)
            if not inspeccion.manifiesto_tsa_token:
                raise Conflict('La inspección aún no tiene su sello de tiempo: inténtalo en unos minutos.')
            if claim.guest_checkout_date is None:
                raise Conflict('Falta el día de salida del huésped.')
            items = list(claim.items.all())
            if not items:
                raise Conflict('La reclamación no tiene ningún daño.')
            if any(not item.cause or item.cost is None or not item.cost_basis for item in items):
                raise Conflict('A algún daño le falta la causa o el coste.')
            claim.status, claim.issued_at = Claim.Status.ISSUED, timezone.now()
            claim.save(update_fields=['status', 'issued_at'])
        return self._response(claim.pk)

    @extend_schema(
        summary='Crea un borrador nuevo a partir de una emitida', parameters=[_id], request=None,
        responses={201: ClaimSerializer, 404: _404, 409: _409},
    )
    @action(detail=True, methods=['post'])
    def correct(self, request, pk=None):
        inspeccion_id = self.get_object().inspeccion_id
        with transaction.atomic():
            inspeccion = self._inspection(inspeccion_id)
            claim = self._locked(draft=False)
            if claim.status != Claim.Status.ISSUED:
                raise Conflict('La reclamación está en borrador: edítala directamente.')
            self._check_root(claim, inspeccion)
            draft = self._new_version(inspeccion, claim.guest_checkout_date)
            for item in claim.items.prefetch_related('documents'):
                documents = [d for d in item.documents.all() if not d.erased_at]
                item.pk, item.claim, item._state.adding = None, draft, True
                item.save()
                for document in documents:
                    # La fila es otra; el archivo, el mismo
                    document.pk, document.item, document._state.adding = None, item, True
                    document.save()
        return self._response(draft.pk, status.HTTP_201_CREATED)

    @extend_schema(
        summary='Añade un daño sellado', parameters=[_id], request=ClaimItemSerializer,
        responses={201: ClaimItemSerializer, 400: _400, 404: _404, 409: _409},
    )
    @action(detail=True, methods=['post'], serializer_class=ClaimItemSerializer)
    def items(self, request, pk=None):
        serializer = self.get_serializer(data=request.data)
        with transaction.atomic():
            claim = self._locked()
            serializer.is_valid(raise_exception=True)
            self._check_root(claim, claim.inspeccion)
            if claim.items.count() >= MAX_ITEMS:
                raise Conflict(f'Una reclamación no puede tener más de {MAX_ITEMS} daños.')
            serializer.save(claim=claim, **self._sealed_text(claim, serializer.validated_data['point_id']))
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    @staticmethod
    def _sealed_text(claim, point_id):
        for point in _damages(claim.inspeccion):
            if point.point_id == point_id:
                return {'room': point.room, 'text': point.text}
        raise ValidationError({'point_id': ['No es un daño sellado de esta inspección.']})

    @extend_schema(
        methods=['PATCH'], summary='Cambia un daño', parameters=[_id, _item], request=ClaimItemSerializer,
        responses={200: ClaimItemSerializer, 400: _400, 404: _404, 409: _409},
    )
    @extend_schema(
        methods=['DELETE'], summary='Quita un daño y sus documentos', parameters=[_id, _item],
        responses={204: None, 404: _404, 409: _409},
    )
    @action(detail=True, methods=['patch', 'delete'], url_path=r'items/(?P<item_id>[0-9]{1,18})',
            serializer_class=ClaimItemSerializer)
    def item(self, request, pk=None, item_id=None):
        with transaction.atomic():
            claim = self._locked()
            item = get_object_or_404(ClaimItem, pk=item_id, claim=claim)
            if request.method == 'DELETE':
                files = list(item.documents.values_list('file', flat=True))
                item.delete()
                drop_files(files)
                return Response(status=status.HTTP_204_NO_CONTENT)
            serializer = self.get_serializer(item, data=request.data, partial=True)
            serializer.is_valid(raise_exception=True)
            extra = {}
            if serializer.validated_data.get('point_id', item.point_id) != item.point_id:
                self._check_root(claim, claim.inspeccion)
                extra = self._sealed_text(claim, serializer.validated_data['point_id'])
            serializer.save(**extra)
        return Response(serializer.data)

    @extend_schema(
        summary='Adjunta una factura o un presupuesto (PDF, JPG o PNG, hasta 10 MB)', parameters=[_id, _item],
        request={'multipart/form-data': DocumentUploadSerializer},
        responses={201: ClaimDocumentSerializer, 400: _400, 404: _404, 409: _409, 503: _503},
    )
    @action(detail=True, methods=['post'], url_path=r'items/(?P<item_id>[0-9]{1,18})/documents',
            parser_classes=[MultiPartParser], throttle_scope='claim_documents',
            serializer_class=ClaimDocumentSerializer)
    def documents(self, request, pk=None, item_id=None):
        item = get_object_or_404(ClaimItem.objects.select_related('claim'), pk=item_id, claim=self.get_object())
        upload = DocumentUploadSerializer(data=request.data)
        upload.is_valid(raise_exception=True)
        self._check_room(item)
        file = upload.validated_data['file']
        try:
            document = ClaimDocument(item=item, kind=upload.validated_data['kind'], **read_document(file))
        except InvalidDocument as e:
            raise ValidationError({'file': [str(e)]}) from e
        # Antes de bloquear, como las fotos: con el almacén lento, los demás cambios no esperan
        try:
            store_document(document, file)
        except StorageUnavailable as e:
            return Response({'error': str(e)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        saving = False
        try:
            with transaction.atomic():
                claim = self._locked()
                self._check_room(get_object_or_404(ClaimItem.objects.select_related('claim'), pk=item.pk, claim=claim))
                saving = True
                document.save()
        except Exception:
            if saving:
                # Con un corte en el commit, la fila pudo quedar escrita: el archivo no se borra
                logger.warning('Documento %s subido sin confirmar que se guardó', document.file.name)
            else:
                drop_files([document.file.name])
            raise
        return Response(self.get_serializer(document).data, status=status.HTTP_201_CREATED)

    @staticmethod
    def _check_room(item):
        if item.claim.status != Claim.Status.DRAFT:
            raise Conflict(ISSUED)
        if item.documents.count() >= MAX_DOCUMENTS:
            raise Conflict(f'Un daño no puede tener más de {MAX_DOCUMENTS} documentos.')

    @extend_schema(
        methods=['GET'], summary='Descarga el documento original', parameters=[_id, _document],
        responses={(200, 'application/octet-stream'): OpenApiTypes.BINARY, 404: _404, 503: _503},
    )
    @extend_schema(
        methods=['DELETE'], parameters=[_id, _document], responses={204: None, 404: _404},
        summary='Borra el documento de todas las versiones; en las emitidas queda solo su huella',
    )
    @action(detail=True, methods=['get', 'delete'], url_path=r'documents/(?P<document_id>[0-9]{1,18})',
            serializer_class=ClaimDocumentSerializer)
    def document(self, request, pk=None, document_id=None):
        documents = ClaimDocument.objects.filter(erased_at__isnull=True).select_related('item__claim')
        if request.method == 'DELETE':
            inspeccion_id = self.get_object().inspeccion_id
            with transaction.atomic():
                # Con la inspección bloqueada no se emite ni se corrige: nadie copia el documento
                self._inspection(inspeccion_id)
                document = get_object_or_404(documents, pk=document_id, item__claim=self._locked(draft=False))
                name = document.file.name
                copies = ClaimDocument.objects.filter(file=name)
                copies.filter(item__claim__status=Claim.Status.DRAFT).delete()
                copies.update(file='', filename='', erased_at=timezone.now())
                drop_files([name])
            return Response(status=status.HTTP_204_NO_CONTENT)
        document = get_object_or_404(documents, pk=document_id, item__claim=self.get_object())
        try:
            stored = open_document(document)
        except StorageUnavailable as e:
            return Response({'error': str(e)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        if stored is None:
            return Response({'error': 'El archivo ya no está en el almacén.'}, status=status.HTTP_404_NOT_FOUND)
        # Siempre como adjunto: lo subió un usuario y no se debe abrir en el dominio de la API
        response = FileResponse(
            stored, as_attachment=True, filename=document.filename, content_type='application/octet-stream',
        )
        response['X-Content-Type-Options'] = 'nosniff'
        response['Cache-Control'] = 'private, no-store'
        return response
