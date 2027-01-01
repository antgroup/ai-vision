"""Reuse published outcomes only while their scoped evidence still exists."""

import json
from collections.abc import Iterable

import requests
from django.conf import settings
from django.utils.crypto import salted_hmac

from apps.core.models import Agent, Insight, InsightTrace

from .insight_analysis import InsightAnalysisError


def assessor_revision(job: Insight) -> str:
    """Identify the effective inference route without retaining connection details."""
    uuid = job.connection_for("assess")
    try:
        response = requests.get(
            settings.AGENTLENS_BASE_URL.rstrip("/")
            + f"/api/v1/model-connection/{uuid}",
            headers={"x-antmonitor-token": settings.AGENTLENS_TOKEN},
            timeout=(5, 15),
            allow_redirects=False,
        )
        if response.status_code != 200:
            raise InsightAnalysisError("model_unavailable")
        connection = response.json()
    except (requests.RequestException, ValueError):
        raise InsightAnalysisError("model_unavailable") from None
    if (
        not isinstance(connection, dict)
        or connection.get("space_uuid") != job.space.uuid
        or connection.get("uuid") != uuid
        or any(
            not isinstance(connection.get(key), str) or not connection[key].strip()
            for key in ("endpoint", "model_name")
        )
    ):
        raise InsightAnalysisError("model_unavailable")
    # Names, validation results and modification times change independently of
    # inference. Credentials remain private to the connection service.
    return salted_hmac(
        "aivision.insight.assessor.v1",
        json.dumps([connection["endpoint"], connection["model_name"]]),
        algorithm="sha256",
    ).hexdigest()


def decision_key(job: Insight, sample: dict, *, revision: str) -> str:
    """Version the judgment contract independently of report filters and grouping."""
    snapshot = [
        job.space_id,
        job.user_id,
        job.agent_id,
        job.connection_for("assess"),
        revision,
        sample["trace_id"],
        sample.get("input"),
        sample.get("output"),
        bool(sample.get("truncated")),
        sample.get("is_error"),
    ]
    return salted_hmac(
        "aivision.insight.decision.v9",
        json.dumps(snapshot, separators=(",", ":")),
        algorithm="sha256",
    ).hexdigest()


def load_decisions(
    job: Insight, keys: Iterable[str], *, for_update: bool = False
) -> dict[str, dict]:
    """Read evidence from completed publications, including earlier continuous runs."""
    wanted = {key for key in keys if key}
    if not wanted:
        return {}
    rows = (
        InsightTrace.objects.filter(
            insight__space_id=job.space_id,
            insight__user_id=job.user_id,
            insight__agent_id=job.agent_id,
            insight__direction__in=[
                Insight.Direction.NEGATIVE,
                Insight.Direction.POSITIVE,
            ],
            decision_key__in=wanted,
        )
        .select_related("insight")
        .only(
            "decision_key",
            "outcome",
            "reason",
            "insight__model_connection_uuid",
            "insight__node_model_connections",
        )
    )
    if for_update:
        # A consistent read can predate the previous publisher's commit even
        # after waiting for the Agent lock under REPEATABLE READ.
        rows = rows.select_for_update()
    # The indexed digest already scopes the query to the effective assessor.
    # Recheck it without relying on backend-specific JSON key/null semantics.
    assessor = job.connection_for("assess")
    decisions = {}
    for row in rows.iterator(chunk_size=500):
        if row.insight.connection_for("assess") != assessor:
            continue
        decision = {"outcome": row.outcome, "reason": row.reason}
        if decisions.setdefault(row.decision_key, decision) != decision:
            raise InsightAnalysisError()
    return decisions


def lock_decision_scope(job: Insight, evidence: list[InsightTrace]) -> None:
    # Acquire the shared lock before any report lock. The current read below
    # joins reports, including ones another worker may be about to publish.
    if any(row.decision_key for row in evidence):
        Agent.objects.select_for_update().values_list("pk", flat=True).get(
            pk=job.agent_id, space_id=job.space_id
        )


def verify_decisions(job: Insight, evidence: list[InsightTrace]) -> None:
    """Verify under the Agent lock held through the subsequent bulk_create."""
    keyed = [row for row in evidence if row.decision_key]
    if not keyed:
        return
    decisions = load_decisions(
        job, (row.decision_key for row in keyed), for_update=True
    )
    for row in keyed:
        decision = decisions.setdefault(
            row.decision_key, {"outcome": row.outcome, "reason": row.reason}
        )
        if decision["outcome"] != row.outcome:
            raise InsightAnalysisError()
    for row in keyed:
        row.reason = decisions[row.decision_key]["reason"]
