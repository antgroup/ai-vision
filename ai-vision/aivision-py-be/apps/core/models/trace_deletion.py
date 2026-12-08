import uuid

from django.db import models


class TraceDeletionCommand(models.Model):
    class Phase(models.TextChoices):
        PENDING = "pending"
        PREPARED = "prepared"
        COMMITTED = "committed"
        WITHDRAWN = "withdrawn"
        CANCELING = "canceling"
        COMPLETE = "complete"
        REJECTED = "rejected"

    request_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    space_id_at_admission = models.PositiveBigIntegerField()
    agent_id_at_admission = models.PositiveBigIntegerField()
    actor_key_id = models.PositiveBigIntegerField()
    org_uuid = models.CharField(max_length=255)
    space_uuid = models.CharField(max_length=36)
    agent_uuid = models.CharField(max_length=36)
    storage_url = models.CharField(max_length=512)
    diagnosis_url = models.CharField(max_length=512)
    trace_ids = models.JSONField(default=list)
    sources = models.JSONField(default=list)
    receipt_ids = models.JSONField(null=True)
    legacy_session_ids = models.JSONField(default=list)
    submitted_count = models.PositiveIntegerField()
    phase = models.CharField(
        max_length=16, choices=Phase.choices, default=Phase.PENDING
    )
    rejection_code = models.CharField(max_length=32, default="", blank=True)
    driver_token = models.UUIDField(null=True)
    driver_until = models.DateTimeField(null=True, db_index=True)
    gmt_create = models.DateTimeField(auto_now_add=True)
    gmt_modified = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "aivision_trace_deletion_command"
        indexes = [
            models.Index(fields=["phase", "id"], name="idx_trace_delete_phase"),
        ]


class TraceDeleteQuota(models.Model):
    """One fixed-window counter per Space or key across backend replicas."""

    scope = models.CharField(max_length=48, primary_key=True)
    window = models.PositiveBigIntegerField(default=0)
    requests = models.PositiveIntegerField(default=0)
    submitted = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "aivision_trace_delete_quota"


class NativeTraceWriter(models.Model):
    """Fence control-plane writers locally before releasing their storage admission."""

    writer_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    org_uuid = models.CharField(max_length=255)
    space_uuid = models.CharField(max_length=36)
    agent_uuid = models.CharField(max_length=36)
    storage_url = models.CharField(max_length=512)
    active_until = models.DateTimeField(db_index=True)
    stopped = models.BooleanField(default=False)

    class Meta:
        db_table = "aivision_native_trace_writer"
