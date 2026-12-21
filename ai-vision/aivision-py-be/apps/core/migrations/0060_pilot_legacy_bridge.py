from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('core', '0059_powercontext_connection')]
    operations = [
        migrations.CreateModel(
            name='PilotUpgradeReceipt',
            fields=[
                ('record_uid', models.CharField(primary_key=True, max_length=64, serialize=False)),
                ('state', models.CharField(max_length=16)),
                ('disposition', models.CharField(max_length=32, default='pending', db_index=True)),
            ],
            options={'db_table': 'aivision_pilot_upgrade_receipt'},
        ),
    ]
