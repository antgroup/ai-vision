from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0065_insighttrace_decision_key")]

    operations = [
        migrations.AddField(
            model_name="insight",
            name="node_model_connections",
            field=models.JSONField(default=dict),
        ),
    ]
