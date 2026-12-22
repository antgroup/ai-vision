from django.db import models

from .user import generate_uuid


class SourceTraceIDField(models.CharField):
    """Store exact UTF-8 source IDs on OceanBase and seekdb, with a string API."""

    def db_type(self, connection):
        if connection.vendor == "mysql":
            # seekdb uses PAD SPACE semantics for its UTF-8 binary collation.
            return f"varbinary({self.max_length * 4})"
        return super().db_type(connection)

    def get_db_prep_value(self, value, connection, prepared=False):
        value = super().get_db_prep_value(value, connection, prepared)
        if value is not None and connection.vendor == "mysql":
            return value.encode("utf-8")
        return value

    def from_db_value(self, value, expression, connection):
        if isinstance(value, (bytes, bytearray, memoryview)):
            return bytes(value).decode("utf-8")
        return value


class TelemetryImportJob(models.Model):
    class CredentialSource(models.TextChoices):
        MANUAL = "manual"
        SPACE_DATASOURCE = "space_datasource"

    class State(models.TextChoices):
        DRAFT = "draft"
        READY = "ready"
        QUEUED = "queued"
        RUNNING = "running"
        PAUSING = "pausing"
        PAUSED = "paused"
        CANCELLING = "cancelling"
        CANCELLED = "cancelled"
        COMPLETED = "completed"
        COMPLETED_WITH_ERRORS = "completed_with_errors"
        FAILED = "failed"
        CLOSED = "closed"

    uuid = models.CharField(
        max_length=36, unique=True, editable=False, default=generate_uuid
    )
    space = models.ForeignKey(
        "Space",
        on_delete=models.CASCADE,
        related_name="telemetry_import_jobs",
        db_constraint=False,
    )
    target_agent = models.ForeignKey(
        "Agent", on_delete=models.RESTRICT, db_constraint=False
    )
    creator = models.ForeignKey(
        "User", on_delete=models.SET_NULL, null=True, blank=True, db_constraint=False
    )
    source_type = models.CharField(max_length=32)
    credential_source = models.CharField(
        max_length=32, choices=CredentialSource.choices
    )
    source_datasource_id = models.BigIntegerField(null=True, blank=True)
    source_host = models.CharField(max_length=512)
    source_project_id = models.CharField(max_length=256)
    source_project_name = models.CharField(max_length=256, blank=True)
    source_namespace = models.JSONField(default=dict)
    source_config = models.JSONField(default=dict, blank=True)
    credentials_ciphertext = models.TextField(blank=True, default="")
    window_from = models.DateTimeField()
    window_to = models.DateTimeField()
    rate_limit_rps = models.FloatField()
    source_request_not_before = models.DateTimeField(null=True, blank=True)
    mapping_version = models.PositiveSmallIntegerField(default=1)
    id_scheme = models.PositiveSmallIntegerField(default=1)
    state = models.CharField(max_length=32, choices=State.choices, default=State.DRAFT)
    lease_owner = models.CharField(max_length=128, blank=True, default="")
    lease_expires_at = models.DateTimeField(null=True, blank=True, db_index=True)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    preflight_result = models.JSONField(default=dict, blank=True)
    counters = models.JSONField(default=dict, blank=True)
    report_summary = models.JSONField(default=dict, blank=True)
    last_error_code = models.CharField(max_length=64, blank=True, default="")
    last_error_message = models.TextField(blank=True, default="")
    finished_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    journal_pruned_at = models.DateTimeField(null=True, blank=True)
    gmt_create = models.DateTimeField(auto_now_add=True)
    gmt_modified = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "aivision_telemetry_import_job"
        indexes = [
            models.Index(fields=["space", "state"], name="idx_ti_job_space_state"),
            models.Index(
                fields=["state", "lease_expires_at"], name="idx_ti_job_state_lease"
            ),
        ]


