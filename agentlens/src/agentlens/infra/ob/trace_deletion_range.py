"""Optional, transaction-bound scope evidence for native Trace admission."""

import json
from hashlib import sha256

from sqlalchemy import delete, inspect, select
from sqlalchemy.orm import Session, defer

from agentlens.domain.trace_source import exact_trace_ids
from agentlens.infra.ob.models import TraceDeletionActivityModel as Activity
from agentlens.infra.ob.models import TraceDeletionRangeModel as Scope

# Avoid unbounded materialization under the Space membership lock.
_MAX_ACTIVE = 128


def supported(session: Session) -> bool:
    """A rolling upgrade may still have the original activity table only."""
    return inspect(session.connection()).has_table(Scope.__table__.name)


def _binding(activity: Activity, encoded: str) -> str:
    fields = (
        activity.space_uuid,
        activity.agent_uuid,
        activity.uuid,
        "writer" if activity.phase == "writer" else "delete",
        activity.manifest_digest,
        encoded,
    )
    return sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


def store(session: Session, activity: Activity, ids: list[str]) -> None:
    encoded = json.dumps(ids, separators=(",", ":"))
    session.add(
        Scope(
            space_uuid=activity.space_uuid,
            activity_uuid=activity.uuid,
            trace_ids=encoded,
            binding_digest=_binding(activity, encoded),
        )
    )


def remove(session: Session, activity: Activity) -> None:
    session.execute(
        delete(Scope).where(
            Scope.space_uuid == activity.space_uuid, Scope.activity_uuid == activity.uuid
        )
    )


def read(activity: Activity, scope: Scope | None) -> list[str] | None:
    if (
        scope is None
        or not activity.agent_uuid
        or activity.space_uuid != scope.space_uuid
        or activity.uuid != scope.activity_uuid
        or len(scope.trace_ids) > 35001
        or _binding(activity, scope.trace_ids) != scope.binding_digest
    ):
        return None
    try:
        ids = json.loads(scope.trace_ids)
    except (ValueError, RecursionError):
        return None
    return ids if exact_trace_ids(ids) else None


def conflicts(
    session: Session, space: str, agent: str, phases: tuple[str, ...], ids: list[str] | None
) -> bool:
    """Called only after acquiring the Space row. Unknown scopes conflict."""
    active = select(Activity).where(Activity.space_uuid == space, Activity.phase.in_(phases))
    if agent:
        active = active.where(Activity.agent_uuid.in_((agent, "")))
    if not ids:
        return (
            session.scalar(active.with_only_columns(Activity.uuid).limit(1).with_for_update())
            is not None
        )
    # Use bounded current reads under repeatable read. A missing companion
    # record must not remove a legacy activity from consideration.
    # Captured task IDs can be large. Membership checks never need that list.
    activities = session.scalars(
        active.options(defer(Activity.affected_task_ids)).limit(_MAX_ACTIVE + 1).with_for_update()
    ).all()
    if len(activities) > _MAX_ACTIVE:
        return True
    if not activities:
        return False
    proofs = {
        row.activity_uuid: row
        for row in session.scalars(
            select(Scope)
            .where(Scope.space_uuid == space, Scope.activity_uuid.in_([a.uuid for a in activities]))
            .with_for_update()
        )
    }
    requested = set(ids)
    for activity in activities:
        if activity.space_uuid != space or activity.agent_uuid != agent:
            return True
        if "writer" in phases and activity.phase != "writer":
            # Commands continue to serialize, including disjoint commands.
            return True
        other = read(activity, proofs.get(activity.uuid))
        if not other or not requested.isdisjoint(other):
            return True
    return False
