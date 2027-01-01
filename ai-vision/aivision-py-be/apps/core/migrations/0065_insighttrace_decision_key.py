from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0064_merge_insights_and_telemetry_import")]

    operations = [
        migrations.AddField(
            model_name="insighttrace",
            name="decision_key",
            field=models.CharField(db_index=True, max_length=64, null=True),
        ),
    ]
