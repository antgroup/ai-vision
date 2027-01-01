from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0067_insight_pending_end_ms")]

    operations = [
        migrations.AddField(
            model_name="insight",
            name="pending_decisions",
            field=models.JSONField(null=True),
        ),
    ]
