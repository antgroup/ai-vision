# Telemetry import API

The base path is `/api/v1/spaces/{space_id}/telemetry-imports`, where `space_id`
is the Space UUID. Requests use the browser session, and POST requests require
CSRF. The caller must be a Space Admin. In a Personal Space, jobs are scoped to
Agents owned by the caller.

`POST /test-connection` accepts `source_type`, `host`, `public_key`, and
`secret_key`. To reuse a Space data source, send `source_type`,
`use_space_datasource: true`, and optionally `source_datasource_id` instead of
the three manual fields. The response includes `projects` (each with `id` and
`name`), `canonical_origin`, `api_generation`, `rtt_ms`, and, if available,
`scores_api_generation`. The probe budget is 10 requests per minute per user
across Spaces and includes the project lookup performed during job creation.
`rtt_ms` is a non-negative number and can have a fractional part.

`POST` to the base path accepts the same source fields, plus
`target_agent_uuid`, `window_from`, `window_to`, optional
`source_project_id`, optional source `rate_limit_rps` (minimum 0.1,
default 5), and optional `replace_job_uuid`. The bounds form a
half-open interval. `from` and `to` are accepted aliases. When
`replace_job_uuid` names an unstarted `draft` or `ready` job in the caller's
scope, creating the replacement atomically cancels it and erases its stored
source credentials; jobs that have already started or are outside the caller's
scope are left untouched. A successful create returns HTTP 201 with the draft
job. `GET` to the base path returns `items` and `total`, most recent first,
with optional `source_type`, `page`, and `pageSize`.

`POST /{job_uuid}/check` returns the job and its `preflight_result` on HTTP 200.
Inspect `passed` and `blocking_errors` to decide whether to offer Start. Start
reuses the last estimate and applies the current window and trace limits.
`estimated_duration_seconds` can have a fractional part. `estimated_traces`
and `estimated_raw_bytes` are non-negative integers.
Repeated and concurrent Check calls share the job's source request rate.
Resume also applies these limits while the job has no stage or trace rows. If an
overlapping source window appears after a Check that had no overlap warning,
Start returns HTTP 409 with `data.error_key = "telemetry_import_check_required"`.
Run Check again to see `overlapping_source_window` before starting. Cancelled
and closed jobs contribute to this warning when their journal, heartbeat,
counters, or report summary records prior work.

`POST /{job_uuid}/retry-failed` keeps the previous journal outcomes, counters,
summary, and job-level error until the worker claims the retry. At claim, the
worker clears the summary and job error and recomputes the counters from the
reset journal. Cancelling and closing an unclaimed retry preserves the
previous results and erases its source credentials.

A transition rejected by the current job state or queue preconditions returns
HTTP 409. A disabled execution endpoint returns HTTP 503 with
`data.error_key = "telemetry_import_disabled"`. Readiness, list, detail, close
on terminal jobs, and cancel on idle jobs remain available when disabled.
Unstarted `draft` and `ready` jobs left idle for 7 days without modification
are automatically cancelled by the retention sweep, erasing their stored source
credentials without recording replay evidence; they then follow the standard
7-day auto-close lifecycle.

## Readiness example

The default registry includes the Langfuse adapter for the `legacy` API
generation. The guarded source transport uses
`AIVISION_TELEMETRY_IMPORT_ALLOWED_HOSTS` for operator-approved private hosts.
Readiness includes reusable source metadata and eligible target Agents scoped
to the caller's Space. Personal Space results are restricted to the caller's
Agents. Source hosts are displayed as origins, and credentials are omitted.

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "enabled": true,
    "supported_sources": ["langfuse"],
    "supported_api_generations": {"langfuse": ["legacy"]},
    "reusable_datasources": [
      {"id": 1, "source_type": "langfuse", "name": "Historical Traces", "host": "https://history.example", "is_default": true}
    ],
    "eligible_agents": [
      {"uuid": "b6fa5e5a-344d-4abf-8a56-6ebcd988df93", "name": "Target Agent", "custom_name": "Checkout Agent", "agent_product": "fixture-agent", "status": 1}
    ],
    "worker_mode": "embedded",
    "worker_mode_supported": true,
    "backend_replicas": 1,
    "single_replica_supported": true,
    "wake_path": "/tmp/.telemetry-import-wake",
    "wake_path_writable": true,
    "job_limits": {
      "max_window_days": 30,
      "max_traces": 100000,
      "max_running": 1,
      "write_rate_limit_rps": 2.0
    },
    "memory_headroom": {
      "limit_bytes": null,
      "used_bytes": null,
      "available_bytes": null,
      "pressure": null
    },
    "history_origin": {
      "start": "2026-12-01T00:00:00.000000000Z",
      "future_skew_seconds": 300,
      "max_windows": 120,
      "required_windows": 1,
      "valid": true,
      "error_key": null
    }
  }
}
```

## Job detail example

Job list and detail responses include `target_agent_product` alongside
`target_agent_uuid`, including for a disabled target Agent.

`GET /{job_uuid}` exposes separate source completeness and delivery breakdowns.
Delivery counts come from the journal. `counters` is the worker's job-level
snapshot. A draft has no stage rows and its estimate becomes available after
Check. The running example uses seeded journal rows.

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "uuid": "bc1fb1e4-ba4c-4860-a218-bc26f092d6eb",
    "space_uuid": "de3e5e58-1dd9-4bba-969a-33a843423928",
    "target_agent_uuid": "b6fa5e5a-344d-4abf-8a56-6ebcd988df93",
    "target_agent_product": "CodeFuse CLI",
    "source_type": "langfuse",
    "source_host": "https://history.example",
    "source_project_id": "fixture-project",
    "source_project_name": "Fixture Langfuse Project",
    "credential_source": "manual",
    "source_datasource_id": null,
    "source_config": {"api_generation": "legacy", "scores_api_generation": "v2"},
    "window_from": "2026-12-10T00:00:00Z",
    "window_to": "2026-12-11T00:00:00Z",
    "rate_limit_rps": 5.0,
    "mapping_version": 1,
    "id_scheme": 1,
    "state": "running",
    "counters": {"discovered": 3, "fetched": 2, "verified": 1},
    "last_error_code": "",
    "gmt_create": "2026-12-13T06:16:18Z",
    "gmt_modified": "2026-12-13T06:16:19Z",
    "finished_at": null,
    "closed_at": null,
    "source_namespace": {
      "source_type": "langfuse",
      "canonical_source_origin": "https://history.example",
      "source_project_id": "fixture-project",
      "target_agent_uuid": "b6fa5e5a-344d-4abf-8a56-6ebcd988df93"
    },
    "preflight_result": {
      "passed": true,
      "blocking_errors": [],
      "warnings": [],
      "estimate": {
        "estimated_traces": 2,
        "estimated_raw_bytes": 2048,
        "estimated_duration_seconds": 3,
        "media_references_detected": false
      },
      "memory_headroom": {
        "limit_bytes": null,
        "used_bytes": null,
        "available_bytes": null,
        "pressure": null
      },
      "checked_at": "2026-12-13T06:16:18.735604+00:00"
    },
    "heartbeat_at": null,
    "journal_pruned_at": null,
    "stages": [
      {
        "id": 1,
        "stage_from": "2026-12-10T00:00:00Z",
        "stage_to": "2026-12-11T00:00:00Z",
        "state": "fetching",
        "discovered_count": 3,
        "fetched_count": 2,
        "verified_count": 1,
        "failed_count": 0
      }
    ],
    "delivery_breakdown": {"accepted_unverified": 1, "discovered": 1, "verified": 1},
    "source_completeness_breakdown": {"complete": 2}
  }
}
```
