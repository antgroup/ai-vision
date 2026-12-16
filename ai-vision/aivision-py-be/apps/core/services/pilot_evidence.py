import hashlib
import json
import logging
from datetime import timedelta

from django.db import DatabaseError, transaction
from django.utils import timezone

from apps.core.models.observation import PilotToolEvidence

logger = logging.getLogger(__name__)


def _key(project, scope, kind, name, call_id=""):
    trace, session, turn, instance = scope
    fields = [*project, trace.hex(), session, turn, instance, kind, name, call_id]
    return hashlib.sha256(
        json.dumps(fields, separators=(",", ":")).encode()
    ).hexdigest()


def _merge(current, value):
    if current is None:
        return value
    return current[0] if value[0] == current[0] else None, min(current[1], value[1])


def correlate_tools(project, tools, declarations, outcomes):
    if not project or not all(project):
        return
    keys = {}
    updates = {}
    for (scope, name), value in declarations.items():
        if scope[-1]:
            updates[_key(project, scope, "server", name)] = value
    for index, tool in enumerate(tools):
        scope = tool.scope
        name = tool.attributes.get("gen_ai.tool.name")
        if not scope or not scope[-1] or not isinstance(name, str) or not name:
            continue
        identity = _key(project, scope, "server", name)
        keys[identity] = (scope, name)
        call_id = tool.attributes.get("gen_ai.tool.call.id")
        if isinstance(call_id, str) and call_id and tool.end:
            key = _key(project, scope, "outcome", name, call_id)
            keys.setdefault(key, []).append(index)
            outcome = outcomes[index]
            if tool.failed and outcome not in ("blocked", "cancelled"):
                outcome = "error"
            if outcome != "unknown":
                updates[key] = _merge(updates.get(key), (outcome, tool.end))
    if not keys and not updates:
        return
    now = timezone.now()
    expiry = now + timedelta(minutes=30)
    manager = PilotToolEvidence.objects
    try:
        with transaction.atomic():
            if updates:
                expired = list(
                    manager.filter(expires_at__lte=now).values_list("pk", flat=True)[
                        :128
                    ]
                )
                if expired:
                    manager.filter(pk__in=expired, expires_at__lte=now).delete()
                manager.bulk_create(
                    [
                        PilotToolEvidence(
                            pk=key, value=value, observed_ns=stamp, expires_at=expiry
                        )
                        for key, (value, stamp) in sorted(updates.items())
                    ],
                    ignore_conflicts=True,
                )
                changed = []
                for row in (
                    manager.select_for_update().filter(pk__in=updates).order_by("pk")
                ):
                    current = (
                        (row.value, row.observed_ns) if row.expires_at > now else None
                    )
                    merged = _merge(current, updates[row.pk])
                    if current != merged:
                        row.value, row.observed_ns = merged
                        row.expires_at = expiry
                        changed.append(row)
                if changed:
                    manager.bulk_update(changed, ["value", "observed_ns", "expires_at"])
            saved = manager.filter(expires_at__gt=now).in_bulk(keys)
    except DatabaseError:
        logger.warning("Pilot evidence store unavailable; using this delivery only")
        return
    for key, row in saved.items():
        target = keys[key]
        if isinstance(target, tuple):
            declarations[target] = (row.value, row.observed_ns)
        elif row.value:
            for index in target:
                if outcomes[index] == "unknown" and not tools[index].failed:
                    outcomes[index] = row.value
