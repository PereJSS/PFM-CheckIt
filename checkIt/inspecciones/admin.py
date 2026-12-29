from django import forms
from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.db import transaction

from .models import ChecklistInspeccion, Evidencia, Inspeccion
from .services.check_in_out import BASELINE_IN_USE, LOCKED_FIELDS, baseline_problem, is_baseline
from .services.checklist import faltas_para_completar
from .services.manifiesto import ManifiestoNoSellable, construir_manifiesto


class InspeccionAdminForm(forms.ModelForm):
    class Meta:
        model = Inspeccion
        fields = '__all__'

    def clean_kind(self):
        return self.cleaned_data.get('kind') or None

    def clean(self):
        datos = super().clean()
        # Las mismas reglas que la API. Completada, estos campos son de solo lectura y no llegan
        changed = set(LOCKED_FIELDS) & set(self.changed_data)
        if changed and datos.get('propiedad'):
            problem = baseline_problem(
                datos.get('kind'), datos.get('baseline'), datos['propiedad'].pk, self.instance.pk,
            )
            if problem:
                self.add_error('baseline', problem)
        if 'propiedad' in changed and self.instance.pk and is_baseline(self.instance.pk):
            self.add_error('propiedad', BASELINE_IN_USE)
        # La misma regla que la API: con checklist, no se completa con puntos pendientes.
        # Sin el bloqueo de la API: la ventana hasta el guardado es mínima y el admin, de uso raro
        completando = (
            self.instance.pk
            and datos.get('estado') == Inspeccion.Estado.COMPLETADA
            and self.instance.estado != Inspeccion.Estado.COMPLETADA
        )
        if completando:
            faltas = faltas_para_completar(self.instance.pk)
            if faltas:
                detalle = '; '.join(
                    f"{f['estancia']} · {f['texto']} ({'sin marcar' if f['motivo'] == 'sin_marcar' else 'falta foto'})"
                    for f in faltas[:5]
                )
                resto = f' y {len(faltas) - 5} más' if len(faltas) > 5 else ''
                self.add_error('estado', f'Faltan puntos del checklist: {detalle}{resto}.')
            else:
                # En seco: si no cabe en el formato sellado, error en el formulario y no un 500
                try:
                    construir_manifiesto(self.instance)
                except ManifiestoNoSellable:
                    self.add_error('estado', 'El checklist o las descripciones son demasiado largos '
                                             'para sellarlos: acorta las notas o las descripciones.')
        return datos


@admin.register(Inspeccion)
class InspeccionAdmin(admin.ModelAdmin):
    form = InspeccionAdminForm
    # Un desplegable cargaría las inspecciones de todos los clientes
    raw_id_fields = ('baseline',)

    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        return (*fields, *LOCKED_FIELDS) if _completada(obj) else fields

    def get_deleted_objects(self, objs, request):
        """Borrar la inspección entera sí se permite aunque esté completada: es un acto
        explícito y visible (el verificador pasa a dar 404), no un retoque silencioso de lo
        sellado como borrar una foto o el checklist sueltos. Lo que cuelga de ella y es de
        solo lectura (evidencias selladas, checklist) se borra con ella si el usuario tiene
        el permiso de borrar evidencias; la política de borrado la fijará la retención (E2)."""
        borrados, recuento, permisos, protegidos = super().get_deleted_objects(objs, request)
        evidencia_admin = self.admin_site._registry.get(Evidencia)
        # Sin obj: el permiso del modelo, no el bloqueo por estar sellada
        if evidencia_admin is not None and evidencia_admin.has_delete_permission(request):
            # perms_needed lleva el verbose_name de cada modelo sin permiso
            solo_lectura = {str(m._meta.verbose_name) for m in (Evidencia, ChecklistInspeccion)}
            permisos = {p for p in permisos if str(p) not in solo_lectura}
        return borrados, recuento, permisos, protegidos


def _completada(inspeccion):
    return inspeccion is not None and inspeccion.estado == Inspeccion.Estado.COMPLETADA


class EvidenciaAdminForm(forms.ModelForm):
    class Meta:
        model = Evidencia
        fields = '__all__'

    def clean_inspeccion(self):
        # Como la API: una inspección completada no admite evidencias nuevas (ni movidas)
        inspeccion = self.cleaned_data.get('inspeccion')
        if _completada(inspeccion):
            raise forms.ValidationError(
                'La inspección está completada: su manifiesto ya está congelado. Reábrela antes.'
            )
        return inspeccion


@admin.register(Evidencia)
class EvidenciaAdmin(admin.ModelAdmin):
    """ADR-005: con la inspección completada, la foto y lo que declaró el operario están en el
    manifiesto sellado. Cambiarlos o borrar la foto rompería la verificación: solo consulta."""

    form = EvidenciaAdminForm

    @staticmethod
    def _sellada(obj):
        return obj is not None and _completada(obj.inspeccion)

    def has_change_permission(self, request, obj=None):
        return not self._sellada(obj) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        # El borrado masivo también lo pregunta objeto a objeto
        return not self._sellada(obj) and super().has_delete_permission(request, obj)

    @staticmethod
    def _bloquear_abiertas(*inspeccion_ids):
        """El mismo bloqueo que la subida de fotos y el completado: si entre el formulario y
        el guardado alguien completó la inspección, el cambio no entra (iría fuera del sello)."""
        # En orden de pk: dos cambios cruzados no se esperan el uno al otro.
        # list(): bloquea todas las filas; un filter(estado=...) solo bloquearía las completadas
        estados = list(Inspeccion.objects.select_for_update().filter(
            pk__in=[i for i in inspeccion_ids if i],
        ).order_by('pk').values_list('estado', flat=True))
        if Inspeccion.Estado.COMPLETADA in estados:
            raise PermissionDenied('La inspección se ha completado: su manifiesto ya está sellado.')

    def save_model(self, request, obj, form, change):
        anterior = Evidencia.objects.filter(pk=obj.pk).values_list('inspeccion_id', flat=True).first()
        with transaction.atomic():
            self._bloquear_abiertas(obj.inspeccion_id, anterior)
            super().save_model(request, obj, form, change)

    def delete_model(self, request, obj):
        with transaction.atomic():
            self._bloquear_abiertas(obj.inspeccion_id)
            super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        with transaction.atomic():
            self._bloquear_abiertas(*queryset.values_list('inspeccion_id', flat=True).distinct())
            super().delete_queryset(request, queryset)


@admin.register(ChecklistInspeccion)
class ChecklistInspeccionAdmin(admin.ModelAdmin):
    """Solo consulta: es la copia fija de la plantilla; se cambia con la API (POST checklist)."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
