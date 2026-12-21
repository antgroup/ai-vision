from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [('core', '0061_import_pilot_receipts')]
    operations = [migrations.DeleteModel(name='PilotUpgradeReceipt')]
