import re

from cryptography.fernet import InvalidToken
from django.db import transaction
from rest_framework.views import APIView

from apps.core.models import PowerContextConnection
from apps.core.permissions.constants import (
    SPACE_SETTINGS_MANAGE,
    TELEMETRY_TRACE_READ_SENSITIVE,
)
from apps.core.permissions.space import lock_space_permission, require_space_permission
from apps.core.services import powercontext_outcomes as pc
from apps.core.services.agent_installation import active_ingest_agents
from apps.core.services.credential_service import decrypt_secret, encrypt_secret
from apps.core.trace_query.types import TraceQueryServiceError

from .common import error_response, success_response


class PowerContextView(APIView):
    def handle_exception(self, exc):
        if isinstance(exc, pc.OutcomeError):
            data = {"reason": exc.reason} if exc.reason else None
            return error_response(str(exc), status=exc.status, data=data)
        if isinstance(exc, TraceQueryServiceError):
            return error_response(
                exc.message,
                code=exc.code,
                status={3019: 404, 3036: 413, 3037: 429}.get(exc.code, 503),
            )
        return super().handle_exception(exc)


def is_service_identity(agent):
    capabilities = agent.agent_type.capabilities if agent.agent_type else None
    return bool((capabilities or {}).get("service_identity"))


def get_trace_agent(space, agent_id):
    agent = (
        active_ingest_agents(space)
        .select_related("agent_type")
        .filter(uuid=agent_id.lower())
        .first()
    )
    if not agent:
        raise pc.OutcomeError("Agent not found in this Space", 404)
    if is_service_identity(agent):
        raise pc.OutcomeError("Select the Agent that reported the task trace", 422)
    return agent


def stored_server_token(target):
    if not target.token_ciphertext:
        return ""
    try:
        return decrypt_secret(target.token_ciphertext)
    except (InvalidToken, ValueError):
        raise pc.OutcomeError(
            "The saved Server token cannot be decrypted. Ask a Space administrator "
            "to re-enter the token in PowerContext settings.",
            409,
            reason="authentication",
        ) from None


class PowerContextConnectionTestView(PowerContextView):
    def post(self, request, space_id):
        ctx = require_space_permission(
            user=request.user,
            space_id=space_id.lower(),
            permission=SPACE_SETTINGS_MANAGE,
        )
        target = PowerContextConnection.objects.filter(space=ctx.space).first()
        if not isinstance(request.data, dict) or set(request.data) != {"revision"}:
            raise pc.OutcomeError("Only the saved connection revision is required.")
        if not target or request.data["revision"] != target.revision:
            raise pc.OutcomeError("The connection changed. Refresh and retry.", 409)
        server = pc.resolve_server(ctx.space.uuid, target.url)
        pc.check_connection(server, stored_server_token(target), timeout=(3, 5))
        return success_response({"connected": True})


class PowerContextBindingListView(PowerContextView):
    """Expose only the destinations needed to browse saved traces."""

    def get(self, request, space_id):
        ctx = require_space_permission(
            user=request.user,
            space_id=space_id.lower(),
            permission=TELEMETRY_TRACE_READ_SENSITIVE,
        )
        target = (
            PowerContextConnection.objects.filter(space=ctx.space)
            .only("agent_scopes", "revision")
            .first()
        )
        scopes = target.agent_scopes if target else {}
        agents = (
            active_ingest_agents(ctx.space)
            .select_related(None)
            .select_related("agent_type")
            .only("uuid", "agent_type__capabilities")
            .filter(uuid__in=scopes.keys())
        )
        data = {
            "revision": target.revision if target else 0,
            "agent_scopes": {
                str(agent.uuid): {"id": scopes[str(agent.uuid)]["id"]}
                for agent in agents
                if not is_service_identity(agent)
            },
        }
        response = success_response(data)
        response["Cache-Control"] = "private, no-store"
        return response


