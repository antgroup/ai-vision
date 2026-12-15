"""Render reviewable task outcomes and deliver them to a space-approved Server."""

import hashlib
import json
import re
from urllib.parse import quote, urlsplit

import requests
from django.conf import settings

from apps.core.trace_query.langfuse.native import NativeLangfuseService


class OutcomeError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def approved_servers(space_uuid):
    config = settings.POWERCONTEXT_SERVERS
    urls = config.get(str(space_uuid)) if isinstance(config, dict) else None
    if not isinstance(urls, list):
        return []
    approved = []
    for value in urls:
        if not isinstance(value, str):
            continue
        url = urlsplit(value)
        if (
            url.scheme in {"http", "https"}
            and url.hostname
            and url.username is None
            and not (url.query or url.fragment)
        ):
            approved.append(value.rstrip("/"))
    return approved


def server_request(url, token, method, path, **kwargs):
    try:
        response = requests.request(
            method,
            url + path,
            headers={"Authorization": f"Bearer {token}"} if token else {},
            timeout=(5, 20),
            allow_redirects=False,
            **kwargs,
        )
        if response.status_code == 403 and method == "POST" and path == "/v1/scopes":
            raise OutcomeError(
                "PowerContext denied Scope creation. Ask a Space administrator to bind an existing Scope or grant creation access.",
                403,
            )
        if not 200 <= response.status_code < 300:
            raise OutcomeError(
                f"PowerContext returned HTTP {response.status_code}", 502
            )
        data = response.json()
    except requests.RequestException:
        raise OutcomeError(
            "Could not reach PowerContext or decode its response", 502
        ) from None
    if not isinstance(data, dict):
        raise OutcomeError("Unexpected PowerContext response", 502)
    return data


def check_scope(url, token, scope):
    if (
        not isinstance(scope, str)
        or not scope.strip()
        or len(scope) > 256
        or scope in {".", ".."}
    ):
        raise OutcomeError("Enter a valid PowerContext Scope ID")
    data = server_request(url, token, "GET", "/v1/scopes/" + quote(scope, safe=""))
    if data.get("scope_id") != scope:
        raise OutcomeError("PowerContext returned a different Scope", 502)
    return {"id": scope, "title": data.get("title") or scope}


def create_agent_scope(url, token, space, agent):
    # Keep the entire request stable even after either display name changes.
    data = server_request(
        url,
        token,
        "POST",
        "/v1/scopes",
        json={
            "title": f"AI Vision Agent {agent.uuid}",
            "summary": f"Trace outcomes for Agent {agent.uuid} in AI Vision Space {space.uuid}.",
            "idempotency_key": f"ai-vision-outcomes:{space.uuid}:{agent.uuid}",
        },
    )
    scope_id = data.get("scope_id")
    if not isinstance(scope_id, str) or not scope_id.strip():
        raise OutcomeError("PowerContext did not return the created Scope ID", 502)
    return {"id": scope_id, "title": data.get("title") or scope_id, "automatic": True}


def is_message_envelope(value):
    if isinstance(value, list):
        return any(is_message_envelope(item) for item in value)
    if not isinstance(value, dict):
        return False
    return (
        value.get("role")
        in ("system", "developer", "user", "assistant", "tool", "function")
        or isinstance(value.get("messages"), list)
        or value.get("type")
        in (
            "text",
            "input_text",
            "output_text",
            "tool_use",
            "tool_result",
            "thinking",
            "redacted_thinking",
            "reasoning",
            "image",
            "image_url",
        )
        or any(key in value for key in ("reasoning_content", "tool_calls"))
        or (bool(value) and value.keys() <= {"content", "text", "question", "answer"})
    )


