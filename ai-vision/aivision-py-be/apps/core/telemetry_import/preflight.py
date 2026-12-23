import math
from datetime import timedelta
from functools import partial
from pathlib import Path
from time import sleep

from django.conf import settings
from django.db.models import Exists, OuterRef
from django.utils import timezone
from django.utils.timezone import now as source_request_now
from django.views.decorators.debug import sensitive_variables

from apps.core.models import (
    DataSource,
    TelemetryImportJob,
    TelemetryImportStage,
    TelemetryImportTrace,
)
from apps.core.trace_query.langfuse.native import _datetime
from apps.core.trace_query.semantics.observations import iso_timestamp, timestamp_ns

from .contracts import (
    MIN_SOURCE_RATE_LIMIT_RPS,
    AdapterContext,
    SourceConnectionError,
    TelemetryImportAdapter,
    WindowEstimate,
)
from .credentials import (
    JobCredentialsError,
    decrypt_job_credentials,
    scoped_import_agents,
    source_datasources,
)
from .id_mapping import canonicalize_source_origin
from .registry import get_default_registry
from .wake import check_wake_path_writable, resolve_wake_path

State = TelemetryImportJob.State
ACTIVE_STATES = (
    State.QUEUED,
    State.RUNNING,
    State.PAUSING,
    State.CANCELLING,
    State.PAUSED,
)
HISTORY_WINDOW_MS = 31 * 86_400_000
NATIVE_TRACE_LIMIT = 10_000
OVERLAPPING_SOURCE_WINDOW = "overlapping_source_window"


class CheckStaleError(Exception):
    pass


def _job_limits():
    return {
        "max_window_days": settings.AIVISION_TELEMETRY_IMPORT_MAX_WINDOW_DAYS,
        "max_traces": settings.AIVISION_TELEMETRY_IMPORT_MAX_TRACES,
        "max_running": settings.AIVISION_TELEMETRY_IMPORT_MAX_RUNNING,
        "write_rate_limit_rps": settings.AIVISION_TELEMETRY_IMPORT_WRITE_RATE_LIMIT_RPS,
    }


