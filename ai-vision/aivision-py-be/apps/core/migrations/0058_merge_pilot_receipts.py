from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0057_merge_0056_pilot_forward_receipt_0056_pilot_trace_evidence"),
        ("core", "0057_pilot_http_receipt"),
    ]

    operations = [
        migrations.AddField(
            model_name="pilothttpreceipt",
            name="permanently_rejected",
            field=models.BooleanField(default=False),
        ),
    ]