class TelemetryImportStage(models.Model):
    class State(models.TextChoices):
        PENDING = "pending"
        DISCOVERING = "discovering"
        DISCOVERED = "discovered"
        SPLIT = "split"
        FETCHING = "fetching"
        COMPLETED = "completed"
        FAILED = "failed"
        SKIPPED = "skipped"

    job = models.ForeignKey(
        TelemetryImportJob,
        on_delete=models.CASCADE,
        related_name="stages",
        db_constraint=False,
    )
    stage_from = models.DateTimeField()
    stage_to = models.DateTimeField()
    state = models.CharField(
        max_length=16, choices=State.choices, default=State.PENDING
    )
    cursor = models.TextField(blank=True, default="")
    discovered_count = models.PositiveIntegerField(default=0)
    fetched_count = models.PositiveIntegerField(default=0)
    verified_count = models.PositiveIntegerField(default=0)
    failed_count = models.PositiveIntegerField(default=0)
    gmt_create = models.DateTimeField(auto_now_add=True)
    gmt_modified = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "aivision_telemetry_import_stage"
        indexes = [
            models.Index(fields=["job", "stage_from"], name="idx_ti_stage_job_from")
        ]


class TelemetryImportTrace(models.Model):
    class DeliveryState(models.TextChoices):
        DISCOVERED = "discovered"
        PENDING_DISPATCH = "pending_dispatch"
        ACCEPTED_UNVERIFIED = "accepted_unverified"
        DELIVERY_UNCERTAIN = "delivery_uncertain"
        VERIFIED = "verified"
        ALREADY_PRESENT = "already_present"
        SOURCE_FAILED = "source_failed"
        SOURCE_CHANGED = "source_changed"
        REJECTED = "rejected"
        PARTIALLY_REJECTED = "partially_rejected"
        SPAN_TOO_LARGE = "span_too_large"
        VERIFICATION_LIMIT_EXCEEDED = "verification_limit_exceeded"
        ID_COLLISION = "id_collision"
        TRACE_WITHOUT_OBSERVATIONS = "trace_without_observations"
        ABSENT_AFTER_WRITE = "absent_after_write"
        VERIFY_MISMATCH = "verify_mismatch"

    job = models.ForeignKey(
        TelemetryImportJob,
        on_delete=models.CASCADE,
        related_name="traces",
        db_constraint=False,
    )
    stage = models.ForeignKey(
        TelemetryImportStage,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        db_constraint=False,
    )
    source_trace_id = SourceTraceIDField(max_length=255)
    mapped_trace_id = models.CharField(max_length=32)
    mapped_session_id = models.CharField(
        max_length=256, blank=True, default="", db_index=True
    )
    source_observation_count = models.PositiveIntegerField(null=True, blank=True)
    expected_span_count = models.PositiveIntegerField(null=True, blank=True)
    expected_start_ns = models.BigIntegerField(null=True, blank=True)
    expected_end_ns = models.BigIntegerField(null=True, blank=True)
    observed_start_ns = models.BigIntegerField(null=True, blank=True)
    observed_end_ns = models.BigIntegerField(null=True, blank=True)
    payload_digest = models.CharField(max_length=64, blank=True, default="")
    verification_expectation = models.JSONField(default=dict, blank=True)
    part_manifest = models.JSONField(default=list, blank=True)
    source_completeness = models.CharField(max_length=32, blank=True, default="")
    delivery_state = models.CharField(
        max_length=32, choices=DeliveryState.choices, default=DeliveryState.DISCOVERED
    )
    attempts = models.PositiveIntegerField(default=0)
    error_category = models.CharField(max_length=64, blank=True, default="")
    verified_at = models.DateTimeField(null=True, blank=True)
    gmt_create = models.DateTimeField(auto_now_add=True)
    gmt_modified = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "aivision_telemetry_import_trace"
        constraints = [
            models.UniqueConstraint(
                fields=["job", "source_trace_id"], name="uk_ti_trace_job_source"
            ),
            models.UniqueConstraint(
                fields=["job", "mapped_trace_id"], name="uk_ti_trace_job_mapped"
            ),
        ]
        indexes = [
            models.Index(
                fields=["job", "delivery_state", "id"], name="idx_ti_trace_job_state_pk"
            )
        ]
