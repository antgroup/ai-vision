"""Bounded, thread-safe in-process cache of verified SigNoz trace outlines.

Used strictly by direct model-span lookups (``spans/batch`` with
``lookup=direct``) to avoid re-fetching the entire ``view="outline"`` on
every model-span click within the same unchanged trace revision.

Security & correctness invariants:
- Never populated from untrusted client payloads; only from server-verified
  ``view="outline"`` responses that passed ``_verify_scope`` and exact
  ``view="count"`` completeness verification.
- Keyed by full authorization & query scope: SigNoz endpoint + API key
  fingerprint, space_id, space_type, physical user/subject, agent_product,
  agent_uuid, verify_agent flag, canonicalized query params (including time
  bounds and filters), trace_id, and pricing context fingerprint.
- Requires a server-side trace-level revision proof
  ``(maintenance_generation, source_revision, span_count)`` from
  ``/api/v1/ai-vision/traces/read-model/list-metadata`` captured BEFORE the
  outline read and re-verified AFTER the direct ``spans/batch`` read, plus
  non-empty per-span ``source_row_revision``. Because ``source_revision``
  advances monotonically on any span insert or update in the trace (including
  late child arrivals and same-count reparenting) and ``maintenance_generation``
  fences maintenance resets, equality proves no trace mutation occurred across
  the entire interval. Missing, unavailable, or mismatched proofs fail closed
  to a fresh outline read.
- Retains only compact structural/revision/ownership/cost metadata (no raw
  attributes, messages, media, or tags) and is strictly bounded by entry count,
  approximate byte size, and short monotonic TTL.
"""

from __future__ import annotations

from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import re
from threading import Lock
import time
from typing import Any, Callable

from django.conf import settings

from apps.core.trace_query.semantics.usage import model_prices_fingerprint

DEFAULT_TTL_SECONDS = 30.0
DEFAULT_MAX_ENTRIES = 64
DEFAULT_MAX_BYTES = 8 * 1024 * 1024

_BASE_SNAPSHOT_OVERHEAD_BYTES = 256
_SPAN_ENTRY_OVERHEAD_BYTES = 256
_OBSERVATION_ENTRY_OVERHEAD_BYTES = 256

_READ_MODEL_TRACE_ID_RE = re.compile(r"^[0-9a-f]{1,32}$")
_MAX_LIST_METADATA_RANGE_MS = 31 * 24 * 3600 * 1000
_MAX_LIST_METADATA_TO_MS = (2**63 - 1) // 1_000_000
_DIRECT_SCOPE_PARAM_KEYS = frozenset(
    {"from", "to", "space_id", "user", "agent_product", "filters", "media_view", "view"}
)


@dataclass(frozen=True, slots=True)
class TraceRevisionProof:
    maintenance_generation: int
    source_revision: int
    span_count: int


@dataclass(frozen=True, slots=True)
class CachedOutlineSpan:
    snapshot_identity: tuple[Any, ...]
    source_revision: str
    status_code: Any


@dataclass(frozen=True, slots=True)
class CachedOutlineSnapshot:
    spans: dict[str, CachedOutlineSpan]
    observations: tuple[dict[str, Any], ...]
    observation_ids: frozenset[str]
    size_bytes: int
    trace_scope: tuple[str, str, str]
    trace_revision: tuple[int, int]
    trace_span_count: int


@dataclass(slots=True)
class _CacheEntry:
    snapshot: CachedOutlineSnapshot
    stored_at: float


def _non_negative_float_setting(name: str, default: float) -> float:
    value = float(getattr(settings, name, default))
    if value < 0:
        raise ValueError(f"{name} must be non-negative")
    return value


def _non_negative_int_setting(name: str, default: int) -> int:
    value = int(getattr(settings, name, default))
    if value < 0:
        raise ValueError(f"{name} must be non-negative")
    return value


def _scalar_identity(value: Any) -> str | int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (str, int)):
        return value
    return None


def _physical_user_key(user: Any) -> Any:
    if user is None:
        return None
    parts = tuple(
        str(val) if val is not None else None
        for val in (
            _scalar_identity(getattr(user, "uuid", None)),
            _scalar_identity(getattr(user, "pk", None)),
            _scalar_identity(getattr(user, "id", None)),
            _scalar_identity(getattr(user, "observation_subject_id", None)),
            _scalar_identity(getattr(user, "normalized_email", None)),
            _scalar_identity(getattr(user, "username", None)),
        )
    )
    if any(part is not None for part in parts):
        return list(parts)
    return f"object:{id(user)}"