class PowerContextBindingView(PowerContextView):
    def get(self, request, space_id, agent_id=None):
        ctx = require_space_permission(
            user=request.user,
            space_id=space_id.lower(),
            permission=SPACE_SETTINGS_MANAGE,
        )
        agent = get_trace_agent(ctx.space, agent_id) if agent_id else None
        target = PowerContextConnection.objects.filter(space=ctx.space).first()
        servers, allow_public = pc.server_policy(ctx.space.uuid)
        data = {
            "servers": servers,
            "allow_public_https": allow_public,
            "server": target.url if target else "",
            "has_token": bool(target and target.token_ciphertext),
            "scope": target.agent_scopes.get(str(agent.uuid))
            if target and agent
            else None,
            "revision": target.revision if target else 0,
        }
        if not agent_id:
            data["agent_scopes"] = target.agent_scopes if target else {}
        return success_response(data)

    def post(self, request, space_id, agent_id=None):
        """Create only the Agent's dedicated Scope using the saved connection."""
        if not agent_id:
            return self.http_method_not_allowed(request)
        ctx = require_space_permission(
            user=request.user,
            space_id=space_id.lower(),
            permission=TELEMETRY_TRACE_READ_SENSITIVE,
        )
        agent = get_trace_agent(ctx.space, agent_id)
        agent_id = str(agent.uuid)
        body = request.data
        if (
            not isinstance(body, dict)
            or set(body) != {"revision"}
            or type(body["revision"]) is not int
        ):
            raise pc.OutcomeError("Only the saved connection revision is required.")
        target = PowerContextConnection.objects.filter(space=ctx.space).first()
        if (
            not target
            or target.revision != body["revision"]
            or agent_id in target.agent_scopes
        ):
            raise pc.OutcomeError("The connection changed. Refresh and retry.", 409)
        server = pc.resolve_server(ctx.space.uuid, target.url, status=409)
        scope = pc.create_agent_scope(
            server, stored_server_token(target), ctx.space, agent
        )
        with transaction.atomic():
            lock_space_permission(
                user=request.user,
                space_id=ctx.space.uuid,
                permission=TELEMETRY_TRACE_READ_SENSITIVE,
            )
            get_trace_agent(ctx.space, agent_id)
            latest = PowerContextConnection.objects.select_for_update().filter(
                pk=target.pk
            ).first()
            if (
                not latest
                or latest.revision != target.revision
                or latest.url != target.url
                or latest.token_ciphertext != target.token_ciphertext
                or agent_id in latest.agent_scopes
            ):
                raise pc.OutcomeError("The connection changed. Refresh and retry.", 409)
            latest.agent_scopes[agent_id] = scope
            latest.revision += 1
            latest.save(update_fields=["agent_scopes", "revision", "gmt_modified"])
        return success_response({"scope": scope, "revision": latest.revision})

    def put(self, request, space_id, agent_id=None):
        ctx = require_space_permission(
            user=request.user,
            space_id=space_id.lower(),
            permission=SPACE_SETTINGS_MANAGE,
        )
        if agent_id:
            agent_id = str(get_trace_agent(ctx.space, agent_id).uuid)
        body = request.data
        if not isinstance(body, dict):
            raise pc.OutcomeError("Expected a JSON object")
        destination = pc.resolve_server(ctx.space.uuid, body.get("server"))
        server = destination.url
        target = PowerContextConnection.objects.filter(space=ctx.space).first()
        current_revision = target.revision if target else 0
        if body.get("revision") != current_revision:
            raise pc.OutcomeError(
                "The connection changed. Reopen settings and retry.", 409
            )
        switching = target is not None and target.url != server
        if switching and agent_id:
            raise pc.OutcomeError(
                "Change the Server in the Space connection settings.", 409
            )
        if (
            switching
            and target.agent_scopes
            and body.get("confirm_server_switch") is not True
        ):
            raise pc.OutcomeError(
                "Confirm the Server switch for all bound Agents.", 409
            )
        token = body.get("token")
        if token is None:
            token = (
                stored_server_token(target) if target and target.url == server else ""
            )
        if (
            not isinstance(token, str)
            or len(token) > 8192
            or "\n" in token
            or "\r" in token
        ):
            raise pc.OutcomeError("Invalid token")
        scope = None
        if agent_id:
            scope = pc.check_scope(destination, token, body.get("scope_id"))
        else:
            pc.check_connection(destination, token)
        with transaction.atomic():
            ctx = lock_space_permission(
                user=request.user,
                space_id=ctx.space.uuid,
                permission=SPACE_SETTINGS_MANAGE,
            )
            if agent_id:
                get_trace_agent(ctx.space, agent_id)
            target, _ = (
                PowerContextConnection.objects.select_for_update().get_or_create(
                    space=ctx.space
                )
            )
            if target.revision != current_revision:
                raise pc.OutcomeError(
                    "The connection changed. Reopen settings and retry.", 409
                )
            if agent_id:
                old = target.agent_scopes.get(agent_id)
                if (
                    old
                    and old["id"] == scope["id"]
                    and old.get("automatic")
                    and target.url == server
                ):
                    scope["automatic"] = True
                target.agent_scopes[agent_id] = scope
            if switching:
                target.agent_scopes = {}
            target.url = server
            target.token_ciphertext = encrypt_secret(token) if token else ""
            target.revision += 1
            target.save()
        return success_response({"scope": scope, "revision": target.revision})

    @transaction.atomic
    def delete(self, request, space_id, agent_id=None):
        if not agent_id:
            return self.http_method_not_allowed(request)
        ctx = lock_space_permission(
            user=request.user,
            space_id=space_id.lower(),
            permission=SPACE_SETTINGS_MANAGE,
        )
        # A removed Agent can still have a stale binding that needs cleanup.
        agent_id = agent_id.lower()
        target = PowerContextConnection.objects.filter(space=ctx.space).first()
        if target and agent_id in target.agent_scopes:
            if request.query_params.get("revision") != str(target.revision):
                raise pc.OutcomeError(
                    "The connection changed. Reopen settings and retry.", 409
                )
            target.agent_scopes.pop(agent_id)
            target.revision += 1
            target.save(
                update_fields=[
                    "agent_scopes",
                    "revision",
                    "gmt_modified",
                ]
            )
        return success_response({})


