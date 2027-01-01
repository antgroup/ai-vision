from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0066_insight_node_model_connections")]

    operations = [
        migrations.AddField(
            model_name="insight",
            name="pending_end_ms",
            field=models.PositiveBigIntegerField(null=True),
        ),
    ]
