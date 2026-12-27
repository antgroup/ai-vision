from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('core', '0061_snapshot_pilot_receipts')]
    operations = [
        migrations.AddField(
            model_name='pilotupgradereceipt', name='http_decision', field=models.TextField(null=True),
        ),
    ]