class PowerContextSavedTracesView(PowerContextView):
    def get(self, request, space_id, agent_id):
        ctx = require_space_permission(
            user=request.user,
            space_id=space_id.lower(),
            permission=TELEMETRY_TRACE_READ_SENSITIVE,
        )
        agent = get_trace_agent(ctx.space, agent_id)
        target = PowerContextConnection.objects.filter(space=ctx.space).first()
        scope = target.agent_scopes.get(str(agent.uuid)) if target else None
        if not scope:
            raise pc.OutcomeError("No approved Scope is bound to this Agent.", 409)
        if str(target.revision) != request.query_params.get("revision"):
            raise pc.OutcomeError(
                "The connection changed. Reopen settings and retry.", 409
            )
        page = pc.list_saved_traces(
            pc.resolve_server(ctx.space.uuid, target.url, status=409),
            stored_server_token(target),
            scope["id"],
            ctx.space,
            agent,
            request.query_params.get("cursor"),
        )
        response = success_response(page)
        response["Cache-Control"] = "private, no-store"
        return response


class PowerContextOutcomeView(PowerContextView):
    def post(self, request, space_id, agent_id, trace_id, action):
        ctx = require_space_permission(
            user=request.user,
            space_id=space_id.lower(),
            permission=TELEMETRY_TRACE_READ_SENSITIVE,
        )
        agent = get_trace_agent(ctx.space, agent_id)
        trace_id = trace_id.lower()
        if not re.fullmatch(r"[0-9a-f]{32}", trace_id) or action not in (
            "preview",
            "submit",
        ):
            raise pc.OutcomeError("Unknown trace or action", 404)
        target = PowerContextConnection.objects.filter(space=ctx.space).first()
        scope = target.agent_scopes.get(str(agent.uuid)) if target else None
        if not target:
            raise pc.OutcomeError(
                "Configure the PowerContext connection for this Space first", 409
            )
        server = pc.resolve_server(ctx.space.uuid, target.url, status=409)
        if not scope and action == "submit":
            raise pc.OutcomeError("Bind a Scope before submitting the trace.", 409)
        data = pc.preview(ctx.space, agent, trace_id, target, scope)
        if action == "preview":
            return success_response({**data, "revision": target.revision})
        if (
            not isinstance(request.data, dict)
            or request.data.get("source_id") != data["source_id"]
        ):
            raise pc.OutcomeError(
                "The trace or target changed. Preview it again before submitting.", 409
            )
        # SigNoz can be slow. Recheck access and the destination after reading
        # the trace without holding database locks across the outbound request.
        current = require_space_permission(
            user=request.user,
            space_id=ctx.space.uuid,
            permission=TELEMETRY_TRACE_READ_SENSITIVE,
        )
        active = get_trace_agent(current.space, agent_id)
        latest = PowerContextConnection.objects.filter(
            pk=target.pk, space=current.space
        ).first()
        if (
            active.pk != agent.pk
            or active.observation_subject_binding.user_id
            != agent.observation_subject_binding.user_id
            or not latest
            or latest.revision != target.revision
            or latest.url != target.url
            or latest.token_ciphertext != target.token_ciphertext
            or latest.agent_scopes.get(str(agent.uuid)) != scope
        ):
            raise pc.OutcomeError(
                "The trace or target changed. Preview it again before submitting.", 409
            )
        return success_response(pc.record(server, data, stored_server_token(latest)))
