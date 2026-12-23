from django.db import migrations

CHECKOUT = 'reservation.checkout'


def trim_event_data(apps, schema_editor):
    """
    Los eventos guardaban todo lo que mandaba el PMS (podía incluir datos del huésped).
    Deja solo property_id en los check-outs y nada en el resto. No se puede deshacer.
    """
    WebhookEvent = apps.get_model('integraciones', 'WebhookEvent')
    for pk, tipo, payload in WebhookEvent.objects.values_list('pk', 'tipo', 'payload').iterator(chunk_size=500):
        data = payload.get('data') if isinstance(payload, dict) else None
        keep = tipo == CHECKOUT and isinstance(data, dict) and 'property_id' in data
        trimmed = {'data': {'property_id': data['property_id']} if keep else {}}
        if payload != trimmed:
            WebhookEvent.objects.filter(pk=pk).update(payload=trimmed)


class Migration(migrations.Migration):

    dependencies = [
        ('integraciones', '0006_secuencia_unica_por_destino'),
    ]

    operations = [
        migrations.RunPython(trim_event_data, migrations.RunPython.noop),
    ]
