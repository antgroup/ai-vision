from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0049_observation_key_cleanup_claim")]

    operations = [
        migrations.CreateModel(
            name="PilotToolEvidence",
            fields=[
                (
                    "fingerprint",
                    models.CharField(max_length=64, primary_key=True, serialize=False),
                ),
                ("value", models.CharField(max_length=256, null=True)),
                ("observed_ns", models.PositiveBigIntegerField()),
                ("expires_at", models.DateTimeField(db_index=True)),
            ],
            options={"db_table": "aivision_pilot_tool_evidence"},
        )
    ]
