"""Private, manually saved answers. Deletion removes their content permanently."""

from django.db import models

from .user import generate_uuid


class TraceAssistantRun(models.Model):
    uuid = models.CharField(
        max_length=36, unique=True, editable=False, default=generate_uuid
    )
    user = models.ForeignKey("User", on_delete=models.CASCADE, db_constraint=False)
    space = models.ForeignKey("Space", on_delete=models.CASCADE, db_constraint=False)
    agent = models.ForeignKey("Agent", on_delete=models.CASCADE, db_constraint=False)
    datasource = models.ForeignKey(
        "DataSource", on_delete=models.CASCADE, db_constraint=False
    )
    scope = models.CharField(max_length=8)
    mode = models.CharField(max_length=8)
    state = models.CharField(max_length=16)
    question = models.TextField(max_length=1000)
    answer = models.TextField(max_length=4000)
    total_rows = models.PositiveBigIntegerField()
    citation_count = models.PositiveSmallIntegerField()
    elapsed_ms = models.PositiveIntegerField()
    helpful = models.BooleanField(null=True)
    gmt_create = models.DateTimeField(auto_now_add=True)
    gmt_modified = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "aivision_trace_assistant_run"
        ordering = ["-id"]
        indexes = [
            models.Index(
                fields=["user", "space", "agent", "datasource", "id"],
                name="idx_trace_assistant_owner",
            )
        ]
