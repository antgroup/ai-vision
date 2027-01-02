"""Read-only pricing rule deletion preview with paired before/after repricing.

Evaluates the exact impact of deleting a single Space pricing rule against one
bounded, verified native snapshot while keeping external sources and ownership
ambiguities explicit. Mints an HMAC-signed preview token bound to the Space,
rule UUID, and canonical pricing configuration version so deletion rejects
stale previews cleanly.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from django.conf import settings
from django.core import signing
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.core.models import (
    Agent,
    DataSource,
    ModelPricingRule,
    SpaceDatasourceBinding,
)
from apps.core.services import model_pricing as pricing
from apps.core.services.onboarding_demo import reserved_demo_agent_uuid
from apps.core.services.publisher_subscription_prices import (
    subscription_price_supplements,
)
from apps.core.trace_query.routing import (
    TRACE_QUERY_ACTIVE_AGENT_STATUSES,
    get_space_observation_project,
    resolve_signoz_runtime_config,
)
from apps.core.trace_query.semantics.observations import (
    project_observation,
    timestamp_ns,
)
from apps.core.trace_query.semantics.usage import (
    UNVERIFIED_BOUNDARY_OWNERSHIP_REASON,
    IndexedModelPrices,
    ambiguous_call_ids,
    cost_coverage,
    pricing_identity,
    unverified_boundary_coverage,
)
from apps.core.trace_query.signoz.provider import SignozTraceProvider
from apps.core.trace_query.signoz.snapshot_window import query_snapshot_window
from apps.core.trace_query.types import BaseTraceQuery, TraceQueryServiceError

PRICING_PREVIEW_TOKEN_HEADER = "X-Pricing-Preview-Token"
MAX_PREVIEW_WINDOW_DAYS = 31

_PREVIEW_TOKEN_SALT = "aivision.model_pricing.delete_preview.v1"
_MAX_TOKEN_LENGTH = 2048
_MAX_EPOCH_MS = 253402300799999
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_UNSET = object()


class PricingRuleNotFound(pricing.PricingError):
    """The target pricing rule does not exist or is already deleted in this Space."""


class PricingPreviewStaleError(pricing.PricingError):
    """The supplied delete preview token is missing, invalid, or out of date."""


@dataclass(frozen=True)
class FrozenPricingBook:
    legacy_prices: tuple[Any, ...]
    legacy_canonical: Any
    snapshot: Any
    snapshot_id: str | None
    rules: tuple[ModelPricingRule, ...]
    supplements: tuple[dict[str, Any], ...]
    config_version: str


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
        default=str,
    )


def _load_legacy_prices() -> tuple[tuple[Any, ...], Any]:
    legacy = getattr(settings, "AIVISION_MODEL_PRICES", [])
    if legacy is None:
        legacy = []
    if not isinstance(legacy, (list, tuple)) or any(not isinstance(row, dict) for row in legacy):
        return (None,), {"invalid": True}
    entries = tuple({**row, "pricingPriority": 350} for row in legacy)
    canonical_rows = list(legacy)
    try:
        _canonical_json(canonical_rows)
    except (TypeError, ValueError):
        return (None,), {"invalid": True}
    return entries, canonical_rows


def _pricing_config_version(
    *,
    rules: list[ModelPricingRule] | tuple[ModelPricingRule, ...],
    snapshot_id: str | None,
    legacy_canonical: Any,
    supplements: list[dict[str, Any]] | tuple[dict[str, Any], ...],
) -> str:
    sorted_rules = sorted(rules, key=lambda rule: rule.uuid)
    rule_material = [
        [
            rule.uuid,
            rule.provider,
            rule.model,
            rule.kind,
            rule.effective_from.astimezone(UTC).isoformat(),
            rule.rates,
            bool(rule.estimate_list_price),
            rule.catalog_provider or "",
            rule.catalog_model or "",
            rule.catalog_snapshot or "",
        ]
        for rule in sorted_rules
    ]
    supplements_fingerprint = hashlib.sha256(
        _canonical_json(list(supplements)).encode("utf-8")
    ).hexdigest()
    material = {
        "v": 1,
        "rules": rule_material,
        "catalogSnapshotId": snapshot_id,
        "legacyPrices": legacy_canonical,
        "supplementsFingerprint": supplements_fingerprint,
    }
    digest = hashlib.sha256(_canonical_json(material).encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def compute_pricing_config_version(
    space,
    *,
    rules: Any = _UNSET,
    snapshot_id: Any = _UNSET,
) -> str:
    """Compute the deterministic pricing config version for a Space."""
    _, legacy_canonical = _load_legacy_prices()
    if snapshot_id is _UNSET:
        snapshot = pricing._current_snapshot()
        resolved_snapshot_id = snapshot.snapshot_id if snapshot is not None else None
    else:
        resolved_snapshot_id = snapshot_id
    if rules is _UNSET:
        resolved_rules = list(
            ModelPricingRule.objects.filter(space=space, gmt_deleted__isnull=True).order_by("uuid")
        )
    else:
        resolved_rules = list(rules)
    supplements = list(subscription_price_supplements())
    return _pricing_config_version(
        rules=resolved_rules,
        snapshot_id=resolved_snapshot_id,
        legacy_canonical=legacy_canonical,
        supplements=supplements,
    )


def _load_frozen_pricing_book(space) -> FrozenPricingBook:
    legacy_prices, legacy_canonical = _load_legacy_prices()
    snapshot = pricing._current_snapshot()
    snapshot_id = snapshot.snapshot_id if snapshot is not None else None
    rules = tuple(
        ModelPricingRule.objects.filter(space=space, gmt_deleted__isnull=True).order_by(
            "effective_from", "gmt_create", "uuid"
        )
    )
    supplements = tuple(subscription_price_supplements())
    config_version = _pricing_config_version(
        rules=rules,
        snapshot_id=snapshot_id,
        legacy_canonical=legacy_canonical,
        supplements=supplements,
    )
    return FrozenPricingBook(
        legacy_prices=legacy_prices,
        legacy_canonical=legacy_canonical,
        snapshot=snapshot,
        snapshot_id=snapshot_id,
        rules=rules,
        supplements=supplements,
        config_version=config_version,
    )


def _build_indexed_prices(
    book: FrozenPricingBook, *, exclude_rule_uuid: str | None = None
) -> IndexedModelPrices:
    prices: list[Any] = list(book.legacy_prices)
    if book.snapshot is not None:
        for row in book.snapshot.models:
            entry = {
                **row["rates"],
                "provider": row["provider"],
                "model": row["model"],
                "currency": "USD",
                "unitTokens": 1000000,
                "version": book.snapshot.snapshot_id,
                "pricingSource": "catalog",
                "pricingPriority": pricing.PRIORITY["catalog"],
                "valuationBasis": "current_catalog",
                "canonicalModelId": row.get("canonicalModelId") or row["model"],
                "catalogProvider": row["provider"],
                "catalogModel": row["model"],
                "catalogSnapshot": book.snapshot.snapshot_id,
            }
            if row["unsupportedReasons"]:
                entry["unsupportedReason"] = "; ".join(row["unsupportedReasons"])
            prices.append(entry)
    for rule in book.rules:
        if exclude_rule_uuid is not None and rule.uuid == exclude_rule_uuid:
            continue
        prices.append(
            {
                **rule.rates,
                "provider": rule.provider,
                "model": rule.model,
                "currency": "USD",
                "unitTokens": 1000000,
                "version": rule.uuid,
                "effectiveFrom": rule.effective_from.isoformat(),
                "pricingSource": rule.kind,
                "pricingPriority": pricing.PRIORITY[rule.kind],
                "valuationBasis": "effective_price",
                "estimateListPrice": rule.estimate_list_price,
                "catalogProvider": rule.catalog_provider or None,
                "catalogModel": rule.catalog_model or None,
                "catalogSnapshot": rule.catalog_snapshot or None,
            }
        )
    prices.extend(book.supplements)
    return IndexedModelPrices(prices)


def mint_delete_preview_token(
    *, space_uuid: str, rule_uuid: str, pricing_config_version: str
) -> str:
    payload = {
        "v": 1,
        "s": str(space_uuid),
        "r": str(rule_uuid),
        "c": str(pricing_config_version),
    }
    return signing.dumps(payload, salt=_PREVIEW_TOKEN_SALT, compress=False)


def verify_delete_preview_token(
    token: Any,
    *,
    space_uuid: str,
    rule_uuid: str,
    pricing_config_version: str,
) -> None:
    if not isinstance(token, str):
        raise PricingPreviewStaleError("Missing pricing delete preview token")
    cleaned = token.strip()
    if not cleaned or len(cleaned) > _MAX_TOKEN_LENGTH:
        raise PricingPreviewStaleError("Invalid pricing delete preview token")
    try:
        payload = signing.loads(cleaned, salt=_PREVIEW_TOKEN_SALT)
    except (signing.BadSignature, ValueError, TypeError) as exc:
        raise PricingPreviewStaleError("Invalid pricing delete preview token") from exc
    if (
        not isinstance(payload, dict)
        or set(payload) != {"v", "s", "r", "c"}
        or type(payload["v"]) is not int
        or payload["v"] != 1
        or not isinstance(payload["s"], str)
        or not isinstance(payload["r"], str)
        or not isinstance(payload["c"], str)
    ):
        raise PricingPreviewStaleError("Malformed pricing delete preview token")
    if not (
        hmac.compare_digest(payload["s"], str(space_uuid))
        and hmac.compare_digest(payload["r"], str(rule_uuid))
        and hmac.compare_digest(payload["c"], str(pricing_config_version))
    ):
        raise PricingPreviewStaleError("Pricing configuration changed since preview")


def _parse_preview_params(params) -> dict[str, Any]:
    allowed = {"from", "to", "agent_uuid"}
    if set(params) - allowed:
        raise pricing.PricingValidationError(
            "Unknown delete preview query parameter; expected from, to and optional agent_uuid"
        )
    frozen: dict[str, Any] = {}
    for key in ("from", "to"):
        value = params.get(key)
        if not isinstance(value, str) or not value.strip():
            raise pricing.PricingValidationError(
                "Delete preview requires explicit from/to timestamps with timezone"
            )
        text = value.strip()
        try:
            if text.isascii() and text.isdigit():
                boundary = int(text)
            else:
                parsed = parse_datetime(text)
                if parsed is None or timezone.is_naive(parsed):
                    raise ValueError
                delta = parsed.astimezone(UTC) - _EPOCH
                boundary = (delta.days * 86400 + delta.seconds) * 1000 + delta.microseconds // 1000
            if not 0 <= boundary <= _MAX_EPOCH_MS:
                raise OverflowError
        except (ValueError, TypeError, OverflowError):
            raise pricing.PricingValidationError(
                "Delete preview requires explicit from/to timestamps with timezone"
            ) from None
        frozen[key] = boundary
    if frozen["from"] >= frozen["to"] or frozen["to"] - frozen["from"] > MAX_PREVIEW_WINDOW_DAYS * 86400000:
        raise pricing.PricingValidationError(
            f"Delete preview window must be positive and at most {MAX_PREVIEW_WINDOW_DAYS} days"
        )
    raw_agent_uuid = params.get("agent_uuid")
    if raw_agent_uuid not in (None, ""):
        frozen["agent_uuid"] = pricing._identity(raw_agent_uuid, "agent_uuid", 128)
    return frozen


def _agent_display_name(agent: Agent) -> str:
    return agent.custom_name or agent.name


def _inspect_space_sources(
    space,
    *,
    demo_uuid: str | None,
    requested_agent_uuid: str | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, set[str]], dict[str, Agent]]:
    all_space_agents = list(
        Agent.objects.select_related("agent_type").filter(space=space).order_by("id")
    )
    agents_by_uuid = {agent.uuid: agent for agent in all_space_agents}

    active_agents = [
        agent
        for agent in all_space_agents
        if agent.gmt_deleted is None
        and agent.status in TRACE_QUERY_ACTIVE_AGENT_STATUSES
        and agent.agent_type_id is not None
        and agent.agent_type is not None
        and agent.agent_type.status == 1
        and agent.agent_type.gmt_deleted is None
    ]

    active_type_ids = {agent.agent_type_id for agent in active_agents}
    datasources_by_type: dict[int, list[DataSource]] = defaultdict(list)
    if active_type_ids:
        for ds in DataSource.objects.filter(
            agent_type_id__in=active_type_ids,
            datasource_type="traces",
            enabled=1,
            gmt_deleted__isnull=True,
        ).order_by("-is_default", "id"):
            datasources_by_type[ds.agent_type_id].append(ds)

    available_agents: list[dict[str, Any]] = []
    unsupported_agents_by_source: dict[str, list[dict[str, Any]]] = defaultdict(list)
    agent_sources_by_uuid: dict[str, set[str]] = {}

    for agent in active_agents:
        ds_list = datasources_by_type.get(agent.agent_type_id, [])
        systems = {ds.source_system for ds in ds_list if ds.source_system}
        agent_sources_by_uuid[agent.uuid] = systems
        is_demo = demo_uuid is not None and agent.uuid == demo_uuid
        if is_demo and requested_agent_uuid != demo_uuid:
            continue
        has_signoz = "signoz" in systems
        if has_signoz:
            source_system: str | None = "signoz"
            supported = True
        elif ds_list:
            source_system = ds_list[0].source_system
            supported = False
            if not is_demo and source_system:
                unsupported_agents_by_source[source_system].append(
                    {
                        "uuid": agent.uuid,
                        "name": _agent_display_name(agent),
                        "agentProduct": agent.agent_product,
                    }
                )
        else:
            source_system = None
            supported = False

        available_agents.append(
            {
                "uuid": agent.uuid,
                "name": _agent_display_name(agent),
                "agentProduct": agent.agent_product,
                "sourceSystem": source_system,
                "supported": supported,
            }
        )

    available_agents.sort(
        key=lambda item: (not item["supported"], item["name"].casefold(), item["uuid"])
    )

    space_binding_systems: set[str] = set()
    project = get_space_observation_project(space)
    if project is not None:
        for binding in (
            SpaceDatasourceBinding.objects.filter(
                space_observation_project=project,
                datasource_type="traces",
                enabled=1,
                gmt_deleted__isnull=True,
            )
            .exclude(source_system="signoz")
            .order_by("source_system", "id")
        ):
            if binding.source_system:
                space_binding_systems.add(binding.source_system)
        endpoint = project.endpoint_config
        if (
            project.provision_status == 1
            and endpoint is not None
            and endpoint.status == 1
            and endpoint.gmt_deleted is None
            and endpoint.backend_type
            and endpoint.backend_type != "signoz"
            and project.credentials.filter(
                scope="READ",
                status=1,
                gmt_deleted__isnull=True,
            ).exists()
        ):
            space_binding_systems.add(endpoint.backend_type)

    all_unsupported_systems = sorted(
        set(unsupported_agents_by_source.keys()) | space_binding_systems
    )
    unsupported_sources = []
    for source_system in all_unsupported_systems:
        ext_agents = sorted(
            unsupported_agents_by_source.get(source_system, []),
            key=lambda item: (item["name"].casefold(), item["uuid"]),
        )
        unsupported_sources.append(
            {
                "sourceSystem": source_system,
                "agentCount": len(ext_agents),
                "agents": ext_agents,
                "spaceBinding": source_system in space_binding_systems,
            }
        )

    return available_agents, unsupported_sources, agent_sources_by_uuid, agents_by_uuid


def _usd_total(cost: dict[str, Any]) -> Decimal | None:
    if cost.get("currency", "USD") != "USD":
        return None
    raw = cost.get("total")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        amount = Decimal(str(raw))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return amount if amount.is_finite() and amount >= 0 else None


def _format_decimal(value: Decimal) -> str:
    normalized = value.normalize()
    if normalized == 0:
        return "0"
    return format(normalized, "f")


def _canonical_cost_tuple(cost: dict[str, Any]) -> tuple[Any, ...]:
    eq = cost.get("listPriceEquivalent") or {}
    return (
        cost.get("billingMode"),
        cost.get("source"),
        cost.get("pricingSource"),
        cost.get("pricingVersion"),
        cost.get("currency"),
        cost.get("total"),
        cost.get("knownSubtotal"),
        cost.get("reason"),
        eq.get("total"),
        eq.get("reason"),
    )


def _matches_target_rule(obs: dict[str, Any], rule: ModelPricingRule) -> bool:
    attrs = obs.get("attributes") or {}
    raw_provider = obs.get("provider") or attrs.get("gen_ai.provider.name")
    raw_model = (
        obs.get("model")
        or attrs.get("gen_ai.request.model")
        or attrs.get("langfuse.observation.model.name")
    )
    norm_provider = pricing_identity(raw_provider)
    norm_model = pricing_identity(raw_model)
    rule_provider = pricing_identity(rule.provider)
    rule_model = pricing_identity(rule.model)
    if norm_provider and norm_model:
        return (norm_provider, norm_model) == (rule_provider, rule_model)
    if rule.kind == "subscription":
        return (raw_provider, raw_model) == (rule.provider, rule.model)
    return False


def _coverage_with_boundary(
    observations: list[dict[str, Any]],
    *,
    ambiguous: set[tuple[Any, Any]] | frozenset[tuple[Any, Any]],
    unverified_trace_ids: frozenset[str],
) -> dict[str, Any]:
    cov = cost_coverage(observations, _ambiguous_calls=ambiguous)
    if cov["additive"] and any(obs.get("traceId") in unverified_trace_ids for obs in observations):
        cov = unverified_boundary_coverage(cov)
    return cov


def _build_paired_summary(
    pairs: list[tuple[dict[str, Any], dict[str, Any]]],
    *,
    additive: bool,
    ownership_reason: str | None,
) -> dict[str, Any]:
    paired_calls = 0
    unpaired_before_only = 0
    unpaired_after_only = 0
    unpaired_both = 0
    before_sum = Decimal(0)
    after_sum = Decimal(0)

    for obs_before, obs_after in pairs:
        b_amt = _usd_total(obs_before["usage"]["cost"])
        a_amt = _usd_total(obs_after["usage"]["cost"])
        if b_amt is not None and a_amt is not None:
            paired_calls += 1
            before_sum += b_amt
            after_sum += a_amt
        elif b_amt is not None:
            unpaired_before_only += 1
        elif a_amt is not None:
            unpaired_after_only += 1
        else:
            unpaired_both += 1

    if additive and paired_calls > 0:
        before_subtotal: str | None = _format_decimal(before_sum)
        after_subtotal: str | None = _format_decimal(after_sum)
        delta: str | None = _format_decimal(after_sum - before_sum)
    else:
        before_subtotal = None
        after_subtotal = None
        delta = None

    return {
        "billableCalls": len(pairs),
        "pairedCalls": paired_calls,
        "unpairedBeforeOnlyCalls": unpaired_before_only,
        "unpairedAfterOnlyCalls": unpaired_after_only,
        "unpairedBothCalls": unpaired_both,
        "currency": "USD",
        "additive": additive,
        "ownershipReason": ownership_reason,
        "beforeSubtotal": before_subtotal,
        "afterSubtotal": after_subtotal,
        "delta": delta,
    }


def _classify_target_pairs(
    pairs: list[tuple[dict[str, Any], dict[str, Any]]],
) -> dict[str, Any]:
    affected = 0
    unaffected = 0
    fallback = 0
    newly_unpriced = 0
    newly_priced = 0
    other_changed = 0
    first_ns: int | None = None
    first_iso: str | None = None
    last_ns: int | None = None
    last_iso: str | None = None
    fallback_counts: dict[tuple[str | None, str | None, str | None], int] = defaultdict(int)
    newly_unpriced_reasons: dict[str, int] = defaultdict(int)

    for obs_before, obs_after in pairs:
        b_cost = obs_before["usage"]["cost"]
        a_cost = obs_after["usage"]["cost"]
        if _canonical_cost_tuple(b_cost) == _canonical_cost_tuple(a_cost):
            unaffected += 1
            continue
        affected += 1
        start_iso = obs_before.get("startTime")
        start_ns = timestamp_ns(start_iso)
        if start_ns is not None and isinstance(start_iso, str):
            if first_ns is None or start_ns < first_ns:
                first_ns, first_iso = start_ns, start_iso
            if last_ns is None or start_ns > last_ns:
                last_ns, last_iso = start_ns, start_iso

        b_amt = _usd_total(b_cost)
        a_amt = _usd_total(a_cost)
        if b_amt is not None and a_amt is not None:
            fallback += 1
            after_source = (
                "reported"
                if a_cost.get("source") == "reported"
                else (a_cost.get("pricingSource") or "manual")
            )
            target_key = (
                after_source,
                a_cost.get("pricingVersion"),
                a_cost.get("pricingEffectiveFrom"),
            )
            fallback_counts[target_key] += 1
        elif b_amt is not None and a_amt is None:
            newly_unpriced += 1
            after_is_usd = a_cost.get("currency", "USD") == "USD"
            reason = (a_cost.get("reason") or "cost_missing") if after_is_usd else "unsupported_currency"
            newly_unpriced_reasons[reason] += 1
        elif b_amt is None and a_amt is not None:
            newly_priced += 1
        else:
            other_changed += 1

    fallback_targets = [
        {
            "pricingSource": source,
            "version": version,
            "effectiveFrom": effective_from,
            "calls": count,
        }
        for (source, version, effective_from), count in sorted(
            fallback_counts.items(),
            key=lambda item: (-item[1], item[0][0] or "", item[0][1] or "", item[0][2] or ""),
        )
    ]

    return {
        "billableCalls": len(pairs),
        "affectedCalls": affected,
        "unaffectedCalls": unaffected,
        "fallbackCalls": fallback,
        "newlyUnpricedCalls": newly_unpriced,
        "newlyPricedCalls": newly_priced,
        "otherChangedCalls": other_changed,
        "firstAffectedAt": first_iso,
        "lastAffectedAt": last_iso,
        "fallbackTargets": fallback_targets,
        "newlyUnpricedReasons": dict(sorted(newly_unpriced_reasons.items())),
    }


def _read_raw_evidence(
    *,
    provider: SignozTraceProvider,
    query: BaseTraceQuery,
    prices_before: IndexedModelPrices,
    window_from: int,
    window_to: int,
) -> tuple[list[dict[str, Any]], frozenset[str]]:
    snapshot = query_snapshot_window(
        provider,
        query,
        raw=True,
        include_metrics=False,
        _prices=prices_before,
        pricing_context=True,
        raw_spans_only=True,
    )
    if snapshot is not None:
        selected_details, snapshot_meta = snapshot
        if (
            snapshot_meta.get("complete") is not True
            or snapshot_meta.get("from") != window_from
            or snapshot_meta.get("to") != window_to
        ):
            raise TraceQueryServiceError(
                "Delete preview requires a verified complete native window; narrow the range and retry",
                3035,
            )
        if snapshot_meta.get("pricingContext") == "v1":
            unverified_trace_ids: frozenset[str] = frozenset()
        else:
            unverified_trace_ids = frozenset(
                snapshot_meta.get("unverifiedRawTraceIds")
                or (detail["traceId"] for detail in selected_details if detail.get("traceId"))
            )
        return selected_details, unverified_trace_ids

    collected = provider.collect_traces(query, _prices=prices_before)
    collected_meta = collected.get("meta") or {}
    if (
        collected_meta.get("complete") is not True
        or collected_meta.get("from") != window_from
        or collected_meta.get("to") != window_to
    ):
        raise TraceQueryServiceError(
            "Delete preview requires a verified complete native window; narrow the range and retry",
            3035,
        )
    selected_details = collected.get("data") or []
    unverified_trace_ids = frozenset(
        detail["traceId"] for detail in selected_details if isinstance(detail, dict) and detail.get("traceId")
    )
    return selected_details, unverified_trace_ids


def preview_rule_deletion(*, space, user, rule_id: str, params) -> dict[str, Any]:
    """Preview affected calls, coverage shifts, and paired cost delta for deleting a rule."""
    frozen = _parse_preview_params(params)

    book = _load_frozen_pricing_book(space)
    target_rule = next((rule for rule in book.rules if rule.uuid == rule_id), None)
    if target_rule is None:
        raise PricingRuleNotFound("Pricing rule not found")

    requested_agent_uuid = frozen.get("agent_uuid")
    selected_agent: Agent | None = None
    if requested_agent_uuid is not None:
        selected_agent = (
            Agent.objects.select_related("agent_type")
            .filter(space=space, uuid=requested_agent_uuid, gmt_deleted__isnull=True)
            .first()
        )
        if selected_agent is None:
            raise pricing.InventoryScopeNotFound("Agent not found in this Space")

    demo_uuid = reserved_demo_agent_uuid(space)
    available_agents, unsupported_sources, agent_sources_by_uuid, agents_by_uuid = (
        _inspect_space_sources(
            space,
            demo_uuid=demo_uuid,
            requested_agent_uuid=requested_agent_uuid,
        )
    )

    preview_token = mint_delete_preview_token(
        space_uuid=str(space.uuid),
        rule_uuid=target_rule.uuid,
        pricing_config_version=book.config_version,
    )
    base_response = {
        "rule": pricing.serialize_rule(target_rule),
        "window": {
            "from": frozen["from"],
            "to": frozen["to"],
            "maxDays": MAX_PREVIEW_WINDOW_DAYS,
        },
        "scope": {
            "deletionScope": "space",
            "agentUuid": selected_agent.uuid if selected_agent is not None else None,
            "agentName": _agent_display_name(selected_agent) if selected_agent is not None else None,
            "agentProduct": selected_agent.agent_product if selected_agent is not None else None,
        },
        "availableAgents": available_agents,
        "pricingConfigVersion": book.config_version,
        "previewToken": preview_token,
        "warnings": list(pricing.WARNINGS),
    }

    query_params: dict[str, Any] = {"from": frozen["from"], "to": frozen["to"]}
    if selected_agent is not None:
        query_params["agent_uuid"] = selected_agent.uuid
        query_params["agent_product"] = selected_agent.agent_product
    query = BaseTraceQuery(space, user, query_params)

    try:
        resolve_signoz_runtime_config(query)
        signoz_ready = True
    except TraceQueryServiceError:
        signoz_ready = False

    if not signoz_ready:
        if selected_agent is not None:
            selected_sources = agent_sources_by_uuid.get(selected_agent.uuid, set())
            has_external = bool(selected_sources - {"signoz"})
            partial_reason = (
                "unsupported_external_source_selected"
                if has_external
                else "signoz_not_configured"
            )
        else:
            partial_reason = "signoz_not_configured"
        return {
            **base_response,
            "coverage": {
                "telemetryEvaluated": False,
                "complete": False,
                "provider": None,
                "partialReasons": [partial_reason],
                "unsupportedSources": unsupported_sources,
            },
            "impact": None,
            "overall": None,
            "agents": [],
        }

    prices_before = _build_indexed_prices(book)
    prices_after = _build_indexed_prices(book, exclude_rule_uuid=target_rule.uuid)

    provider = SignozTraceProvider()
    selected_details, unverified_trace_ids = _read_raw_evidence(
        provider=provider,
        query=query,
        prices_before=prices_before,
        window_from=frozen["from"],
        window_to=frozen["to"],
    )

    exclude_demo_uuid = demo_uuid if selected_details and selected_agent is None else None
    space_uuid = str(space.uuid)
    observations_before: list[dict[str, Any]] = []
    observations_after: list[dict[str, Any]] = []
    context_observations: list[dict[str, Any]] = []

    try:
        for detail in selected_details:
            trace_id = detail["traceId"]
            for span in detail.get("spans") or ():
                obs_before = project_observation(
                    span, project_id=space_uuid, trace_id=trace_id, prices=prices_before
                )
                if (
                    exclude_demo_uuid is not None
                    and (obs_before.get("resourceAttributes") or {}).get("aivision.agent.id")
                    == exclude_demo_uuid
                ):
                    continue
                obs_after = project_observation(
                    span, project_id=space_uuid, trace_id=trace_id, prices=prices_after
                )
                observations_before.append(obs_before)
                observations_after.append(obs_after)
            for span in detail.get("contextSpans") or ():
                ctx_obs = project_observation(
                    span, project_id=space_uuid, trace_id=trace_id, prices=()
                )
                if (
                    exclude_demo_uuid is not None
                    and (ctx_obs.get("resourceAttributes") or {}).get("aivision.agent.id")
                    == exclude_demo_uuid
                ):
                    continue
                context_observations.append(ctx_obs)
    except (ValueError, TypeError, KeyError, OverflowError, OSError) as exc:
        raise TraceQueryServiceError(
            f"Invalid complete Trace snapshot: {exc}", 3035
        ) from exc

    ambiguous = ambiguous_call_ids([*observations_before, *context_observations])

    from_ns = frozen["from"] * 1_000_000
    to_ns = frozen["to"] * 1_000_000
    paired_by_key: dict[tuple[Any, Any], tuple[dict[str, Any], dict[str, Any]]] = {}
    for obs_before, obs_after in zip(observations_before, observations_after, strict=True):
        if obs_before.get("type") not in {"GENERATION", "EMBEDDING"}:
            continue
        stamp = timestamp_ns(obs_before.get("startTime"))
        if stamp is None or not (from_ns <= stamp < to_ns):
            continue
        key = (obs_before.get("traceId"), obs_before.get("id"))
        paired_by_key[key] = (obs_before, obs_after)

    overall_pairs = list(paired_by_key.values())
    overall_before_list = [pair[0] for pair in overall_pairs]
    overall_after_list = [pair[1] for pair in overall_pairs]
    overall_before_cov = _coverage_with_boundary(
        overall_before_list, ambiguous=ambiguous, unverified_trace_ids=unverified_trace_ids
    )
    overall_after_cov = _coverage_with_boundary(
        overall_after_list, ambiguous=ambiguous, unverified_trace_ids=unverified_trace_ids
    )
    overall_paired = _build_paired_summary(
        overall_pairs,
        additive=bool(overall_before_cov["additive"]),
        ownership_reason=overall_before_cov.get("ownershipReason"),
    )

    target_pairs = [
        pair
        for pair in overall_pairs
        if _matches_target_rule(pair[0], target_rule)
        or _canonical_cost_tuple(pair[0]["usage"]["cost"])
        != _canonical_cost_tuple(pair[1]["usage"]["cost"])
    ]
    target_before_list = [pair[0] for pair in target_pairs]
    target_after_list = [pair[1] for pair in target_pairs]
    impact_before_cov = _coverage_with_boundary(
        target_before_list, ambiguous=ambiguous, unverified_trace_ids=unverified_trace_ids
    )
    impact_after_cov = _coverage_with_boundary(
        target_after_list, ambiguous=ambiguous, unverified_trace_ids=unverified_trace_ids
    )
    impact_paired = _build_paired_summary(
        target_pairs,
        additive=bool(impact_before_cov["additive"]),
        ownership_reason=impact_before_cov.get("ownershipReason"),
    )
    impact_counts = _classify_target_pairs(target_pairs)

    by_agent: dict[str | None, list[tuple[dict[str, Any], dict[str, Any]]]] = defaultdict(list)
    for pair in target_pairs:
        raw_owner = (pair[0].get("resourceAttributes") or {}).get("aivision.agent.id")
        owner_uuid = raw_owner.strip() if isinstance(raw_owner, str) and raw_owner.strip() else None
        by_agent[owner_uuid].append(pair)

    agent_rows = []
    for owner_uuid, agent_pairs in by_agent.items():
        agent_before = [pair[0] for pair in agent_pairs]
        agent_cov = _coverage_with_boundary(
            agent_before, ambiguous=ambiguous, unverified_trace_ids=unverified_trace_ids
        )
        agent_paired = _build_paired_summary(
            agent_pairs,
            additive=bool(agent_cov["additive"]),
            ownership_reason=agent_cov.get("ownershipReason"),
        )
        agent_counts = _classify_target_pairs(agent_pairs)
        agent_obj = agents_by_uuid.get(owner_uuid) if owner_uuid else None
        sample_res = agent_pairs[0][0].get("resourceAttributes") or {}
        agent_product = (
            agent_obj.agent_product
            if agent_obj is not None
            else (sample_res.get("aivision.agent.product") or sample_res.get("ant.agent.product"))
        )
        agent_rows.append(
            {
                "agentUuid": owner_uuid or "",
                "name": _agent_display_name(agent_obj) if agent_obj is not None else (owner_uuid or ""),
                "agentProduct": agent_product,
                "billableCalls": agent_counts["billableCalls"],
                "affectedCalls": agent_counts["affectedCalls"],
                "fallbackCalls": agent_counts["fallbackCalls"],
                "newlyUnpricedCalls": agent_counts["newlyUnpricedCalls"],
                "newlyPricedCalls": agent_counts["newlyPricedCalls"],
                "otherChangedCalls": agent_counts["otherChangedCalls"],
                "firstAffectedAt": agent_counts["firstAffectedAt"],
                "lastAffectedAt": agent_counts["lastAffectedAt"],
                "pairedCalls": agent_paired["pairedCalls"],
                "pairedDelta": agent_paired["delta"],
                "additive": agent_paired["additive"],
                "ownershipReason": agent_paired["ownershipReason"],
            }
        )
    agent_rows.sort(
        key=lambda row: (-row["affectedCalls"], -row["billableCalls"], row["agentUuid"] or "")
    )

    coverage_complete = True
    partial_reasons: list[str] = []
    if unsupported_sources:
        coverage_complete = False
        partial_reasons.append("unsupported_external_sources")
    for cov in (impact_before_cov, overall_before_cov):
        if not cov["additive"]:
            coverage_complete = False
            reason = (
                UNVERIFIED_BOUNDARY_OWNERSHIP_REASON
                if cov.get("ownershipReason") == UNVERIFIED_BOUNDARY_OWNERSHIP_REASON
                else "non_additive_ownership"
            )
            if reason not in partial_reasons:
                partial_reasons.append(reason)

    return {
        **base_response,
        "coverage": {
            "telemetryEvaluated": True,
            "complete": coverage_complete,
            "provider": "signoz",
            "partialReasons": partial_reasons,
            "unsupportedSources": unsupported_sources,
        },
        "impact": {
            **impact_counts,
            "before": impact_before_cov,
            "after": impact_after_cov,
            "paired": impact_paired,
        },
        "overall": {
            "before": overall_before_cov,
            "after": overall_after_cov,
            "paired": overall_paired,
        },
        "agents": agent_rows,
    }
