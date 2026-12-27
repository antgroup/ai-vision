from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0056_pilot_trace_evidence"),
    ]

    operations = [
        migrations.CreateModel(
            name="PilotHttpReceipt",
            fields=[
                ("uid", models.CharField(max_length=64, primary_key=True, serialize=False)),
                ("digest", models.CharField(max_length=64)),
                ("delivered", models.BooleanField(default=False)),
                ("partial_unknown", models.BooleanField(default=False)),
                ("attempt", models.UUIDField(null=True)),
                ("evidence_pending", models.BooleanField(default=False)),
                ("lease_until", models.DateTimeField(null=True)),
            ],
            options={"db_table": "aivision_pilot_http_receipt"},
        ),
    ]