def visible_text(value, role=None):
    """Extract visible message parts; exclude system, tool-call and reasoning fields."""
    if isinstance(value, str):
        text = value.strip()
        if text.startswith(("[", "{")):
            try:
                parsed = json.loads(text)
                if is_message_envelope(parsed):
                    return visible_text(parsed, role)
            except (ValueError, RecursionError):
                pass
        return re.sub(
            r"<think(?:ing)?\b[^>]*>.*?(?:</think(?:ing)?>|$)",
            "",
            text,
            flags=re.IGNORECASE | re.DOTALL,
        ).strip()
    if isinstance(value, list):
        if any(isinstance(item, dict) and "role" in item for item in value):
            for item in reversed(value):
                if isinstance(item, dict) and item.get("role") == role:
                    content = visible_text(item.get("content"))
                    if content:
                        return content
            return ""
        return "\n".join(filter(None, (visible_text(item, role) for item in value)))
    if isinstance(value, dict):
        if ("role" in value and value["role"] != role) or value.get("type") not in (
            None,
            "text",
            "input_text",
            "output_text",
        ):
            return ""
        for key in (
            "messages",
            "content",
            "text",
            "question" if role == "user" else "answer",
        ):
            if key in value:
                return visible_text(value[key], role)
    return ""


def excerpt(text, limit):
    marker = " […]"
    return text if len(text) <= limit else text[: limit - len(marker)].rstrip() + marker


def trace_origin(space, agent, trace_id):
    return f"AI Vision · Space {space.uuid} · Agent {agent.uuid} · Trace {trace_id}"


def render_outcome(detail, space, agent):
    spans = sorted(
        detail["observations"], key=lambda s: (s.get("startTime") or "", s["id"])
    )
    generations = [s for s in spans if s.get("type") == "GENERATION"]
    question = visible_text(detail.get("input"), "user")
    if not question and generations:
        question = visible_text(generations[0].get("input"), "user")
    if not question:
        raise OutcomeError("No user question was recorded for this trace", 422)
    reply = visible_text(detail.get("output"), "assistant")
    if not reply and generations:
        reply = visible_text(generations[-1].get("output"), "assistant")

    tools = [s for s in spans if s.get("type") == "TOOL"]
    root = next((s for s in spans if not s.get("parentObservationId")), {})
    # An error in a child tool can be recovered. A normal root does not grade the answer.
    status = "failed" if root.get("level") == "ERROR" else "unknown"
    observations = []
    for i, step in enumerate(tools[:55], 1):
        elapsed = step.get("latency")
        duration = (
            f" ({elapsed:.3f} s)"
            if isinstance(elapsed, (float, int)) and elapsed >= 0
            else ""
        )
        output = visible_text(step.get("output"))
        error = step.get("statusMessage") if step.get("level") == "ERROR" else ""
        observations.append(
            excerpt(
                f"{i}. {step.get('name') or 'Tool'}{duration}"
                + (
                    f" · ERROR: {error or 'reported'}"
                    if step.get("level") == "ERROR"
                    else ""
                )
                + (f" — {output}" if output else ""),
                420,
            )
        )
    if len(tools) > 55:
        observations.append(f"{len(tools) - 55} additional tool calls omitted.")
    if status == "failed":
        observations.append(
            excerpt("Root error: " + str(root.get("statusMessage") or "reported"), 800)
        )
    observations.append(trace_origin(space, agent, detail["id"]))
    if any(
        value in (True, "true")
        for span in spans
        if isinstance(span.get("metadata"), dict)
        for key, value in span["metadata"].items()
        if key.lower().endswith("truncated")
    ):
        observations.append("Telemetry indicates truncated content.")
    return {
        "schema": "powercontext.task-outcome.v1",
        "trust": "untrusted_observation",
        "objective": excerpt(question, 4000),
        "summary": excerpt(reply, 6000) or "No final reply recorded.",
        "status": status,
        "observations": [
            {"text": s, "basis": "declared", "evidence": []} for s in observations
        ],
        "checks": [],
        "remaining_work": [],
        "produced_artifacts": [],
    }


