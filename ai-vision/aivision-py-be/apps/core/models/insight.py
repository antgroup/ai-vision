"""Question, schedule and classified evidence for one personal Agent."""

from django.db import models
from django.utils import timezone

from .user import generate_uuid


class Insight(models.Model):
    class Period(models.TextChoices):
        ROLLING = "rolling"
        YESTERDAY = "yesterday"
        PREVIOUS_WEEK = "previous_week"

    class Direction(models.TextChoices):
        USAGE = "usage"
        NEGATIVE = "negative"
        POSITIVE = "positive"

    class State(models.TextChoices):
        QUEUED = "queued"
        RUNNING = "running"
        ACTIVE = "active"
        PAUSED = "paused"
        COMPLETE = "complete"
        FAILED = "failed"

    uuid = models.CharField(max_length=36, unique=True, default=generate_uuid)
    space = models.ForeignKey("Space", on_delete=models.CASCADE, db_constraint=False)
    user = models.ForeignKey("User", on_delete=models.CASCADE, db_constraint=False)
    agent = models.ForeignKey("Agent", on_delete=models.CASCADE, db_constraint=False)
    question = models.CharField(max_length=500)
    direction = models.CharField(
        max_length=8, choices=Direction.choices, default=Direction.USAGE
    )
    model_connection_uuid = models.CharField(max_length=64)
    node_model_connections = models.JSONField(default=dict)
    # A null interval is a single batch.
    interval_minutes = models.PositiveSmallIntegerField(null=True)
    days = models.PositiveSmallIntegerField()
    period = models.CharField(
        max_length=16, choices=Period.choices, default=Period.ROLLING
    )
    time_zone = models.CharField(max_length=64, default="")
    # Freeze calendar bounds at submission so retries cannot switch reporting days.
    window_start_ms = models.PositiveBigIntegerField(null=True)
    window_end_ms = models.PositiveBigIntegerField(null=True)
    sample_size = models.PositiveSmallIntegerField()
    errors_only = models.BooleanField()
    record_execution = models.BooleanField(default=False)
    investigate = models.BooleanField(default=False)
    investigation = models.JSONField(default=dict)
    state = models.CharField(max_length=16, choices=State.choices, default=State.QUEUED)
    error = models.CharField(max_length=48, default="")
    # For running jobs the next eligible time is the lease expiry.
    due_at = models.DateTimeField(null=True, default=timezone.now, db_index=True)
    claim = models.UUIDField(null=True)
    through_ms = models.PositiveBigIntegerField(null=True)
    # Continuous checks keep this exclusive end until publication. Their start
    # is the published cursor, or this end minus the fixed initial lookback.
    pending_end_ms = models.PositiveBigIntegerField(null=True)
    # Private, validated outcomes for the current window only. Keyed by the
    # same scoped digest as published evidence, never by raw previews.
    pending_decisions = models.JSONField(null=True)
    matched = models.PositiveBigIntegerField(default=0)
    sampled = models.PositiveBigIntegerField(default=0)
    analyzed = models.PositiveBigIntegerField(default=0)
    categories = models.JSONField(default=list)
    summary = models.TextField(default="")
    summary_at = models.DateTimeField(null=True)
    gmt_create = models.DateTimeField(auto_now_add=True)
    gmt_modified = models.DateTimeField(auto_now=True)

    def connection_for(self, node: str) -> str:
        return self.node_model_connections.get(node, self.model_connection_uuid)

    class Meta:
        db_table = "aivision_insight"
        indexes = [
            models.Index(
                fields=["space", "user", "agent", "id"], name="idx_insight_owner"
            )
        ]


class InsightTrace(models.Model):
    """No prompt, raw inputs, outputs or credentials are retained here."""

    insight = models.ForeignKey(
        Insight, related_name="traces", on_delete=models.CASCADE, db_constraint=False
    )
    trace_id = models.CharField(max_length=128, db_index=True)
    start_ms = models.PositiveBigIntegerField()
    end_ms = models.PositiveBigIntegerField()
    is_error = models.BooleanField(null=True)
    duration_ms = models.FloatField(null=True)
    total_tokens = models.PositiveBigIntegerField(null=True)
    truncated = models.BooleanField()
    decision_key = models.CharField(max_length=64, null=True, db_index=True)
    # Empty for general topic analysis, which does not judge task completion.
    outcome = models.CharField(max_length=8, default="")
    reason = models.CharField(max_length=160, default="")
    comparison_id = models.CharField(max_length=128, default="")
    category = models.CharField(max_length=80)
    subcategory = models.CharField(max_length=80)

    class Meta:
        db_table = "aivision_insight_trace"
        indexes = [
            models.Index(fields=["insight", "start_ms"], name="idx_insight_time")
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["insight", "trace_id"], name="uk_insight_trace"
            )
        ]


class InsightRun(models.Model):
    """Private execution trace, separate from the Agent's sampled traces."""

    class State(models.TextChoices):
        RUNNING = "running"
        SUCCEEDED = "succeeded"
        FAILED = "failed"
        INTERRUPTED = "interrupted"

    insight = models.ForeignKey(
        Insight, related_name="runs", on_delete=models.CASCADE, db_constraint=False
    )
    trace_id = models.CharField(max_length=32, unique=True)
    started_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True)
    state = models.CharField(
        max_length=16, choices=State.choices, default=State.RUNNING
    )
    error = models.CharField(max_length=48, default="")
    matched = models.PositiveBigIntegerField(default=0)
    sampled = models.PositiveBigIntegerField(default=0)
    analyzed = models.PositiveBigIntegerField(default=0)
    spans = models.JSONField(default=list)

    class Meta:
        db_table = "aivision_insight_run"
        indexes = [models.Index(fields=["insight", "id"], name="idx_insight_run")]
