from django.db import migrations, models
from django.utils import timezone


def snapshot(apps, schema_editor):
    alias = schema_editor.connection.alias
    legacy = apps.get_model('core', 'PilotForwardReceipt').objects.using(alias)
    pending = apps.get_model('core', 'PilotUpgradeReceipt')
    rows = legacy.filter(expires_at__gt=timezone.now()).values('record_uid', 'state')
    batch = []
    for row in rows.iterator():
        batch.append(pending(**row))
        if len(batch) == 500:
            pending.objects.using(alias).bulk_create(batch)
            batch.clear()
    pending.objects.using(alias).bulk_create(batch)


class Migration(migrations.Migration):
    dependencies = [('core', '0059_powercontext_connection')]
    operations = [
        migrations.CreateModel(
            name='PilotUpgradeReceipt',
            fields=[
                ('record_uid', models.CharField(primary_key=True, max_length=64)),
                ('state', models.CharField(max_length=16)),
            ],
            options={'db_table': 'aivision_pilot_upgrade_receipt'},
        ),
        migrations.RunPython(snapshot, migrations.RunPython.noop),
    ]