def preview(space, agent, trace_id, target, scope):
    service = NativeLangfuseService(
        space=space, agent=agent, user=agent.observation_subject_binding.user
    )
    try:
        detail = service.traces({}, trace_id)
    except requests.RequestException:
        raise OutcomeError("Trace storage is unavailable", 503) from None
    if detail.get("id") != trace_id:
        raise OutcomeError("Trace not found for the selected Agent", 404)
    outcome = render_outcome(detail, space, agent)
    # An automatic destination is already determined by the Space and Agent.
    # The first preview and every subsequent retry must produce the same Source ID.
    destination = None if not scope or scope.get("automatic") else scope["id"]
    identity = [space.uuid, agent.uuid, trace_id, target.url, destination, outcome]
    digest = hashlib.sha256(
        json.dumps(
            identity, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode()
    ).hexdigest()
    return {
        "scope": scope,
        "server": target.url,
        "agent": agent.name,
        "agent_uuid": str(agent.uuid),
        "source_id": f"aiv-{trace_id}-{digest}",
        "trace_id": trace_id,
        "outcome": outcome,
    }


def record(preview_data, token):
    payload = {
        "scope_id": preview_data["scope"]["id"],
        "source_id": preview_data["source_id"],
        "outcome": preview_data["outcome"],
    }
    receipt = server_request(
        preview_data["server"], token, "POST", "/v1/work/outcomes/record", json=payload
    )
    source = receipt.get("source")
    if (
        receipt.get("kind") != "task-outcome"
        or not isinstance(source, dict)
        or source.get("source_id") != payload["source_id"]
        or not isinstance(receipt.get("position"), int)
    ):
        raise OutcomeError("PowerContext did not confirm this task outcome", 502)
    return {
        "source_id": source["source_id"],
        "scope_id": payload["scope_id"],
        "position": receipt["position"],
    }


def saved_trace(item, scope_id, space, agent):
    if not isinstance(item, dict) or item.get("scope_id") != scope_id:
        return None
    metadata = item.get("metadata")
    if (
        item.get("source_type") != "content"
        or not isinstance(metadata, dict)
        or metadata.get("kind") != "task-outcome"
    ):
        return None
    source_id = item.get("source_id")
    match = (
        re.fullmatch(r"aiv-([0-9a-f]{32})-[0-9a-f]{64}", source_id)
        if isinstance(source_id, str)
        else None
    )
    if not match or not isinstance(item.get("content"), str):
        return None
    try:
        outcome = json.loads(item["content"])
    except (ValueError, RecursionError):
        return None
    if (
        not isinstance(outcome, dict)
        or outcome.get("schema") != "powercontext.task-outcome.v1"
    ):
        return None
    observations = outcome.get("observations")
    if not isinstance(observations, list):
        return None
    texts = [
        entry["text"]
        for entry in observations
        if isinstance(entry, dict) and isinstance(entry.get("text"), str)
    ]
    trace_id = match[1]
    if trace_origin(space, agent, trace_id) not in texts:
        return None
    if not all(
        isinstance(outcome.get(key), str) for key in ("objective", "summary")
    ) or outcome.get("status") not in ("failed", "unknown"):
        return None
    return {
        "trace_id": trace_id,
        "source_id": source_id,
        "objective": outcome["objective"],
        "summary": outcome["summary"],
        "status": outcome["status"],
        "observations": texts,
    }


def list_saved_traces(url, token, scope_id, space, agent, cursor):
    params = {"limit": 20}
    if cursor is not None:
        if not cursor or len(cursor) > 4096:
            raise OutcomeError("Invalid PowerContext page cursor")
        params["cursor"] = cursor
    page = server_request(
        url,
        token,
        "GET",
        "/v1/scopes/" + quote(scope_id, safe="") + "/sources",
        params=params,
    )
    items = page.get("items")
    next_cursor = page.get("next_cursor")
    if not isinstance(items, list) or (
        next_cursor is not None
        and (
            not isinstance(next_cursor, str)
            or not next_cursor
            or len(next_cursor) > 4096
            or next_cursor == cursor
        )
    ):
        raise OutcomeError("Unexpected PowerContext Source page", 502)
    return {
        "items": [
            trace
            for item in items
            if (trace := saved_trace(item, scope_id, space, agent))
        ],
        "next_cursor": next_cursor,
    }
