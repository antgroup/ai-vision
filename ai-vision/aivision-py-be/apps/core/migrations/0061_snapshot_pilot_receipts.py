from django.db import migrations
from django.db.migrations.recorder import MigrationRecorder
from django.db.models import Exists, OuterRef


def snapshot(apps, schema_editor):
    connection = schema_editor.connection
    cutoff = MigrationRecorder(connection).migration_qs.get(
        app='core', name='0060_pilot_legacy_bridge',
    ).applied
    source = apps.get_model('core', 'PilotForwardReceipt').objects.using(connection.alias)
    target = apps.get_model('core', 'PilotUpgradeReceipt').objects.using(connection.alias)
    active = source.filter(expires_at__gt=cutoff)
    target.filter(disposition='pending').delete()
    with connection.cursor() as cursor:
        cursor.execute(
            'INSERT INTO aivision_pilot_upgrade_receipt (record_uid, state, disposition) '
            'SELECT record_uid, state, %s FROM aivision_pilot_forward_receipt WHERE expires_at > %s',
            ['pending', connection.ops.adapt_datetimefield_value(cutoff)],
        )
    match = target.filter(record_uid=OuterRef('record_uid'), state=OuterRef('state'))
    if active.count() != target.count() or active.filter(~Exists(match)).exists():
        raise RuntimeError('Incomplete Pilot snapshot; keep workers stopped and retry')


class Migration(migrations.Migration):
    dependencies = [('core', '0060_pilot_legacy_bridge')]
    operations = [migrations.RunPython(snapshot, migrations.RunPython.noop, atomic=True)]