def _client_fingerprint(client: Any) -> str:
    endpoint = getattr(client, "endpoint", None)
    api_key = getattr(client, "api_key", None)
    endpoint_material = (
        endpoint
        if isinstance(endpoint, str)
        else f"object:{id(client)}:endpoint:{id(endpoint)}"
    )
    api_key_material = (
        api_key
        if isinstance(api_key, str)
        else f"object:{id(client)}:api_key:{id(api_key)}"
    )
    return hashlib.sha256(
        json.dumps([endpoint_material, api_key_material], separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _canonical_scope_params(params: dict[str, Any]) -> dict[str, Any]:
    normalized: dict[str, Any] = {}
    for key, value in sorted(params.items()):
        # media_view and view do not alter verified outline membership/pricing.
        if key in ("media_view", "view"):
            continue
        if key == "filters" and isinstance(value, str):
            try:
                normalized[key] = json.loads(value)
                continue
            except (ValueError, TypeError):
                pass
        normalized[key] = value
    return normalized


def direct_outline_trace_scope(query: Any, client: Any) -> tuple[str, str, str]:
    space_id = str(getattr(query.space, "uuid", "") or "").strip()
    return (_client_fingerprint(client), space_id, str(query.trace_id))


def direct_outline_cache_key(
    query: Any,
    client: Any,
    params: dict[str, Any],
    prices: Any,
    *,
    verify_agent: bool = True,
) -> str:
    space_id = str(getattr(query.space, "uuid", "") or "").strip()
    space_type = _scalar_identity(getattr(query.space, "type", None))
    raw_product = getattr(query, "agent_product", None)
    raw_agent_uuid = getattr(query, "agent_uuid", None)
    payload = {
        "v": 1,
        "client": _client_fingerprint(client),
        "space_id": space_id,
        "space_type": space_type,
        "user": _physical_user_key(getattr(query, "user", None)),
        "agent_product": raw_product.strip() or None if isinstance(raw_product, str) else None,
        "agent_uuid": raw_agent_uuid.strip() or None if isinstance(raw_agent_uuid, str) else None,
        "verify_agent": bool(verify_agent),
        "trace_id": str(query.trace_id),
        "params": _canonical_scope_params(params),
        "prices": model_prices_fingerprint(prices),
    }
    encoded = json.dumps(
        payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _str_bytes(value: Any) -> int:
    return len(value.encode("utf-8")) if isinstance(value, str) else 16


def _estimate_snapshot_bytes(
    spans: dict[str, CachedOutlineSpan],
    observations: tuple[dict[str, Any], ...],
) -> int:
    total = _BASE_SNAPSHOT_OVERHEAD_BYTES
    for sid, span in spans.items():
        total += _SPAN_ENTRY_OVERHEAD_BYTES + _str_bytes(sid) + _str_bytes(span.source_revision)
        for item in span.snapshot_identity:
            total += _str_bytes(item)
    for obs in observations:
        total += (
            _OBSERVATION_ENTRY_OVERHEAD_BYTES
            + _str_bytes(obs.get("id"))
            + _str_bytes(obs.get("traceId"))
            + _str_bytes(obs.get("parentObservationId"))
            + _str_bytes(obs.get("type"))
        )
        usage = obs.get("usage")
        if usage is not None:
            total += len(json.dumps(usage, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    return total


def _nonempty_bounded_text(value: Any, max_bytes: int = 255) -> bool:
    return (
        isinstance(value, str)
        and bool(value.strip())
        and len(value.encode("utf-8")) <= max_bytes
    )


def trace_list_metadata_request(
    query: Any, params: dict[str, Any]
) -> dict[str, Any] | None:
    """Return validated ``/list-metadata`` params, or ``None`` if ineligible."""
    if params.keys() - _DIRECT_SCOPE_PARAM_KEYS:
        return None
    space_id = params.get("space_id")
    if not _nonempty_bounded_text(space_id, 255):
        return None
    trace_id = getattr(query, "trace_id", None)
    if not isinstance(trace_id, str) or not _READ_MODEL_TRACE_ID_RE.fullmatch(trace_id):
        return None
    from_ms = params.get("from")
    to_ms = params.get("to")
    if (
        type(from_ms) is not int
        or type(to_ms) is not int
        or from_ms < 0
        or to_ms <= from_ms
        or to_ms > _MAX_LIST_METADATA_TO_MS
        or to_ms - from_ms > _MAX_LIST_METADATA_RANGE_MS
    ):
        return None
    return {
        "space_id": space_id,
        "trace_id": trace_id,
        "from": from_ms,
        "to": to_ms,
    }


def validate_trace_list_metadata_proof(
    proof: Any,
    *,
    space_id: str,
    trace_id: str,
    from_ms: int,
    to_ms: int,
    user: str | None = None,
    agent_product: str | None = None,
    agent_uuid: str | None = None,
) -> TraceRevisionProof | None:
    """Validate a ``native-trace-list-metadata-v1`` response; fail closed to ``None``."""
    if (
        not isinstance(proof, dict)
        or proof.get("supported") is not True
        or proof.get("contract") != "native-trace-list-metadata-v1"
        or proof.get("scope_valid") is not True
        or proof.get("space_id") != space_id
        or proof.get("trace_id") != trace_id
        or type(proof.get("from")) is not int
        or proof["from"] != from_ms
        or type(proof.get("to")) is not int
        or proof["to"] != to_ms
    ):
        return None
    revision = proof.get("source_revision")
    generation = proof.get("maintenance_generation")
    span_count = proof.get("span_count")
    if (
        type(revision) is not int
        or not 1 <= revision < 2**63
        or type(generation) is not int
        or not 1 <= generation < 2**63
        or type(span_count) is not int
        or span_count < 1
    ):
        return None
    source_user = proof.get("source_user_id")
    source_product = proof.get("source_agent_product")
    source_agent = proof.get("agent_uuid")
    if (
        not _nonempty_bounded_text(source_user, 255)
        or not _nonempty_bounded_text(source_product, 255)
        or not _nonempty_bounded_text(source_agent, 255)
    ):
        return None
    if user and source_user != user:
        return None
    if agent_product and source_product != agent_product:
        return None
    if agent_uuid and source_agent != agent_uuid:
        return None
    return TraceRevisionProof(
        maintenance_generation=generation,
        source_revision=revision,
        span_count=span_count,
    )


def has_extra_outline_filters(params: dict[str, Any], agent_uuid: str | None) -> bool:
    """Return True if ``params`` carries filters beyond the default agent_uuid filter."""
    raw = params.get("filters")
    if raw in (None, "", "[]"):
        return False
    filters = raw
    if isinstance(raw, str):
        try:
            filters = json.loads(raw)
        except (ValueError, TypeError):
            return True
    if not isinstance(filters, list):
        return True
    if not filters:
        return False
    if (
        agent_uuid
        and len(filters) == 1
        and filters[0]
        == {
            "field": "resource.attributes.aivision.agent.id",
            "op": "=",
            "value": str(agent_uuid),
        }
    ):
        return False
    return True


def build_cached_outline_snapshot(
    outline: Any,
    *,
    snapshot_identity_fn: Callable[[dict[str, Any]], tuple[Any, ...]],
    source_revision_fn: Callable[[dict[str, Any]], str | None],
    trace_scope: tuple[str, str, str],
    trace_proof: TraceRevisionProof | None,
    exact_span_count: bool = True,
) -> CachedOutlineSnapshot | None:
    if not isinstance(outline, dict) or outline.get("view") != "outline":
        return None
    if not isinstance(trace_proof, TraceRevisionProof):
        # Without a server-side trace-level revision proof, caching an outline
        # could serve stale cost ownership after a late child or reparenting.
        return None
    if (
        type(trace_proof.maintenance_generation) is not int
        or not 1 <= trace_proof.maintenance_generation < 2**63
        or type(trace_proof.source_revision) is not int
        or not 1 <= trace_proof.source_revision < 2**63
        or type(trace_proof.span_count) is not int
        or trace_proof.span_count < 1
    ):
        return None
    canonical = getattr(outline, "canonical", None)
    raw_spans = outline.get("spans")
    if (
        not isinstance(raw_spans, list)
        or not raw_spans
        or not isinstance(canonical, dict)
        or not isinstance(canonical.get("observations"), list)
    ):
        return None
    if exact_span_count:
        if len(raw_spans) != trace_proof.span_count:
            return None
    elif len(raw_spans) > trace_proof.span_count:
        return None

    cached_spans: dict[str, CachedOutlineSpan] = {}
    for span in raw_spans:
        if not isinstance(span, dict):
            return None
        sid = span.get("span_id")
        revision = source_revision_fn(span)
        if not isinstance(sid, str) or not sid or not revision:
            # Older data planes without per-span source_row_revision cannot
            # prove revision equivalence on a cached outline.
            return None
        status = span.get("status")
        status_code = status.get("code") if isinstance(status, dict) else None
        cached_spans[sid] = CachedOutlineSpan(
            snapshot_identity=snapshot_identity_fn(span),
            source_revision=revision,
            status_code=status_code,
        )

    compact_observations: list[dict[str, Any]] = []
    observation_ids: set[str] = set()
    for item in canonical["observations"]:
        obs_id = item.get("id")
        if not isinstance(obs_id, str) or not obs_id:
            return None
        observation_ids.add(obs_id)
        obs: dict[str, Any] = {
            "id": obs_id,
            "traceId": item.get("traceId"),
            "parentObservationId": item.get("parentObservationId"),
            "type": item.get("type"),
            "pricingEvidenceClipped": bool(item.get("pricingEvidenceClipped")),
        }
        if obs["type"] in {"GENERATION", "EMBEDDING"}:
            cost = (item.get("usage") or {}).get("cost")
            if isinstance(cost, dict):
                obs["usage"] = {"cost": deepcopy(cost)}
        compact_observations.append(obs)

    observations_tuple = tuple(compact_observations)
    size_bytes = _estimate_snapshot_bytes(cached_spans, observations_tuple)
    return CachedOutlineSnapshot(
        spans=cached_spans,
        observations=observations_tuple,
        observation_ids=frozenset(observation_ids),
        size_bytes=size_bytes,
        trace_scope=trace_scope,
        trace_revision=(
            trace_proof.maintenance_generation,
            trace_proof.source_revision,
        ),
        trace_span_count=trace_proof.span_count,
    )


class DirectSpanOutlineCache:
    """Thread-safe LRU + TTL cache bounded by entry count and byte estimate."""

    def __init__(
        self,
        *,
        max_entries: int | None = None,
        max_bytes: int | None = None,
        ttl_seconds: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_entries = max_entries
        self._max_bytes = max_bytes
        self._ttl_seconds = ttl_seconds
        self._clock = clock
        self._lock = Lock()
        self._entries: OrderedDict[str, _CacheEntry] = OrderedDict()
        self._total_bytes = 0

    def _limits(self) -> tuple[int, int, float]:
        max_entries = (
            self._max_entries
            if self._max_entries is not None
            else _non_negative_int_setting("AIVISION_DIRECT_OUTLINE_CACHE_MAX_ENTRIES", DEFAULT_MAX_ENTRIES)
        )
        max_bytes = (
            self._max_bytes
            if self._max_bytes is not None
            else _non_negative_int_setting("AIVISION_DIRECT_OUTLINE_CACHE_MAX_BYTES", DEFAULT_MAX_BYTES)
        )
        ttl_seconds = (
            self._ttl_seconds
            if self._ttl_seconds is not None
            else _non_negative_float_setting("AIVISION_DIRECT_OUTLINE_CACHE_TTL_SECONDS", DEFAULT_TTL_SECONDS)
        )
        return max_entries, max_bytes, ttl_seconds

    def is_enabled(self) -> bool:
        max_entries, max_bytes, ttl_seconds = self._limits()
        return max_entries > 0 and max_bytes > 0 and ttl_seconds > 0

    def _remove_locked(self, key: str) -> None:
        removed = self._entries.pop(key, None)
        if removed is not None:
            self._total_bytes = max(0, self._total_bytes - removed.snapshot.size_bytes)

    def _prune_expired_locked(self, now: float, ttl_seconds: float) -> None:
        expired = [
            key for key, entry in self._entries.items()
            if now - entry.stored_at >= ttl_seconds
        ]
        for key in expired:
            self._remove_locked(key)

    def get(self, key: str) -> CachedOutlineSnapshot | None:
        max_entries, max_bytes, ttl_seconds = self._limits()
        if max_entries <= 0 or max_bytes <= 0 or ttl_seconds <= 0:
            return None
        now = self._clock()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if now - entry.stored_at >= ttl_seconds:
                self._remove_locked(key)
                return None
            self._entries.move_to_end(key)
            return entry.snapshot

    def put(self, key: str, snapshot: CachedOutlineSnapshot) -> bool:
        max_entries, max_bytes, ttl_seconds = self._limits()
        now = self._clock()
        with self._lock:
            # Always drop any existing entry for this key so an oversized or
            # disabled write never leaves stale data behind.
            self._remove_locked(key)
            if (
                max_entries <= 0
                or max_bytes <= 0
                or ttl_seconds <= 0
                or snapshot.size_bytes > max_bytes
            ):
                return False
            self._prune_expired_locked(now, ttl_seconds)
            while self._entries and (
                len(self._entries) >= max_entries
                or self._total_bytes + snapshot.size_bytes > max_bytes
            ):
                _, oldest = self._entries.popitem(last=False)
                self._total_bytes = max(0, self._total_bytes - oldest.snapshot.size_bytes)
            self._entries[key] = _CacheEntry(snapshot=snapshot, stored_at=now)
            self._total_bytes += snapshot.size_bytes
            return True

    def invalidate(self, key: str) -> None:
        with self._lock:
            self._remove_locked(key)

    def invalidate_trace(self, trace_scope: tuple[str, str, str]) -> None:
        with self._lock:
            matching = [
                key for key, entry in self._entries.items()
                if entry.snapshot.trace_scope == trace_scope
            ]
            for key in matching:
                self._remove_locked(key)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._total_bytes = 0

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {"entries": len(self._entries), "totalBytes": self._total_bytes}


_DIRECT_OUTLINE_CACHE = DirectSpanOutlineCache()


def get_direct_outline_cache() -> DirectSpanOutlineCache:
    return _DIRECT_OUTLINE_CACHE


def clear_direct_outline_cache() -> None:
    _DIRECT_OUTLINE_CACHE.clear()
