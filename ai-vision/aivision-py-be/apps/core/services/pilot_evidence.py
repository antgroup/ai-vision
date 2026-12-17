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


_OUTCOME_PRIORITY = {"ok": 1, "error": 2, "cancelled": 3, "blocked": 4}


def merge_tool_outcome(current, value):
    if current is None:
        return value
    if value is None:
        return current
    current_value, current_ns = current
    value_value, value_ns = value
    if current_value == value_value:
        return current_value, max(current_ns, value_ns)
    current_key = (
        int(current_ns or 0),
        _OUTCOME_PRIORITY.get(current_value, 0),
        str(current_value),
    )
    value_key = (
        int(value_ns or 0),
        _OUTCOME_PRIORITY.get(value_value, 0),
        str(value_value),
    )
    return value if value_key > current_key else current


def _merge_declaration(current, value):
    if current is None:
        return value
    current_value, current_ns = current
    value_value, value_ns = value
    return (
        current_value if current_value == value_value else None,
        min(current_ns, value_ns),
    )


def stored_tool_evidence(project, scope, name, call_id):
    """Read the canonical cross-delivery outcome for one verified Pilot call."""
    if (
        not project
        or len(project) != 2
        or not all(project)
        or not isinstance(scope, (list, tuple))
        or len(scope) != 4
        or not scope[0]
        or not scope[1]
        or not scope[2]
        or not isinstance(name, str)
        or not name
        or not isinstance(call_id, str)
        or not call_id
    ):
        return None
    try:
        row = (
            PilotToolEvidence.objects.filter(
                pk=_key(project, scope, "outcome", name, call_id),
                expires_at__gt=timezone.now(),
            )
            .values_list("value", "observed_ns")
            .first()
        )
    except DatabaseError:
        return None
    return row


def correlate_tools(project, tools, declarations, outcomes):
    if not project or len(project) != 2 or not all(project):
        return
    keys = {}
    updates = {}
    declaration_keys = set()
    for (scope, name), value in declarations.items():
        if len(scope) == 4 and scope[0] and scope[1] and scope[2]:
            key = _key(project, scope, "server", name)
            declaration_keys.add(key)
            updates[key] = (
                _merge_declaration(updates[key], value)
                if key in updates
                else value
            )
    for index, tool in enumerate(tools):
        scope = tool.scope
        name = tool.attributes.get("gen_ai.tool.name") or tool.attributes.get(
            "agentic.tool.raw_name"
        )
        if not scope or len(scope) != 4 or not isinstance(name, str) or not name:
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
                incoming = (outcome, tool.end)
                updates[key] = (
                    merge_tool_outcome(updates[key], incoming)
                    if key in updates
                    else incoming
                )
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
                    merged = (
                        _merge_declaration(current, updates[row.pk])
                        if row.pk in declaration_keys
                        else merge_tool_outcome(current, updates[row.pk])
                    )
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
                current_outcome = outcomes[index]
                if tools[index].failed and current_outcome not in ("blocked", "cancelled"):
                    current_outcome = "error"
                if current_outcome == "unknown":
                    outcomes[index] = row.value
                else:
                    merged = merge_tool_outcome(
                        (current_outcome, tools[index].end),
                        (row.value, row.observed_ns),
                    )
                    if merged and merged[0]:
                        outcomes[index] = merged[0]
