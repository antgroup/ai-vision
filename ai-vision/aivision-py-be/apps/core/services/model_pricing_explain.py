"""Read-only pricing rule timeline and effective-rule explanation.

Reuses the canonical selection, precedence, subscription, official base-rate,
and tariff validation logic from ``usage.py`` and ``tariffs.py`` so explained
rules match trace cost valuation across every priority tier and boundary.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from apps.core.services.tariffs import TariffError, normalize_tariff
from apps.core.trace_query.semantics.usage import (
    _can_use_base_tariff,
    _current_catalog,
    _decimal,
    _lookup_candidates,
    _price_time,
    _prices_valid,
    _resolve_official_base_price,
    _select_price_decision,
    _select_subscription_marker,
    _thaw_price,
    pricing_identity,
)

SCALAR_RATE_KEYS = ("input", "output", "cacheReadInput", "cacheWriteInput", "reasoning")
_MIN_UTC = datetime.min.replace(tzinfo=UTC)

_REASON_DETAILS = {
    "provider_unknown": ("unknown", "unknown_provider", "Billing provider is unknown."),
    "model_unknown": ("unknown", "unknown_model", "Model identifier is unknown."),
    "invalid_price_configuration": (
        "unknown",
        "invalid_price_configuration",
        "Price configuration is invalid.",
    ),
    "price_not_configured": (
        "unknown",
        "no_price_configured",
        "No pricing rule or catalog entry is configured for this provider and model.",
    ),
    "price_not_effective": (
        "unknown",
        "no_rule_effective_yet",
        "Configured pricing rules are not effective at the selected time.",
    ),
    "ambiguous_price_configuration": (
        "ambiguous",
        "ambiguous_priority_and_effective_time",
        "Multiple active rules tie at the highest priority and effective timestamp.",
    ),
}

_MATCH_SUMMARIES = {
    "highest_priority_tier": "Selected by highest rule priority tier.",
    "latest_effective_from": "Selected as the latest effective version in the winning priority tier.",
    "only_effective_rule": "Selected as the only effective rule at this time.",
    "catalog_fallback": "Selected from the current catalog fallback.",
    "reference_overrides_unsupported_catalog": (
        "Confirmed reference rule replaces an unsupported current catalog entry."
    ),
    "subscription_marker_active": "Active subscription marker classifies this model under subscription billing.",
    "explicit_subscription_mode": "Explicit subscription billing mode applies at this time.",
    "unsupported_rule": "Matched rule contains unsupported pricing conditions.",
    "invalid_price_configuration": "Matched rule has invalid pricing configuration.",
    "missing_required_rates": "Matched scalar rule is missing required input or output rates.",
}


def _iso_utc(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value is not None else None


def _exact_decimal_str(value: Any) -> str | None:
    number = _decimal(value)
    return format(number, "f") if number is not None else None


def _unit_tokens(value: Any) -> int | None:
    number = _decimal(value)
    if number is None or not number or number != number.to_integral_value():
        return None
    return int(number)


def _validate_stored_tariff(raw: Any) -> dict[str, Any]:
    """Verify a stored tariff has every normalized field required by calculate_tariff."""
    if not isinstance(raw, dict):
        raise TariffError("Tariff must be an object")
    required_top = {"currency", "usdPerCurrencyUnit", "discount", "rates", "overrides"}
    if not required_top <= raw.keys():
        raise TariffError("Stored tariff is missing required normalized fields")
    if not isinstance(raw["rates"], dict) or any(
        not isinstance(rate, dict) or "per" not in rate
        for rate in raw["rates"].values()
    ):
        raise TariffError("Stored tariff rates require explicit price and per fields")
    if not isinstance(raw["overrides"], list) or any(
        not isinstance(override, dict)
        or not isinstance(override.get("rates"), dict)
        or any(
            not isinstance(rate, dict) or "per" not in rate
            for rate in override["rates"].values()
        )
        for override in raw["overrides"]
    ):
        raise TariffError("Stored tariff overrides require explicit price and per fields")
    return normalize_tariff(raw)


def _validate_selected_rule(item: Mapping[str, Any]) -> tuple[str | None, str | None]:
    if item.get("unsupportedReason"):
        return str(item["unsupportedReason"]), "unsupported_rule"
    if "tariff" in item:
        try:
            _validate_stored_tariff(_thaw_price(item["tariff"]))
        except (TariffError, TypeError, ValueError, KeyError):
            return "invalid_price_configuration", "invalid_price_configuration"
        return None, None
    unit = _decimal(item.get("unitTokens"))
    if not unit or item.get("currency", "USD") != "USD" or not item.get("version"):
        return "invalid_price_configuration", "invalid_price_configuration"
    if _decimal(item.get("input")) is None or _decimal(item.get("output")) is None:
        return "price_bucket_missing", "missing_required_rates"
    return None, None


def _entry_invalid_reason(item: Mapping[str, Any]) -> str | None:
    if item.get("pricingSource") == "subscription":
        return "invalid_price_configuration" if _price_time(item.get("effectiveFrom")) is None else None
    if (
        not _current_catalog(item) and _price_time(item.get("effectiveFrom")) is None
        or type(item.get("pricingPriority", 350)) is not int
    ):
        return "invalid_price_configuration"
    if item.get("unsupportedReason"):
        return None
    if "tariff" in item:
        try:
            _validate_stored_tariff(_thaw_price(item["tariff"]))
        except (TariffError, TypeError, ValueError, KeyError):
            return "invalid_price_configuration"
        return None
    unit = _decimal(item.get("unitTokens"))
    if not unit or item.get("currency", "USD") != "USD" or not item.get("version"):
        return "invalid_price_configuration"
    return None


def _build_rule_entry(
    item: Mapping[str, Any],
    *,
    idx: int,
    used_ids: set[str],
    space_rule_meta: Mapping[str, datetime | None] | None,
) -> dict[str, Any]:
    version = item.get("version")
    is_space_rule = (
        isinstance(version, str) and version in space_rule_meta
        if space_rule_meta is not None
        else False
    )
    is_catalog = _current_catalog(item)
    source = item.get("pricingSource")
    raw_priority = item.get("pricingPriority", 350)
    priority = raw_priority if type(raw_priority) is int else None
    inferred_space_rule = (
        space_rule_meta is None
        and priority != 350
        and source in ("manual", "alias", "reference", "subscription")
    )

    if is_catalog:
        origin = "catalog"
        kind = "catalog"
        pricing_source = "catalog"
        valuation_basis = "current_catalog"
    elif source == "subscription":
        origin = "space_rule" if (is_space_rule or inferred_space_rule) else "legacy"
        kind = "subscription"
        pricing_source = "subscription"
        valuation_basis = "subscription"
    elif is_space_rule or inferred_space_rule:
        origin = "space_rule"
        kind = source if source in ("manual", "alias", "reference") else "manual"
        pricing_source = source or "manual"
        valuation_basis = item.get("valuationBasis") or "effective_price"
    else:
        origin = "legacy"
        kind = "legacy"
        pricing_source = source or "manual"
        valuation_basis = item.get("valuationBasis") or "effective_price"

    if is_space_rule:
        base_id = version
    elif is_catalog:
        base_id = f"catalog:{item.get('catalogSnapshot') or version or 'current'}"
    elif inferred_space_rule and isinstance(version, str) and version:
        base_id = version
    else:
        base_id = f"legacy:{version}" if isinstance(version, str) and version else f"legacy:{idx}"
    entry_id = f"{base_id}:{idx}" if base_id in used_ids else base_id
    used_ids.add(entry_id)

    effective_dt = None if is_catalog else _price_time(item.get("effectiveFrom"))
    invalid_reason = _entry_invalid_reason(item)
    unsupported = str(item["unsupportedReason"]) if item.get("unsupportedReason") else None

    tariff = None
    rates: dict[str, str | None] = {}
    currency = item.get("currency", "USD") if isinstance(item.get("currency", "USD"), str) else "USD"
    unit_tokens = None

    if source == "subscription":
        currency = "USD"
    elif "tariff" in item:
        raw_tariff = _thaw_price(item["tariff"])
        if invalid_reason is None and isinstance(raw_tariff, dict):
            tariff = raw_tariff
            if isinstance(raw_tariff.get("currency"), str):
                currency = raw_tariff["currency"]
    else:
        rates = {key: _exact_decimal_str(item.get(key)) for key in SCALAR_RATE_KEYS}
        unit_tokens = _unit_tokens(item.get("unitTokens"))

    created_dt = space_rule_meta.get(version) if (space_rule_meta is not None and is_space_rule) else None

    return {
        "id": entry_id,
        "uuid": version if is_space_rule else None,
        "version": version if isinstance(version, str) else None,
        "origin": origin,
        "kind": kind,
        "pricingSource": pricing_source,
        "valuationBasis": valuation_basis,
        "priority": priority,
        "currency": currency,
        "unitTokens": unit_tokens,
        "rates": rates,
        "tariff": tariff,
        "estimateListPrice": bool(item.get("estimateListPrice", False)),
        "effectiveFrom": _iso_utc(effective_dt),
        "createdAt": _iso_utc(created_dt),
        "catalogProvider": item.get("catalogProvider") or None,
        "catalogModel": item.get("catalogModel") or None,
        "catalogSnapshot": item.get("catalogSnapshot") or None,
        "unsupportedReason": unsupported,
        "invalid": invalid_reason is not None,
        "invalidReason": invalid_reason,
    }


def _rule_summary_ref(entry: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if entry is None:
        return None
    return {
        "id": entry["id"],
        "uuid": entry["uuid"],
        "version": entry["version"],
        "kind": entry["kind"],
        "pricingSource": entry["pricingSource"],
        "priority": entry["priority"],
        "effectiveFrom": entry["effectiveFrom"],
    }


def _explain_list_price_equivalent(
    *,
    provider: str | None,
    model: str | None,
    prices: Any,
) -> dict[str, Any]:
    selected, is_supplement = _resolve_official_base_price(provider, model, prices)
    if selected is None:
        return {
            "available": False,
            "reason": "official_model_price_unavailable",
            "pricingSource": None,
            "valuationBasis": None,
            "provider": provider,
            "model": model,
            "currency": "USD",
            "unitTokens": None,
            "rates": {},
            "catalogProvider": None,
            "catalogModel": None,
            "catalogSnapshot": None,
            "version": None,
            "omittedConditions": None,
            "publisherTariff": None,
        }

    pricing_source = selected["pricingSource"] if is_supplement else "official_catalog"
    valuation_basis = "publisher_base_rate" if is_supplement else "official_base_catalog"
    publisher_tariff = (
        _thaw_price(selected["publisherTariff"])
        if is_supplement and isinstance(selected.get("publisherTariff"), dict)
        else None
    )
    raw_unsupported = selected.get("unsupportedReason")
    omitted_conditions = None
    reason = None
    if isinstance(raw_unsupported, str) and raw_unsupported:
        if _can_use_base_tariff(raw_unsupported):
            omitted_conditions = raw_unsupported
        else:
            reason = raw_unsupported

    rates = {key: _exact_decimal_str(selected.get(key)) for key in SCALAR_RATE_KEYS}
    unit_tokens = _unit_tokens(selected.get("unitTokens"))
    currency = selected.get("currency", "USD") if isinstance(selected.get("currency", "USD"), str) else "USD"
    if reason is None:
        if not unit_tokens or currency != "USD" or not selected.get("version"):
            reason = "invalid_price_configuration"
        elif _decimal(selected.get("input")) is None or _decimal(selected.get("output")) is None:
            reason = "price_bucket_missing"

    return {
        "available": reason is None,
        "reason": reason,
        "pricingSource": pricing_source,
        "valuationBasis": valuation_basis,
        "provider": selected.get("provider"),
        "model": selected.get("model"),
        "currency": currency,
        "unitTokens": unit_tokens,
        "rates": rates,
        "catalogProvider": selected.get("catalogProvider") or None,
        "catalogModel": selected.get("catalogModel") or None,
        "catalogSnapshot": selected.get("catalogSnapshot") or None,
        "version": selected.get("version") if isinstance(selected.get("version"), str) else None,
        "omittedConditions": omitted_conditions,
        "publisherTariff": publisher_tariff,
    }


def _empty_resolution(
    *,
    status: str,
    reason: str | None,
    explanation_code: str,
    summary: str,
    billing_mode: str | None,
    competing_rules: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    competing = competing_rules or []
    winning_priority = competing[0]["priority"] if competing else None
    winning_effective = competing[0]["effectiveFrom"] if competing else None
    return {
        "status": status,
        "reason": reason,
        "explanationCode": explanation_code,
        "why": {
            "code": explanation_code,
            "summary": summary,
            "winningPriority": winning_priority,
            "winningEffectiveFrom": winning_effective,
            "bypassedUnsupportedCatalog": None,
            "shadowedCount": 0,
            "competingCount": len(competing),
        },
        "billingMode": billing_mode,
        "pricingSource": None,
        "valuationBasis": None,
        "effectiveFrom": None,
        "version": None,
        "uuid": None,
        "currency": None,
        "unitTokens": None,
        "rates": None,
        "tariff": None,
        "catalogProvider": None,
        "catalogModel": None,
        "catalogSnapshot": None,
        "matchedRule": None,
        "competingRules": competing,
        "listPriceEquivalent": None,
    }


def _build_paygo_resolution(
    price: Mapping[str, Any] | None,
    reason: str | None,
    effective: tuple[Mapping[str, Any], ...],
    competing: tuple[Mapping[str, Any], ...],
    bypassed: tuple[Mapping[str, Any], ...],
    *,
    billing_mode: str | None,
    entries_by_obj: Mapping[int, dict[str, Any]],
) -> dict[str, Any]:
    if reason is not None:
        status, code, summary = _REASON_DETAILS.get(
            reason,
            ("unknown", "invalid_price_configuration", str(reason)),
        )
        competing_entries = [entries_by_obj[id(item)] for item in competing if id(item) in entries_by_obj]
        return _empty_resolution(
            status=status,
            reason=reason,
            explanation_code=code,
            summary=summary,
            billing_mode=billing_mode,
            competing_rules=competing_entries,
        )

    assert price is not None
    entry = entries_by_obj[id(price)]
    bypassed_ref = (
        _rule_summary_ref(entries_by_obj[id(bypassed[0])])
        if bypassed and id(bypassed[0]) in entries_by_obj
        else None
    )
    validation_reason, validation_code = _validate_selected_rule(price)
    if validation_reason is not None:
        status = "unknown"
        final_reason = validation_reason
        code = validation_code or "invalid_price_configuration"
    else:
        status = "matched"
        final_reason = None
        other_effective = [item for item in effective if id(item) != id(price)]
        winner_priority = entry["priority"]
        same_tier_older = [
            item for item in other_effective
            if item.get("pricingPriority", 350) == winner_priority
        ]
        lower_tier = [
            item for item in other_effective
            if winner_priority is not None and item.get("pricingPriority", 350) < winner_priority
        ]
        if bypassed and entry["pricingSource"] == "reference":
            code = "reference_overrides_unsupported_catalog"
        elif same_tier_older:
            code = "latest_effective_from"
        elif lower_tier:
            code = "highest_priority_tier"
        elif entry["origin"] == "catalog":
            code = "catalog_fallback"
        else:
            code = "only_effective_rule"

    is_scalar = entry["tariff"] is None and entry["pricingSource"] != "subscription"
    return {
        "status": status,
        "reason": final_reason,
        "explanationCode": code,
        "why": {
            "code": code,
            "summary": _MATCH_SUMMARIES.get(code, code),
            "winningPriority": entry["priority"],
            "winningEffectiveFrom": entry["effectiveFrom"],
            "bypassedUnsupportedCatalog": bypassed_ref,
            "shadowedCount": 0,
            "competingCount": 0,
        },
        "billingMode": billing_mode,
        "pricingSource": entry["pricingSource"],
        "valuationBasis": entry["valuationBasis"],
        "effectiveFrom": entry["effectiveFrom"],
        "version": entry["version"],
        "uuid": entry["uuid"],
        "currency": entry["currency"],
        "unitTokens": entry["unitTokens"],
        "rates": dict(entry["rates"]) if is_scalar else None,
        "tariff": entry["tariff"],
        "catalogProvider": entry["catalogProvider"],
        "catalogModel": entry["catalogModel"],
        "catalogSnapshot": entry["catalogSnapshot"],
        "matchedRule": entry,
        "competingRules": [],
        "listPriceEquivalent": None,
    }


def _resolve_at(
    at_dt: datetime,
    *,
    norm_provider: str | None,
    norm_model: str | None,
    prices: Any,
    markers: list[Mapping[str, Any]],
    paygo_prices: Any,
    billing_mode: str | None,
    response_model: str | None,
    entries_by_obj: Mapping[int, dict[str, Any]],
    include_list_price_equivalent: bool,
) -> dict[str, Any]:
    at_iso = _iso_utc(at_dt)
    if billing_mode == "pay_as_you_go":
        price, _, reason, effective, competing, bypassed = _select_price_decision(
            norm_provider, norm_model, paygo_prices, at_iso
        )
        return _build_paygo_resolution(
            price,
            reason,
            effective,
            competing,
            bypassed,
            billing_mode="pay_as_you_go",
            entries_by_obj=entries_by_obj,
        )

    if billing_mode == "subscription":
        marker, competing_markers, marker_error = _select_subscription_marker(markers, at_iso)
        matched_entry = entries_by_obj[id(marker)] if marker is not None and id(marker) in entries_by_obj else None
        competing_entries = (
            [entries_by_obj[id(item)] for item in competing_markers if id(item) in entries_by_obj]
            if marker_error == "ambiguous_price_configuration"
            else []
        )
        code = "subscription_marker_active" if matched_entry is not None else "explicit_subscription_mode"
        resolved_model = pricing_identity(response_model) or norm_model
        equivalent = (
            _explain_list_price_equivalent(provider=norm_provider, model=resolved_model, prices=prices)
            if include_list_price_equivalent
            else None
        )
        top_entry = matched_entry or (competing_entries[0] if competing_entries else None)
        return {
            "status": "subscription",
            "reason": "subscription_billing",
            "explanationCode": code,
            "why": {
                "code": code,
                "summary": _MATCH_SUMMARIES[code],
                "winningPriority": top_entry["priority"] if top_entry else None,
                "winningEffectiveFrom": top_entry["effectiveFrom"] if top_entry else None,
                "bypassedUnsupportedCatalog": None,
                "shadowedCount": 0,
                "competingCount": len(competing_entries),
            },
            "billingMode": "subscription",
            "pricingSource": "subscription",
            "valuationBasis": "subscription",
            "effectiveFrom": matched_entry["effectiveFrom"] if matched_entry else None,
            "version": matched_entry["version"] if matched_entry else None,
            "uuid": matched_entry["uuid"] if matched_entry else None,
            "currency": "USD",
            "unitTokens": None,
            "rates": None,
            "tariff": None,
            "catalogProvider": None,
            "catalogModel": None,
            "catalogSnapshot": None,
            "matchedRule": matched_entry,
            "competingRules": competing_entries,
            "listPriceEquivalent": equivalent,
        }

    if markers:
        marker, competing_markers, marker_error = _select_subscription_marker(markers, at_iso)
        if marker_error is not None:
            status, code, summary = _REASON_DETAILS.get(
                marker_error,
                ("unknown", "invalid_price_configuration", str(marker_error)),
            )
            competing_entries = [
                entries_by_obj[id(item)] for item in competing_markers if id(item) in entries_by_obj
            ]
            return _empty_resolution(
                status=status,
                reason=marker_error,
                explanation_code=code,
                summary=summary,
                billing_mode=None,
                competing_rules=competing_entries,
            )
        if marker is not None:
            matched_entry = entries_by_obj[id(marker)]
            resolved_model = pricing_identity(response_model) or norm_model
            equivalent = (
                _explain_list_price_equivalent(provider=norm_provider, model=resolved_model, prices=prices)
                if include_list_price_equivalent
                else None
            )
            return {
                "status": "subscription",
                "reason": "subscription_billing",
                "explanationCode": "subscription_marker_active",
                "why": {
                    "code": "subscription_marker_active",
                    "summary": _MATCH_SUMMARIES["subscription_marker_active"],
                    "winningPriority": matched_entry["priority"],
                    "winningEffectiveFrom": matched_entry["effectiveFrom"],
                    "bypassedUnsupportedCatalog": None,
                    "shadowedCount": 0,
                    "competingCount": 0,
                },
                "billingMode": "subscription",
                "pricingSource": "subscription",
                "valuationBasis": "subscription",
                "effectiveFrom": matched_entry["effectiveFrom"],
                "version": matched_entry["version"],
                "uuid": matched_entry["uuid"],
                "currency": "USD",
                "unitTokens": None,
                "rates": None,
                "tariff": None,
                "catalogProvider": None,
                "catalogModel": None,
                "catalogSnapshot": None,
                "matchedRule": matched_entry,
                "competingRules": [],
                "listPriceEquivalent": equivalent,
            }

    price, _, reason, effective, competing, bypassed = _select_price_decision(
        norm_provider, norm_model, paygo_prices, at_iso
    )
    return _build_paygo_resolution(
        price,
        reason,
        effective,
        competing,
        bypassed,
        billing_mode=None,
        entries_by_obj=entries_by_obj,
    )


def _classify_saved_versions(
    candidates: list[Mapping[str, Any]],
    entries_by_obj: Mapping[int, dict[str, Any]],
    *,
    at_dt: datetime,
    billing_mode: str | None,
    resolution: Mapping[str, Any],
) -> list[dict[str, Any]]:
    winner_entry = resolution["matchedRule"]
    winner_id = winner_entry["id"] if winner_entry is not None else None
    winner_ref = _rule_summary_ref(winner_entry)
    competing_entries = resolution["competingRules"]
    competing_ids = {entry["id"] for entry in competing_entries}

    versions = []
    for item in candidates:
        entry = entries_by_obj[id(item)]
        is_catalog = entry["origin"] == "catalog"
        eff_dt = None if is_catalog else _price_time(item.get("effectiveFrom"))
        is_selected = winner_id is not None and entry["id"] == winner_id
        is_competing = entry["id"] in competing_ids

        overridden_by = None
        override_reason = None

        if is_selected:
            status = "fallback" if is_catalog else "current"
        elif is_competing:
            status = "fallback" if is_catalog else "current"
            override_reason = "ambiguous_tie"
        elif entry["invalid"] and eff_dt is None and not is_catalog:
            if resolution["status"] == "subscription":
                status = "shadowed"
                overridden_by = winner_ref
                override_reason = (
                    "bypassed_by_subscription_mode"
                    if billing_mode == "subscription"
                    else "subscription_marker_active"
                )
            else:
                status = "current"
        elif not is_catalog and eff_dt is not None and eff_dt > at_dt:
            status = "scheduled"
        elif billing_mode == "pay_as_you_go" and entry["pricingSource"] == "subscription":
            status = "shadowed"
            overridden_by = winner_ref
            override_reason = "bypassed_by_pay_as_you_go_mode"
        elif billing_mode == "subscription" and entry["pricingSource"] != "subscription":
            status = "shadowed"
            overridden_by = winner_ref
            override_reason = "bypassed_by_subscription_mode"
        elif resolution["status"] == "subscription":
            if entry["pricingSource"] == "subscription":
                superseding_ref = winner_ref or (
                    _rule_summary_ref(competing_entries[0]) if competing_entries else None
                )
                if superseding_ref is not None:
                    status = "past"
                    overridden_by = superseding_ref
                    override_reason = "newer_effective_from"
                else:
                    status = "shadowed"
                    override_reason = "bypassed_by_subscription_mode"
            else:
                status = "shadowed"
                overridden_by = winner_ref
                override_reason = "subscription_marker_active"
        elif resolution["status"] == "ambiguous" and competing_entries:
            top = competing_entries[0]
            top_ref = _rule_summary_ref(top)
            if top["pricingSource"] == "subscription":
                if entry["pricingSource"] == "subscription":
                    status = "past"
                    overridden_by = top_ref
                    override_reason = "newer_effective_from"
                else:
                    status = "shadowed"
                    overridden_by = top_ref
                    override_reason = "subscription_marker_active"
            elif is_catalog and entry["unsupportedReason"] and top["pricingSource"] == "reference":
                status = "shadowed"
                overridden_by = top_ref
                override_reason = "reference_overrides_unsupported_catalog"
            elif (
                entry["priority"] is not None
                and top["priority"] is not None
                and entry["priority"] < top["priority"]
            ):
                status = "shadowed"
                overridden_by = top_ref
                override_reason = "higher_priority_tier"
            else:
                status = "past"
                overridden_by = top_ref
                override_reason = "newer_effective_from"
        elif winner_entry is not None:
            if is_catalog and entry["unsupportedReason"] and winner_entry["pricingSource"] == "reference":
                status = "shadowed"
                overridden_by = winner_ref
                override_reason = "reference_overrides_unsupported_catalog"
            elif (
                entry["priority"] is not None
                and winner_entry["priority"] is not None
                and entry["priority"] < winner_entry["priority"]
            ):
                status = "shadowed"
                overridden_by = winner_ref
                override_reason = "higher_priority_tier"
            else:
                status = "past"
                overridden_by = winner_ref
                override_reason = "newer_effective_from"
        else:
            status = "shadowed"

        versions.append(
            {
                **entry,
                "status": status,
                "isSelected": is_selected,
                "isCompeting": is_competing,
                "overriddenBy": overridden_by,
                "overrideReason": override_reason,
                "_sort_eff": eff_dt,
            }
        )

    versions.sort(
        key=lambda row: (
            -(row["priority"] if row["priority"] is not None else -1),
            row["_sort_eff"] is None,
            -(row["_sort_eff"].timestamp() if row["_sort_eff"] is not None else 0.0),
            row["createdAt"] is None,
            row["id"],
        )
    )
    for row in versions:
        del row["_sort_eff"]
    return versions


def _interval_key(resolution: Mapping[str, Any]) -> tuple[Any, ...]:
    matched_id = resolution["matchedRule"]["id"] if resolution["matchedRule"] else None
    competing_ids = tuple(rule["id"] for rule in resolution["competingRules"])
    return (resolution["status"], resolution["reason"], matched_id, competing_ids)


def _transition_reason(previous: Mapping[str, Any], current: Mapping[str, Any]) -> str:
    if current["status"] == "ambiguous" or current["competingRules"]:
        return "ambiguous_tie"
    if current["status"] == "subscription":
        if (
            previous["status"] == "subscription"
            and previous["matchedRule"] is not None
            and current["matchedRule"] is not None
        ):
            return "newer_effective_from"
        return "subscription_marker_active"
    if current["explanationCode"] == "reference_overrides_unsupported_catalog":
        return "reference_overrides_unsupported_catalog"
    if previous["status"] == "unknown" and previous["reason"] == "price_not_effective":
        return current["explanationCode"]
    prev_rule = previous["matchedRule"] or (
        previous["competingRules"][0] if previous["competingRules"] else None
    )
    curr_rule = current["matchedRule"]
    if prev_rule is not None and curr_rule is not None:
        prev_prio = prev_rule["priority"]
        curr_prio = curr_rule["priority"]
        if prev_prio is not None and curr_prio is not None:
            if curr_prio > prev_prio:
                return "higher_priority_tier"
            if curr_prio == prev_prio:
                return "newer_effective_from"
    return current["explanationCode"]


def _build_intervals(
    *,
    at_dt: datetime,
    norm_provider: str | None,
    norm_model: str | None,
    prices: Any,
    markers: list[Mapping[str, Any]],
    paygo_prices: Any,
    billing_mode: str | None,
    response_model: str | None,
    entries_by_obj: Mapping[int, dict[str, Any]],
    candidates: list[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    if billing_mode == "pay_as_you_go":
        timed_pool = [item for item in candidates if item.get("pricingSource") != "subscription"]
    elif billing_mode == "subscription":
        timed_pool = list(markers)
    else:
        timed_pool = list(candidates)

    breakpoints = sorted(
        {
            eff_dt
            for item in timed_pool
            if not _current_catalog(item) and (eff_dt := _price_time(item.get("effectiveFrom"))) is not None
        }
    )

    raw_segments: list[tuple[datetime | None, datetime | None, dict[str, Any]]] = []
    if not breakpoints:
        res = _resolve_at(
            at_dt,
            norm_provider=norm_provider,
            norm_model=norm_model,
            prices=prices,
            markers=markers,
            paygo_prices=paygo_prices,
            billing_mode=billing_mode,
            response_model=response_model,
            entries_by_obj=entries_by_obj,
            include_list_price_equivalent=False,
        )
        raw_segments.append((None, None, res))
    else:
        first_probe = (
            breakpoints[0] - timedelta(microseconds=1)
            if breakpoints[0] > _MIN_UTC
            else breakpoints[0]
        )
        bounds: list[tuple[datetime | None, datetime | None, datetime]] = [
            (None, breakpoints[0], first_probe)
        ]
        for index, start_dt in enumerate(breakpoints):
            end_dt = breakpoints[index + 1] if index + 1 < len(breakpoints) else None
            bounds.append((start_dt, end_dt, start_dt))
        for start_dt, end_dt, probe_dt in bounds:
            res = _resolve_at(
                probe_dt,
                norm_provider=norm_provider,
                norm_model=norm_model,
                prices=prices,
                markers=markers,
                paygo_prices=paygo_prices,
                billing_mode=billing_mode,
                response_model=response_model,
                entries_by_obj=entries_by_obj,
                include_list_price_equivalent=False,
            )
            if raw_segments and _interval_key(raw_segments[-1][2]) == _interval_key(res):
                prev_start, _, prev_res = raw_segments[-1]
                raw_segments[-1] = (prev_start, end_dt, prev_res)
            else:
                raw_segments.append((start_dt, end_dt, res))

    intervals: list[dict[str, Any]] = []
    for index, (start_dt, end_dt, res) in enumerate(raw_segments):
        contains = (start_dt is None or start_dt <= at_dt) and (end_dt is None or at_dt < end_dt)
        transition = None if index == 0 else _transition_reason(raw_segments[index - 1][2], res)
        intervals.append(
            {
                "start": _iso_utc(start_dt),
                "end": _iso_utc(end_dt),
                "containsSelectedAt": contains,
                "status": res["status"],
                "reason": res["reason"],
                "explanationCode": res["explanationCode"],
                "transitionReason": transition,
                "pricingSource": res["pricingSource"],
                "valuationBasis": res["valuationBasis"],
                "effectiveFrom": res["effectiveFrom"],
                "version": res["version"],
                "uuid": res["uuid"],
                "currency": res["currency"],
                "unitTokens": res["unitTokens"],
                "rates": res["rates"],
                "tariff": res["tariff"],
                "catalogProvider": res["catalogProvider"],
                "catalogModel": res["catalogModel"],
                "catalogSnapshot": res["catalogSnapshot"],
                "matchedRule": res["matchedRule"],
                "competingRules": res["competingRules"],
            }
        )
    return intervals


def explain_model_price(
    *,
    provider: str,
    model: str,
    prices: Any,
    at: datetime,
    requested_at: str | None = None,
    billing_mode: str | None = None,
    response_model: str | None = None,
    space_rule_meta: Mapping[str, datetime | None] | None = None,
) -> dict[str, Any]:
    """Explain effective rule selection, saved versions, and timeline intervals."""
    at_dt = at.astimezone(UTC)
    norm_provider = pricing_identity(provider)
    norm_model = pricing_identity(model)
    valid_prices = _prices_valid(prices)

    lookup = (norm_provider, norm_model) if norm_provider and norm_model else (provider, model)
    candidates = _lookup_candidates(*lookup, prices) if all(isinstance(part, str) for part in lookup) else []
    markers = [item for item in candidates if item.get("pricingSource") == "subscription"]
    paygo_prices = (
        [item for item in candidates if item.get("pricingSource") != "subscription"]
        if valid_prices
        else prices
    )

    used_ids: set[str] = set()
    entries_by_obj: dict[int, dict[str, Any]] = {}
    for idx, item in enumerate(candidates):
        entries_by_obj[id(item)] = _build_rule_entry(
            item, idx=idx, used_ids=used_ids, space_rule_meta=space_rule_meta
        )

    resolution = _resolve_at(
        at_dt,
        norm_provider=norm_provider,
        norm_model=norm_model,
        prices=prices,
        markers=markers,
        paygo_prices=paygo_prices,
        billing_mode=billing_mode,
        response_model=response_model,
        entries_by_obj=entries_by_obj,
        include_list_price_equivalent=True,
    )

    saved_versions = _classify_saved_versions(
        candidates,
        entries_by_obj,
        at_dt=at_dt,
        billing_mode=billing_mode,
        resolution=resolution,
    )
    resolution["why"]["shadowedCount"] = sum(
        1 for item in saved_versions if item["status"] == "shadowed"
    )

    intervals = _build_intervals(
        at_dt=at_dt,
        norm_provider=norm_provider,
        norm_model=norm_model,
        prices=prices,
        markers=markers,
        paygo_prices=paygo_prices,
        billing_mode=billing_mode,
        response_model=response_model,
        entries_by_obj=entries_by_obj,
        candidates=candidates,
    )

    has_invalid = (not valid_prices) or any(item["invalid"] for item in saved_versions)

    return {
        "provider": norm_provider,
        "model": norm_model,
        "requestedProvider": provider,
        "requestedModel": model,
        "requestedResponseModel": response_model,
        "at": _iso_utc(at_dt),
        "requestedAt": requested_at,
        "billingMode": billing_mode,
        "valuationContext": "current_configuration",
        "hasInvalidPriceConfiguration": has_invalid,
        "resolution": resolution,
        "savedVersions": saved_versions,
        "intervals": intervals,
    }
