"""Private saved answers and separate AVA telemetry without question or answer text."""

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


class TraceAssistantTrace(models.Model):
    """One turn in the built-in AVA project, with independent browser and server spans."""

    space = models.ForeignKey("Space", on_delete=models.CASCADE, db_constraint=False)
    user = models.ForeignKey("User", on_delete=models.CASCADE, db_constraint=False)
    trace_id = models.CharField(max_length=32)
    session_id = models.CharField(max_length=32)
    turn = models.PositiveIntegerField()
    version = models.CharField(max_length=16, default="ava-v1")
    mode = models.CharField(max_length=8)
    scope = models.CharField(max_length=8)
    source = models.CharField(max_length=8, null=True)
    topic = models.CharField(max_length=16)
    state = models.CharField(max_length=16)
    total_rows = models.PositiveBigIntegerField()
    sample_rows = models.PositiveSmallIntegerField(null=True)
    citation_count = models.PositiveSmallIntegerField()
    elapsed_ms = models.PositiveIntegerField()
    attached = models.BooleanField()
    browser_steps = models.JSONField(null=True)
    server_steps = models.JSONField(null=True)
    server_state = models.CharField(max_length=16, null=True)
    server_summary = models.CharField(max_length=24, null=True)
    display_result = models.CharField(max_length=24, null=True)
    helpful = models.BooleanField(null=True)
    gmt_create = models.DateTimeField(auto_now_add=True, db_index=True)
    gmt_modified = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "aivision_trace_assistant_trace"
        ordering = ["-gmt_create", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["space", "trace_id"], name="uk_ava_space_trace"
            )
        ]
        indexes = [
            models.Index(fields=["space", "user", "gmt_create"], name="idx_ava_owner"),
            models.Index(fields=["space", "gmt_create"], name="idx_ava_space"),
            models.Index(fields=["space", "session_id"], name="idx_ava_session"),
        ]