def _history_origin(now):
    raw_start = settings.AIVISION_NATIVE_TRACE_HISTORY_START
    start_ns = _datetime(raw_start)
    skew = settings.AIVISION_NATIVE_TRACE_FUTURE_SKEW_SECONDS
    maximum = settings.AIVISION_NATIVE_TRACE_MAX_WINDOWS
    start = None
    windows = None
    error = None
    if not raw_start:
        error = "history_origin_missing"
    elif start_ns is None or start_ns < 0:
        error = "history_origin_invalid"
    else:
        start = iso_timestamp(start_ns)
        if start_ns >= timestamp_ns(now.isoformat()):
            error = "history_origin_in_future"
        elif (
            not isinstance(skew, int)
            or not 0 <= skew <= 86_400
            or not isinstance(maximum, int)
            or maximum < 1
        ):
            error = "history_window_settings_invalid"
        else:
            end_ms = int(now.timestamp() * 1000) + skew * 1000
            windows = math.ceil((end_ms - start_ns // 1_000_000) / HISTORY_WINDOW_MS)
            if windows > maximum:
                error = "history_window_capacity_exceeded"
    return start_ns, {
        "start": start,
        "future_skew_seconds": skew,
        "max_windows": maximum,
        "required_windows": windows,
        "valid": error is None,
        "error_key": error,
    }


def _memory_headroom():
    # cgroup v2 and v1 use different file names. An unlimited cgroup reports
    # "max" or a sentinel near LONG_MAX, so it has no finite headroom to report.
    root = Path("/sys/fs/cgroup")
    for limit_path, current_path in (
        ("memory.max", "memory.current"),
        ("memory/memory.limit_in_bytes", "memory/memory.usage_in_bytes"),
    ):
        try:
            limit = int((root / limit_path).read_text())
            current = int((root / current_path).read_text())
        except (OSError, ValueError):
            continue
        if 0 < limit < 1 << 60 and current >= 0:
            return {
                "limit_bytes": limit,
                "used_bytes": current,
                "available_bytes": max(0, limit - current),
                "pressure": current * 5 >= limit * 4,
            }
    return {
        "limit_bytes": None,
        "used_bytes": None,
        "available_bytes": None,
        "pressure": None,
    }


def _runtime():
    mode = settings.AIVISION_TELEMETRY_IMPORT_WORKER_MODE
    replicas = settings.AIVISION_TELEMETRY_IMPORT_BACKEND_REPLICAS
    return {
        "worker_mode": mode,
        "worker_mode_supported": mode == "embedded",
        "backend_replicas": replicas,
        "single_replica_supported": replicas == 1,
        "wake_path": str(resolve_wake_path()),
        "wake_path_writable": check_wake_path_writable(),
    }


def _source_display_host(datasource):
    config = datasource.config
    if not isinstance(config, dict):
        return ""
    try:
        return canonicalize_source_origin(
            config.get(f"{datasource.source_system}_host") or config.get("host")
        )
    except (SourceConnectionError, ValueError):
        return ""


def build_readiness_payload(space=None, user=None):
    registry = get_default_registry()
    generations = {
        source_type: list(registry.get(source_type).supported_api_generations)
        for source_type in registry.list_source_types()
    }
    _, history = _history_origin(timezone.now())
    payload = {
        "enabled": settings.AIVISION_TELEMETRY_IMPORT_ENABLED,
        "supported_sources": list(generations),
        "supported_api_generations": generations,
        **_runtime(),
        "job_limits": _job_limits(),
        "memory_headroom": _memory_headroom(),
        "history_origin": history,
    }
    if space is not None and (space.type == 2 or user is not None):
        agents = scoped_import_agents(space, user)
        payload["reusable_datasources"] = [
            {
                "id": datasource.pk,
                "source_type": datasource.source_system,
                "name": datasource.agent_type.agent_name,
                "host": _source_display_host(datasource),
                "is_default": bool(datasource.is_default),
            }
            for datasource in source_datasources(agents, generations).select_related(
                "agent_type"
            )
        ]
        configs = {}
        for type_id, config in (
            _target_datasources()
            .filter(agent_type_id__in=agents.order_by().values("agent_type_id"))
            .values_list("agent_type_id", "config")
        ):
            configs.setdefault(type_id, config)
        payload["eligible_agents"] = list(
            agents.filter(
                agent_type_id__in=[
                    type_id
                    for type_id, config in configs.items()
                    if _has_product_filter(config)
                ]
            )
            .order_by("name", "pk")
            .values("uuid", "name", "custom_name", "agent_product", "status")
        )
    return payload


def _target_datasources(**filters):
    return DataSource.objects.filter(
        agent_type__status=1,
        agent_type__gmt_deleted__isnull=True,
        datasource_type="traces",
        source_system="signoz",
        enabled=1,
        gmt_deleted__isnull=True,
        **filters,
    ).order_by("-is_default", "id")


def _has_product_filter(config):
    product_filter = (
        config.get("agent_product_filter") if isinstance(config, dict) else None
    )
    return isinstance(product_filter, str) and bool(product_filter.strip())


def target_error(job, user):
    agents = scoped_import_agents(job.space, user)
    agent = agents.filter(pk=job.target_agent_id).first()
    if agent is None:
        return "target_agent_unavailable"

    config = (
        _target_datasources(agent_type_id=agent.agent_type_id)
        .values_list("config", flat=True)
        .first()
    )
    if not _has_product_filter(config):
        return "target_datasource_unavailable"
    return None


def queue_blockers(job, user, *, lock_active=False):
    errors = []
    if not valid_source_rate(job.rate_limit_rps):
        errors.append("invalid_rate_limit")
    if error := target_error(job, user):
        errors.append(error)
    active = TelemetryImportJob.objects.filter(
        space_id=job.space_id,
        state__in=ACTIVE_STATES,
    ).exclude(pk=job.pk)
    if lock_active:
        active = active.select_for_update()
    if active.exists():
        errors.append("space_import_already_active")
    runtime = _runtime()
    if not runtime["single_replica_supported"]:
        errors.append("multiple_backend_replicas")
    if not runtime["worker_mode_supported"]:
        errors.append("unsupported_worker_mode")
    if not runtime["wake_path_writable"]:
        errors.append("wake_path_unwritable")
    start, history = _history_origin(timezone.now())
    if not history["valid"]:
        errors.append(history["error_key"])
    elif start > timestamp_ns(job.window_from.isoformat()):
        errors.append("history_origin_after_window_start")
    return errors


def preflight_blockers(job, user, estimate=None, *, lock_active=False):
    now = timezone.now()
    errors = queue_blockers(job, user, lock_active=lock_active)
    if job.window_from >= job.window_to:
        errors.append("invalid_window")
    if job.window_to > now - timedelta(hours=1):
        errors.append("window_end_too_recent")
    limits = _job_limits()
    if job.window_to - job.window_from > timedelta(days=limits["max_window_days"]):
        errors.append("window_limit_exceeded")
    if estimate is not None and estimate["estimated_traces"] > limits["max_traces"]:
        errors.append("trace_limit_exceeded")
    return errors


def has_overlapping_peer(job) -> bool:
    candidates = (
        TelemetryImportJob.objects.filter(
            space_id=job.space_id,
            source_type=job.source_type,
            target_agent_id=job.target_agent_id,
            source_host=job.source_host,
            source_project_id=job.source_project_id,
            window_from__lt=job.window_to,
            window_to__gt=job.window_from,
        )
        .exclude(pk=job.pk)
        .exclude(state__in=(State.DRAFT, State.READY))
        .annotate(
            has_stages=Exists(
                TelemetryImportStage.objects.filter(job_id=OuterRef("pk"))
            ),
            has_traces=Exists(
                TelemetryImportTrace.objects.filter(job_id=OuterRef("pk"))
            ),
        )
        .only("source_namespace", "state", "heartbeat_at", "report_summary", "counters")
    )
    for peer in candidates.iterator():
        if peer.source_namespace != job.source_namespace:
            continue
        if (
            peer.state not in (State.CANCELLED, State.CLOSED)
            or peer.heartbeat_at is not None
            or peer.report_summary
            or peer.counters
            or peer.has_stages
            or peer.has_traces
        ):
            return True
    return False


def _warnings(job, estimate, memory):
    warnings = []
    if has_overlapping_peer(job):
        warnings.append(OVERLAPPING_SOURCE_WINDOW)
    if estimate is not None:
        if estimate["estimated_traces"] > NATIVE_TRACE_LIMIT:
            warnings.append("native_trace_limit_warning")
        if estimate["media_references_detected"]:
            warnings.append("media_references_stay_external")
    if memory["pressure"]:
        warnings.append("memory_pressure")
    return warnings


@sensitive_variables()
def _estimate(job, adapter):
    registry = get_default_registry()
    context = AdapterContext(
        source_type=job.source_type,
        source_host=job.source_host,
        credentials=decrypt_job_credentials(job.credentials_ciphertext),
        source_config=job.source_config,
        http_client=registry.create_http_client(
            adapter.source_type,
            allowed_hosts=settings.AIVISION_TELEMETRY_IMPORT_ALLOWED_HOSTS,
            before_request=partial(_wait_for_source_request, job),
        ),
        rate_limit_rps=job.rate_limit_rps,
        window_from=job.window_from,
        window_to=job.window_to,
        project_id=job.source_project_id,
    )
    try:
        estimate = adapter.estimate_window(context, job.window_from, job.window_to)
    except CheckStaleError:
        raise
    except Exception:
        # Never expose an adapter failure or an upstream response.
        raise ValueError("Source estimate failed") from None
    if not isinstance(estimate, WindowEstimate):
        raise ValueError("Invalid window estimate")
    counts = (estimate.estimated_traces, estimate.estimated_raw_bytes)
    duration = estimate.estimated_duration_seconds
    if any(type(value) is not int or value < 0 for value in counts) or not (
        (type(duration) is int and duration >= 0)
        or (type(duration) is float and math.isfinite(duration) and duration >= 0)
    ):
        raise ValueError("Invalid window estimate")
    return {
        "estimated_traces": estimate.estimated_traces,
        "estimated_raw_bytes": estimate.estimated_raw_bytes,
        "estimated_duration_seconds": duration,
        "media_references_detected": bool(estimate.media_references_detected),
    }


def valid_source_rate(rate):
    return math.isfinite(rate) and rate >= MIN_SOURCE_RATE_LIMIT_RPS


def _wait_for_source_request(job):
    """Pace wire requests across Check calls and backend processes."""
    interval = timedelta(microseconds=math.ceil(1_000_000 / job.rate_limit_rps))
    jobs = TelemetryImportJob.objects.filter(pk=job.pk)
    while True:
        row = jobs.values(
            "source_request_not_before", "state", "preflight_result"
        ).first()
        if (
            row is None
            or row["state"] != job.state
            or row["preflight_result"] != job.preflight_result
        ):
            raise CheckStaleError("telemetry_import_changed_during_check")
        available_at = row["source_request_not_before"]
        now = source_request_now()
        if available_at is not None and available_at > now:
            sleep((available_at - now).total_seconds())
            continue
        if jobs.filter(state=job.state, source_request_not_before=available_at).update(
            source_request_not_before=now + interval
        ):
            return


def run_preflight_checks(job, user, adapter: TelemetryImportAdapter):
    errors = preflight_blockers(job, user)
    estimate = None
    if not errors:
        try:
            estimate = _estimate(job, adapter)
        except CheckStaleError:
            raise
        except JobCredentialsError as exc:
            errors.append(str(exc))
        except Exception:
            # Source replies and adapter exceptions can contain credentials.
            errors.append("source_estimate_failed")
        else:
            if (
                estimate["estimated_traces"]
                > settings.AIVISION_TELEMETRY_IMPORT_MAX_TRACES
            ):
                errors.append("trace_limit_exceeded")
    memory = _memory_headroom()
    return {
        "passed": not errors,
        "blocking_errors": errors,
        "warnings": _warnings(job, estimate, memory),
        "estimate": estimate,
        "memory_headroom": memory,
        "checked_at": timezone.now().isoformat(),
    }
