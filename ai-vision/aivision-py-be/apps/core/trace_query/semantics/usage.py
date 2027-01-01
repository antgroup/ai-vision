"""Shared usage contract: inclusive input/output, reported totals, decimal cost.

Attributes are never mutated. Langfuse's named ``input`` bucket excludes its
cache buckets; OpenAI prompt_tokens and OTel input_tokens include them. Flat
Langfuse buckets are mutually exclusive, whereas nested provider reasoning
details are already included in their output/completion token count. Unknown remains
None. Prices are explicit configuration, not guesses based on model names.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

from apps.core.services.tariffs import TariffError, calculate_tariff, parse_metered_usage, reported_cost
from apps.core.services.tariffs import decimal as decimal_amount
from apps.core.services.official_model_pricing import OfficialModelPriceIndex, PUBLISHER_PRICE_SOURCES

FIELDS = ("input", "output", "total", "cacheReadInput", "cacheWriteInput", "reasoning")
BILLING_OBJECTS = ("aivision.billing.cost", "aivision.billing.usage", "aivision.billing.dimensions")
STANDARD = {
    "input": ("gen_ai.usage.input_tokens",),
    "output": ("gen_ai.usage.output_tokens",),
    "total": ("gen_ai.usage.total_tokens",),
    "cacheReadInput": (
        "gen_ai.usage.cache_read.input_tokens",
        "gen_ai.usage.input_cached_tokens",
        "gen_ai.usage.cache_read_input_tokens",
        "gen_ai.usage.details.cache_read_input_tokens",
    ),
    "cacheWriteInput": (
        "gen_ai.usage.cache_creation.input_tokens",
        "gen_ai.usage.cache_write.input_tokens",
        "gen_ai.usage.cache_creation_input_tokens",
        "gen_ai.usage.cache_write_input_tokens",
        "gen_ai.usage.details.cache_creation_input_tokens",
    ),
    "reasoning": (
        "gen_ai.usage.reasoning_tokens",
        "gen_ai.usage.reasoning.output_tokens",
        "gen_ai.usage.reasoning_output_tokens",
        "gen_ai.usage.output_reasoning_tokens",
    ),
}
ALIASES = {
    "input": ("input", "prompt_tokens", "input_tokens"),
    "output": ("output", "completion_tokens", "output_tokens"),
    "total": ("total", "total_tokens"),
    "cacheReadInput": (
        "input_cache_read",
        "cache_read_input_tokens",
        "cached_tokens",
        "input_cached_tokens",
    ),
    "cacheWriteInput": (
        "input_cache_creation",
        "cache_creation_input_tokens",
        "cache_write_input_tokens",
    ),
    "reasoning": ("output_reasoning", "reasoning_tokens", "output_reasoning_tokens"),
}
OPENINFERENCE = {
    "input": "llm.token_count.prompt",
    "output": "llm.token_count.completion",
    "total": "llm.token_count.total",
    "cacheReadInput": "llm.token_count.prompt_details.cache_read",
    "cacheWriteInput": "llm.token_count.prompt_details.cache_write",
    "reasoning": "llm.token_count.completion_details.reasoning",
}
_COST_SUB_BUCKETS = {"input": ("cacheReadInput", "cacheWriteInput"), "output": ("reasoning",)}
_SDK_COST_ALIASES = {
    "input": ("input", "input_cost"),
    "output": ("output", "output_cost"),
    "total": ("total", "total_cost"),
    **{key: (*ALIASES[key], key) for key in ("cacheReadInput", "cacheWriteInput", "reasoning")},
}


class _FrozenPrice(dict):
    """Keep the indexed snapshot JSON-compatible without exposing mutable rates."""
    def _immutable(self, *args, **kwargs):
        raise TypeError("Indexed model prices are immutable")

    __setitem__ = __delitem__ = clear = pop = popitem = setdefault = update = __ior__ = _immutable


def _freeze_price(value):
    if isinstance(value, dict):
        return _FrozenPrice({key: _freeze_price(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_price(item) for item in value)
    return value


def _thaw_price(value):
    if isinstance(value, dict):
        return {key: _thaw_price(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_thaw_price(item) for item in value]
    return value


def _price_fingerprint(prices):
    return hashlib.sha256(json.dumps(prices, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def _metered_price(item):
    return isinstance(item, dict) and item.get("pricingSource") not in PUBLISHER_PRICE_SOURCES


class IndexedModelPrices(tuple):
    """Request-local JSON-compatible rate snapshot indexed by exact identity.

    Build once at a window or resolver boundary. The frozen rates and cached
    fingerprint are safe to share across detail workers for that projection.
    """
    def __new__(cls, prices):
        return super().__new__(cls, (_freeze_price(item) for item in prices))

    def __init__(self, prices):
        self.fingerprint = _price_fingerprint(self)
        self.valid = all(isinstance(item, dict) for item in self)
        self._candidates = {}
        for item in self:
            if not _metered_price(item):
                continue
            provider, model = item.get("provider"), item.get("model")
            if isinstance(provider, str) and isinstance(model, str):
                self._candidates.setdefault((provider, model), []).append(item)
        self.official_models = OfficialModelPriceIndex(self)

    def candidates(self, provider, model):
        if not isinstance(provider, str) or not isinstance(model, str):
            return ()
        return tuple(self._candidates.get((provider, model), ()))


def model_prices_fingerprint(prices):
    # Plain configuration lists remain mutable: fingerprint them on every use
    # so changing a rate cannot accidentally reuse an older canonical result.
    return prices.fingerprint if isinstance(prices, IndexedModelPrices) else _price_fingerprint(prices)


def indexed_model_prices(prices):
    if isinstance(prices, (list, tuple)) and not isinstance(prices, IndexedModelPrices):
        return IndexedModelPrices(prices)
    return prices


def attribute_values(attributes: Mapping[str, Any]) -> dict[str, Any]:
    """Accept raw attributes or a flat query row with attributes.* columns."""
    nested = attributes.get("attributes")
    result = dict(nested) if isinstance(nested, Mapping) else {}
    result.update(
        {
            key.removeprefix("attributes."): value
            for key, value in attributes.items()
            if key != "attributes"
        }
    )
    return result


def _object(value: Any, *, parse_float=None) -> dict[str, Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value, parse_float=parse_float)
        except (ValueError, TypeError, RecursionError, InvalidOperation):
            return {}
    return dict(value) if isinstance(value, Mapping) else {}


def _decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return number if number.is_finite() and number >= 0 else None


def _count(value: Any) -> int | None:
    number = _decimal(value)
    return (
        int(number)
        if number is not None and number == number.to_integral_value()
        else None
    )


def _complete_flat_exclusive_usage(raw: Mapping[str, Any]) -> bool:
    """Prove absent buckets are zero using only one valid raw breakdown."""
    optional = ("cacheReadInput", "cacheWriteInput", "reasoning")
    allowed = {"input", "output", "total"} | {
        alias for field in optional for alias in ALIASES[field]
    }
    if (
        not {"input", "output", "total"}.issubset(raw)
        or not set(raw).issubset(allowed)
        or any(_count(value) is None for value in raw.values())
    ):
        return False
    counts = {field: _count(raw[field]) for field in ("input", "output", "total")}
    for field in optional:
        names = [name for name in ALIASES[field] if name in raw]
        # Multiple aliases cannot prove a mutually exclusive breakdown, even
        # when choosing one of them would make the reported total balance.
        if len(names) > 1:
            return False
        counts[field] = _count(raw[names[0]]) if names else 0
    return counts["total"] == sum(
        counts[field] for field in ("input", "output", *optional)
    )


def _text(value: Decimal | None) -> str | None:
    return format(value.normalize(), "f") if value is not None else None


def _price_time(value):
    try:
        # Price effective dates are ISO timestamps; UTC is required if an
        # observation time is supplied so historical recomputation is stable.
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return result.astimezone(timezone.utc) if result.tzinfo else None
    except (ValueError, TypeError, OverflowError):
        return None


def pricing_identity(value: Any) -> str | None:
    value = value.strip() if isinstance(value, str) else ""
    return value if value and value.casefold() != "unknown" else None


def _reported_evidence(cost):
    fields = ("input", "output", "total", "currency", "source", "details", "nativeCurrency", "nativeTotal")
    return {key: cost[key] for key in fields if key in cost}


def _unattributed_cost(attrs, usage, *, model, provider, observed_at):
    result = _pay_as_you_go_cost({}, usage, model=model, provider=provider, prices=[], observed_at=observed_at)
    reported = _pay_as_you_go_cost(attrs, usage, model=model, provider=provider, prices=[], observed_at=observed_at)
    result["reason"] = "invalid_reported_cost" if reported["reason"] == "invalid_reported_cost" else "cost_missing"
    if "reportedCost" in reported:
        result["reportedCost"] = reported["reportedCost"]
    elif any(reported.get(key) is not None for key in ("input", "output", "total")):
        result["reportedCost"] = _reported_evidence(reported)
    return result


def _prices_valid(prices):
    return isinstance(prices, (list, tuple)) and (
        prices.valid if isinstance(prices, IndexedModelPrices)
        else all(isinstance(item, dict) for item in prices)
    )


def _lookup_candidates(provider, model, prices):
    if isinstance(prices, IndexedModelPrices):
        return list(prices.candidates(provider, model))
    if isinstance(prices, (list, tuple)) and isinstance(provider, str) and isinstance(model, str):
        return [
            item for item in prices
            if _metered_price(item) and item.get("provider") == provider and item.get("model") == model
        ]
    return []


def _price_rank(item):
    return (
        item.get("pricingPriority", 350),
        _price_time(item.get("effectiveFrom")) or datetime.min.replace(tzinfo=timezone.utc),
    )


def _select_subscription_marker(markers, observed_at):
    if any(_price_time(item.get("effectiveFrom")) is None for item in markers):
        return None, (), "invalid_price_configuration"
    when = _price_time(observed_at)
    if markers and when is None:
        return None, (), "pricing_time_missing"
    effective = [item for item in markers if _price_time(item["effectiveFrom"]) <= when]
    if not effective:
        return None, (), None
    effective.sort(key=lambda item: _price_time(item["effectiveFrom"]), reverse=True)
    top_time = _price_time(effective[0]["effectiveFrom"])
    competing = tuple(item for item in effective if _price_time(item["effectiveFrom"]) == top_time)
    if len(competing) > 1:
        return None, competing, "ambiguous_price_configuration"
    return effective[0], competing, None


def _cost(attrs, usage, *, model, provider, prices, observed_at, require_billing_mode=False):
    """Resolve billing basis before interpreting SDK money as a call charge.

    Subscription SDKs can report a public token-price equivalent, including
    zero, rather than an attributable invoice charge. Preserve that evidence
    separately; never add it to known monetary subtotals. An explicit per-call
    mode permits a Space/model default to coexist with pay-as-you-go accounts.
    """
    reported_identity = (provider, model)
    provider, model = pricing_identity(provider), pricing_identity(model)
    mode = attrs.get("aivision.billing.mode")
    valid_prices = _prices_valid(prices)
    # Existing subscription rules can classify legacy placeholder identities.
    # Use their exact reported identity for billing mode, with normalized
    # provider and model still required to apply a call tariff.
    lookup = (provider, model) if provider and model else reported_identity
    candidates = _lookup_candidates(*lookup, prices) if all(isinstance(part, str) for part in lookup) else []
    markers = [item for item in candidates if item.get("pricingSource") == "subscription"]
    if mode is None and not markers and not require_billing_mode:
        return _pay_as_you_go_cost(attrs, usage, model=model, provider=provider, prices=prices, observed_at=observed_at)
    paygo_prices = [item for item in candidates if item.get("pricingSource") != "subscription"] if valid_prices else prices
    if mode == "pay_as_you_go":
        result = _pay_as_you_go_cost(attrs, usage, model=model, provider=provider, prices=paygo_prices, observed_at=observed_at)
        result["billingMode"] = mode
        return result
    error = None
    marker = None
    if mode is not None and mode != "subscription":
        error = "invalid_billing_mode"
    else:
        marker, _, error = _select_subscription_marker(markers, observed_at)
        if not marker and not error and mode is None and not require_billing_mode:
            return _pay_as_you_go_cost(attrs, usage, model=model, provider=provider, prices=paygo_prices, observed_at=observed_at)
        if mode == "subscription":
            # Explicit call billing evidence is sufficient for the safe
            # subscription result even when a broad marker cannot be timed.
            error = None
    result = _unattributed_cost(attrs, usage, model=model, provider=provider, observed_at=observed_at)
    if mode is None and marker is None and not error:
        return result
    result.update(reason=error or "subscription_billing", billingMode=None if error else "subscription",
                  pricingSource="subscription" if not error else None,
                  valuationBasis="subscription" if not error else None,
                  estimateListPrice=not error,
                  listPriceEquivalent=None,
                  pricingVersion=marker.get("version") if marker else None,
                  pricingEffectiveFrom=marker.get("effectiveFrom") if marker else None)
    if not error:
        resolved_model = pricing_identity(attrs.get("gen_ai.response.model")) or model
        result["listPriceEquivalent"] = _official_base_estimate(
            usage, model=resolved_model, provider=provider, prices=prices, observed_at=observed_at
        )
    return result


def _can_use_base_tariff(reason):
    """Allow independently priced adjustments to be omitted in a base estimate."""
    base_adjustments = {"context_over_200k", "tiers", "multipliers", "web_search"}
    for part in reason.split("; "):
        if part in {"unsupported_input_conditions: overrides", "unsupported_output_conditions: overrides",
                    "unsupported_mode_pricing"}:
            continue
        prefix, _, fields = part.partition(": ")
        if prefix != "unsupported_cost_fields" or not set(fields.split(", ")) <= base_adjustments:
            return False
    return True


def _resolve_official_base_price(provider, model, prices):
    if isinstance(prices, IndexedModelPrices):
        index = prices.official_models
    else:
        index = OfficialModelPriceIndex(prices if isinstance(prices, (list, tuple)) else ())
    selected = index.resolve(provider, model)
    supplement = index.supplement(provider, model, selected=selected)
    if supplement is not None:
        return supplement, True
    return selected, False


def _official_base_estimate(usage, *, model, provider, prices, observed_at):
    selected, is_supplement = _resolve_official_base_price(provider, model, prices)
    if selected is None:
        estimate = _pay_as_you_go_cost({}, usage, model=model, provider=provider, prices=[], observed_at=observed_at)
        estimate["reason"] = "official_model_price_unavailable"
        return estimate

    price = dict(selected)
    if is_supplement:
        # Reuse the scalar calculator without registering this row as metered
        # pricing or representing a historical tariff as effective today.
        price.update(pricingSource="catalog", valuationBasis="current_catalog")
    reason = price.get("unsupportedReason")
    if isinstance(reason, str) and reason and _can_use_base_tariff(reason):
        del price["unsupportedReason"]
    estimate = _pay_as_you_go_cost({}, usage, model=price["model"], provider=price["provider"],
                                  prices=[price], observed_at=observed_at)
    if is_supplement:
        estimate.update(pricingSource=selected["pricingSource"], valuationBasis="publisher_base_rate",
                        publisherTariff=_thaw_price(selected["publisherTariff"]))
    else:
        estimate.update(pricingSource="official_catalog", valuationBasis="official_base_catalog")
    return estimate


def _sdk_cost_parts(raw):
    """Keep SDK evidence intact while counting each logical charge once."""
    if not raw:
        return {}, {}, set()
    parts = {}
    for key, value in raw.items():
        try:
            parts[key] = decimal_amount(value)
        except TariffError:
            parts[key] = None
    details = {key: _text(value) for key, value in parts.items() if value is not None}
    conflicts = set()
    for field, names in _SDK_COST_ALIASES.items():
        values = [parts.pop(name) for name in names if name in parts]
        if not values:
            continue
        if len(set(values)) > 1:
            conflicts.add(field)
        # Preserve first-valid precedence for legacy cache and reasoning aliases.
        parts[field] = next((value for value in values if value is not None), None)
    return details, parts, conflicts


def _record_estimate(result, amounts, *, reason, sdk_costs, conflicts, otel_costs):
    """Only complete, reconciled estimates populate the call's cost fields."""
    directions = {}
    # Only OTel reports inclusive directions. A Langfuse breakdown can
    # contain just the ordinary tokens or any subset of the sub-buckets.
    for direction, buckets in _COST_SUB_BUCKETS.items():
        values = [amounts[key] for key in (direction, *buckets) if key in amounts]
        inclusive = sum(values, Decimal(0)) if values else None
        if inclusive is not None:
            directions[direction] = _text(inclusive)
        if direction in otel_costs and otel_costs[direction] != inclusive:
            reason = reason or "price_bucket_missing"
    # A matching inclusive sum can hide offsetting errors in its components.
    if "reportedCost" in result and (conflicts or any(
        value is None or value != amounts.get(key) for key, value in sdk_costs.items()
    )):
        reason = reason or "price_bucket_missing"
    result["reason"] = reason
    if amounts:
        result.update(source="estimated", details={key: _text(value) for key, value in amounts.items()})
        subtotal = _text(sum(amounts.values(), Decimal(0)))
        if reason:
            result["knownSubtotal"] = subtotal
        else:
            result.update(total=subtotal, **directions)


# Only an explicitly marked live catalog valuation can price an older
# observation without asserting an historical effective date. Frozen rules
# (including alias/reference selections) always obey their explicit date.
def _current_catalog(item):
    return item.get("pricingSource") == "catalog" and item.get("valuationBasis") == "current_catalog"


def _select_price_decision(provider, model, prices, observed_at):
    if not provider:
        return None, None, "provider_unknown", (), (), ()
    if not model:
        return None, None, "model_unknown", (), (), ()
    if prices is not None and not _prices_valid(prices):
        return None, None, "invalid_price_configuration", (), (), ()
    candidates = _lookup_candidates(provider, model, prices)
    if not candidates:
        return None, None, "price_not_configured", (), (), ()
    if any(not _current_catalog(item) and _price_time(item.get("effectiveFrom")) is None
           or type(item.get("pricingPriority", 350)) is not int for item in candidates):
        return None, None, "invalid_price_configuration", (), (), ()
    when = _price_time(observed_at) if observed_at is not None else None
    if (observed_at is not None and when is None
            or observed_at is None and sum(not _current_catalog(item) for item in candidates) > 1):
        return None, None, "pricing_time_missing", (), (), ()
    effective = [item for item in candidates
                 if _current_catalog(item) or when is None or _price_time(item["effectiveFrom"]) <= when]
    if not effective:
        return None, None, "price_not_effective", (), (), ()
    # Only a confirmed, effective reference can replace an explicitly
    # unsupported automatic catalog tariff. Invalid explicit rules and missing
    # usage still follow the usual validation path and remain unknown.
    bypassed = []
    if any(item.get("pricingSource") == "reference" for item in effective):
        kept = []
        for item in effective:
            if _current_catalog(item) and item.get("unsupportedReason"):
                bypassed.append(item)
            else:
                kept.append(item)
        effective = kept
    effective.sort(key=_price_rank, reverse=True)
    price = effective[0]
    top_rank = _price_rank(price)
    competing = tuple(item for item in effective if _price_rank(item) == top_rank)
    if len(competing) > 1:
        return None, None, "ambiguous_price_configuration", tuple(effective), competing, tuple(bypassed)
    return price, when, None, tuple(effective), competing, tuple(bypassed)


def _select_price(provider, model, prices, observed_at):
    price, when, reason, _, _, _ = _select_price_decision(provider, model, prices, observed_at)
    return price, when, reason


def _pay_as_you_go_cost(attrs, usage, *, model, provider, prices, observed_at):
    result = {
        "total": None,
        "input": None,
        "output": None,
        "source": None,
        "currency": "USD",
        "reason": None,
        "pricingVersion": None,
        "pricingEffectiveFrom": None,
        "pricingSource": None,
        "valuationBasis": None,
        "catalogProvider": None,
        "catalogModel": None,
        "catalogSnapshot": None,
    }
    if "aivision.billing.cost" in attrs:
        try:
            amount, currency, native = reported_cost(_object(attrs["aivision.billing.cost"]))
        except TariffError:
            result["reason"] = "invalid_reported_cost"
            return result
        result.update(total=_text(amount), source="reported", pricingSource="reported",
                      nativeCurrency=currency, nativeTotal=_text(native))
        return result
    raw = _object(attrs.get("langfuse.observation.cost_details"), parse_float=Decimal)
    details, parts, conflicts = _sdk_cost_parts(raw)
    if raw:
        result["details"] = details
    if "total" in conflicts or ("total" in parts and parts["total"] is None):
        # Neither an estimate nor a fallback total can resolve an invalid settlement.
        result.update(reason="invalid_reported_cost", reportedCost=_reported_evidence(result))
        result.pop("details")
        return result

    standard_costs = {}
    for direction, buckets in _COST_SUB_BUCKETS.items():
        inclusive = _decimal(attrs.get(f"gen_ai.usage.{direction}_cost"))
        if inclusive is not None:
            standard_costs[direction] = inclusive
        value = parts.get(direction)
        if value is not None:
            # Both SDK spellings exclude the separately reported sub-buckets.
            value += sum((parts.get(key) or Decimal(0) for key in buckets), Decimal(0))
        result[direction] = _text(value if value is not None else inclusive)
    total = parts.pop("total") if "total" in parts else _decimal(attrs.get("gen_ai.usage.total_cost"))
    if total is not None:
        result.update(total=_text(total), source="reported", pricingSource="reported")
        return result
    # SDK token charges cannot settle a call with independent meters, even
    # when both directions are present. A selected tariff can require meters
    # that the caller did not report at all.
    price, when, unavailable = _select_price(provider, model, prices, observed_at)
    metered = "aivision.billing.usage" in attrs or (price is not None and "tariff" in price)
    if metered or conflicts.intersection({"input", "output"}):
        if result["input"] is not None or result["output"] is not None or parts:
            result.update(reportedCost=_reported_evidence(result), input=None, output=None)
            result.pop("details", None)
        if not metered:
            result["reason"] = "invalid_reported_cost"
            return result
    if not metered and parts and all(value is not None for value in parts.values()):
        # OTel directions already include their sub-buckets.
        for direction, cost in standard_costs.items():
            if direction in parts:
                continue
            parts = {key: value for key, value in parts.items()
                     if not key.startswith(f"{direction}_") and key not in _COST_SUB_BUCKETS[direction]}
            parts[direction] = cost
        result.update(total=_text(sum(parts.values(), Decimal(0))), source="reported", pricingSource="reported")
        return result
    if not metered and result["input"] is not None and result["output"] is not None:
        result["total"] = _text(Decimal(result["input"]) + Decimal(result["output"]))
        result["source"] = "reported"
        result["pricingSource"] = "reported"
        return result
    if unavailable:
        result["reason"] = unavailable
        return result
    result.update(
        currency=price.get("currency", "USD"),
        pricingVersion=price.get("version"),
        pricingEffectiveFrom=None if _current_catalog(price) else price.get("effectiveFrom"),
        pricingSource=price.get("pricingSource", "manual"),
        valuationBasis=price.get("valuationBasis", "effective_price"),
        **{key: price.get(key) for key in ("catalogProvider", "catalogModel", "catalogSnapshot")},
    )
    if price.get("unsupportedReason"):
        result["reason"] = str(price["unsupportedReason"])
        return result
    try:
        other = parse_metered_usage(attrs.get("aivision.billing.usage", {}))
    except TariffError:
        result["reason"] = "invalid_metered_usage"
        return result
    if "tariff" in price:
        try:
            amounts, currency, native, reason = calculate_tariff(
                price["tariff"], usage, other, _object(attrs.get("aivision.billing.dimensions")), when,
            )
        except (KeyError, TypeError, ValueError) as exc:
            result["reason"] = ("overlapping_usage_buckets" if str(exc) == "overlapping_usage_buckets"
                                else "invalid_price_configuration")
            return result
        _record_estimate(result, amounts, reason=reason, sdk_costs=parts, conflicts=conflicts,
                         otel_costs=standard_costs)
        if result["total"] is not None:
            result.update(nativeCurrency=currency, nativeTotal=_text(native))
        return result
    unit = _decimal(price.get("unitTokens"))
    if not unit or result["currency"] != "USD" or not price.get("version"):
        result["reason"] = "invalid_price_configuration"
        return result
    if usage["input"] is None or usage["output"] is None:
        result["reason"] = "usage_missing"
        return result
    # Remove measured optional buckets from inclusive totals even when unpriced.
    unpriced_usage = any(other.values())
    quantities = {"input": Decimal(usage["input"]), "output": Decimal(usage["output"])}
    for key, base in (("cacheReadInput", "input"), ("cacheWriteInput", "input"), ("reasoning", "output")):
        count = usage[key]
        # A measured zero can reconcile a matching SDK component. An absent
        # count cannot establish the same evidence.
        if count or (count == 0 and metered and key in parts and price.get(key) is not None):
            quantity = Decimal(count)
            quantities[base] -= quantity
            if price.get(key) is None:
                unpriced_usage = True
            else:
                quantities[key] = quantity
    if quantities["input"] < 0 or quantities["output"] < 0:
        result["reason"] = "overlapping_usage_buckets"
        return result
    amounts = {}
    for key, value in quantities.items():
        rate = _decimal(price.get(key))
        if rate is None:
            result["reason"] = "price_bucket_missing"
            return result
        amounts[key] = value * rate / unit
    if unpriced_usage and not any(quantities.values()):
        amounts = {}
    _record_estimate(result, amounts, reason="price_bucket_missing" if unpriced_usage else None,
                     sdk_costs=parts, conflicts=conflicts, otel_costs=standard_costs)
    return result


def normalize_usage(
    attributes: Mapping[str, Any],
    *,
    model=None,
    provider=None,
    prices=None,
    observed_at=None,
    require_billing_mode=False,
) -> dict[str, Any]:
    attrs = attribute_values(attributes)
    raw_usage = _object(attrs.get("langfuse.observation.usage_details"))
    provenance = _object(attrs.get("aivision.normalization.sources"))
    result = dict.fromkeys(FIELDS)
    sources = {}
    for field in FIELDS:
        # Recompute our older derived fields from their preserved raw source.
        # Explicit OTel fields remain authoritative, including an explicit zero.
        # Native agents must emit required numeric placeholders when their
        # source did not report usage. Those placeholders are not measurements;
        # independently preserved SDK usage can still supply the missing field.
        missing = attrs.get(f"agentic.usage.{field}_tokens.missing")
        unavailable = missing is True or missing == "true"
        candidates = [
            (name, attrs.get(name))
            for name in STANDARD[field]
            if name not in provenance and not unavailable
        ]
        candidates += [
            (f"langfuse.observation.usage_details.{name}", raw_usage.get(name))
            for name in ALIASES[field]
        ]
        candidates.append((OPENINFERENCE[field], attrs.get(OPENINFERENCE[field])))
        for name, raw in candidates:
            value = _count(raw)
            if value is not None:
                result[field], sources[field] = value, name
                break
    for field, parent, child in (
        ("cacheReadInput", "prompt_tokens_details", "cached_tokens"),
        ("cacheReadInput", "input_tokens_details", "cached_tokens"),
        ("reasoning", "completion_tokens_details", "reasoning_tokens"),
        ("reasoning", "output_tokens_details", "reasoning_tokens"),
    ):
        value = _count(_object(raw_usage.get(parent)).get(child))
        if result[field] is None and value is not None:
            result[field], sources[field] = (
                value,
                f"langfuse.observation.usage_details.{parent}.{child}",
            )
    # Prove completeness from raw SDK buckets independently of the selected
    # per-field OTel values. Overrides can neither invalidate a complete raw
    # breakdown nor repair an incomplete one into evidence for absent zeros.
    if _complete_flat_exclusive_usage(raw_usage):
        for field in ("cacheReadInput", "cacheWriteInput", "reasoning"):
            if result[field] is None and not any(
                key in raw_usage for key in ALIASES[field]
            ):
                result[field] = 0
                sources[field] = "langfuse.complete_usage_absent_bucket"
    incomplete_exclusive = False
    if sources.get("input") == "langfuse.observation.usage_details.input":
        if result["cacheReadInput"] is None or result["cacheWriteInput"] is None:
            result["input"] = None
            incomplete_exclusive = True
        else:
            result["input"] += result["cacheReadInput"] + result["cacheWriteInput"]
        # Preserve the exclusive source even when coverage is incomplete so
        # native v1 reads can round-trip the raw SDK buckets without inventing
        # inclusive measurements.
        sources["input"] = "langfuse.exclusive_input_plus_cache"
    if sources.get("output") == "langfuse.observation.usage_details.output":
        if result["reasoning"] is None:
            result["output"] = None
            incomplete_exclusive = True
        else:
            result["output"] += result["reasoning"]
        sources["output"] = "langfuse.exclusive_output_plus_reasoning"
    if (
        result["total"] is None
        and result["input"] is not None
        and result["output"] is not None
    ):
        result["total"] = result["input"] + result["output"]
        sources["total"] = "derived_input_plus_output"
    result["inputIncludesCache"] = True if result["input"] is not None else None
    result["unknownReason"] = (
        "exclusive_usage_incomplete"
        if incomplete_exclusive
        else "usage_missing" if result["total"] is None else None
    )
    result["source"] = {
        field: provenance.get(source, source) for field, source in sources.items()
    }
    result["raw"] = {
        key: value
        for key, value in attrs.items()
        if key.startswith(("gen_ai.usage.", "llm.token_count."))
        or key
        in {
            "langfuse.observation.usage_details", "langfuse.observation.cost_details",
            *BILLING_OBJECTS,
            "agentic.usage.input_tokens.missing", "agentic.usage.output_tokens.missing",
        }
    }
    result["cost"] = _cost(
        attrs,
        result,
        model=model
        or attrs.get("gen_ai.request.model")
        or attrs.get("langfuse.observation.model.name"),
        provider=provider or attrs.get("gen_ai.provider.name"),
        prices=prices,
        observed_at=observed_at,
        # A legacy outline can retain the SDK normalization receipt while
        # omitting the billing object itself. Neither implies a payment mode.
        require_billing_mode=require_billing_mode or any(
            key in attrs or key in provenance for key in BILLING_OBJECTS
        ),
    )
    return result


def usage_coverage(observations) -> dict[str, int]:
    """Reported measurements of unique calls, not proof of a complete total."""
    calls = {
        (item.get("traceId"), item.get("id")): item
        for item in observations
        if item.get("type") in {"GENERATION", "EMBEDDING"}
    }
    known = [item for item in calls.values() if item["usage"]["total"] is not None]
    return {
        "billableCalls": len(calls),
        "knownUsageCalls": len(known),
        "knownTokens": sum(item["usage"]["total"] for item in known),
        "knownCostCalls": sum(
            item["usage"]["cost"]["total"] is not None for item in calls.values()
        ),
    }


def reported_usage(observations) -> dict[str, dict[str, int | None]]:
    """Known per-field subtotals of normalized calls, not complete totals.

    Nested calls can report overlapping measurements. Their canonical usage
    retains the ambiguity guard independently of these reported subtotals.
    """
    calls = {
        (item.get("traceId"), item.get("id")): item
        for item in observations
        if item.get("type") in {"GENERATION", "EMBEDDING"}
    }
    result = {}
    for field in ("input", "output", "total"):
        values = [item["usage"][field] for item in calls.values() if item["usage"][field] is not None]
        result[field] = {"value": sum(values) if values else None, "reportedCalls": len(values)}
    return result


def _nested_billable_calls(observations, *, include_clipped=False):
    nodes = {(item.get("traceId"), item.get("id")): item for item in observations}
    candidates = {
        key for key, item in nodes.items()
        if item.get("type") in {"GENERATION", "EMBEDDING"} and not item.get("pricingEvidenceClipped")
    }
    if include_clipped:
        candidates.update(key for key, item in nodes.items() if item.get("pricingEvidenceClipped"))
    # Each candidate only needs its nearest candidate ancestor. More distant
    # ancestors are marked when the nearer candidate is visited in turn.
    nearest = {key: key for key in candidates}
    ambiguous = set()
    for child in candidates:
        parent = (child[0], nodes[child].get("parentObservationId"))
        path = []
        while parent in nodes and parent not in nearest:
            # A path that re-enters itself without reaching a candidate has
            # no owner. Seeding it here also bounds walks through cycles.
            nearest[parent] = None
            path.append(parent)
            parent = (parent[0], nodes[parent].get("parentObservationId"))
        ancestor = nearest.get(parent)
        if ancestor is not None:
            ambiguous.update((child, ancestor))
            for key in path:
                nearest[key] = ancestor
    return ambiguous


def ambiguous_call_ids(observations):
    """Share nested ownership semantics with the typed statistics projector."""
    return _nested_billable_calls(observations)


def cost_coverage(observations, *, context=None, _ambiguous_calls=None):
    """Cost evidence for unique calls; partial subtotals require disjoint ownership."""
    observations = list(observations)
    calls = {(item.get("traceId"), item.get("id")): item for item in observations
             if item.get("type") in {"GENERATION", "EMBEDDING"}}
    result = {key: 0 for key in ("billableCalls", "knownCostCalls", "reportedCalls", "manualCalls",
                                "aliasCalls", "catalogCalls", "referenceCalls", "subscriptionCalls", "listPriceEquivalentCalls", "unknownCalls")}
    ambiguous = (
        _nested_billable_calls(context if context is not None else observations)
        if _ambiguous_calls is None and calls
        else (_ambiguous_calls or frozenset())
    )
    result.update(billableCalls=len(calls), knownSubtotal=None, referenceSubtotal=None,
                  listPriceEquivalentSubtotal=None, currency="USD", unknownReasons={},
                  additive=not bool(ambiguous.intersection(calls)))
    known, reference, equivalents = [], [], []
    for item in calls.values():
        cost = item.get("usage", {}).get("cost", {})
        if cost.get("billingMode") == "subscription":
            result["subscriptionCalls"] += 1
            equivalent = cost.get("listPriceEquivalent") or {}
            amount = _decimal(equivalent.get("total"))
            if equivalent.get("currency", "USD") == "USD":
                subtotal = amount if amount is not None else _decimal(equivalent.get("knownSubtotal"))
                if subtotal is not None:
                    equivalents.append(subtotal)
                    source = equivalent.get("pricingSource")
                    if source in ("manual", "alias", "catalog", "reference", "official_catalog", *PUBLISHER_PRICE_SOURCES):
                        sources = result.setdefault("listPriceEquivalentSources", {})
                        sources[source] = sources.get(source, 0) + 1
                if amount is not None:
                    result["listPriceEquivalentCalls"] += 1
            if amount is None and cost.get("estimateListPrice") is True:
                reason = equivalent.get("reason") or "cost_missing"
                reasons = result.setdefault("listPriceEquivalentUnknownReasons", {})
                reasons[reason] = reasons.get(reason, 0) + 1

        is_usd = cost.get("currency", "USD") == "USD"
        amount = _decimal(cost.get("total")) if is_usd else None
        source = "reported" if cost.get("source") == "reported" else cost.get("pricingSource", "manual")
        subtotal = amount
        if is_usd and amount is None:
            subtotal = _decimal(cost.get("knownSubtotal"))
        if subtotal is not None:
            known.append(subtotal)
            if source == "reference":
                reference.append(subtotal)
            if amount is None and source in {"manual", "alias", "catalog", "reference"}:
                sources = result.setdefault("partialCostSources", {})
                sources[source] = sources.get(source, 0) + 1
        if amount is None:
            reason = (cost.get("reason") or "cost_missing") if is_usd else "unsupported_currency"
            result["unknownCalls"] += 1
            result["unknownReasons"][reason] = result["unknownReasons"].get(reason, 0) + 1
            continue
        result["knownCostCalls"] += 1
        if source in {"reported", "manual", "alias", "catalog", "reference"}:
            result[source + "Calls"] += 1
    if result["additive"]:
        result["knownSubtotal"] = _text(sum(known, Decimal(0))) if known else None
        result["referenceSubtotal"] = _text(sum(reference, Decimal(0))) if reference else None
        result["listPriceEquivalentSubtotal"] = _text(sum(equivalents, Decimal(0))) if equivalents else None
    return result


UNVERIFIED_BOUNDARY_OWNERSHIP_REASON = "window_boundary_ownership_unverified"


def _unverified_outline_coverage(coverage):
    return {**coverage, "additive": False, "ownershipReason": "outline_pricing_evidence_clipped",
            "knownSubtotal": None, "referenceSubtotal": None, "listPriceEquivalentSubtotal": None}


def unverified_boundary_coverage(coverage):
    return {**coverage, "additive": False, "ownershipReason": UNVERIFIED_BOUNDARY_OWNERSHIP_REASON,
            "knownSubtotal": None, "referenceSubtotal": None, "listPriceEquivalentSubtotal": None}


def observation_cost_coverages(observations):
    """Per-call evidence from the confirmed and possible owners in a trace."""
    observations = list(observations)
    calls = [item for item in observations if item.get("type") in {"GENERATION", "EMBEDDING"}]
    if not calls:
        return {}
    ambiguous = _nested_billable_calls(observations)
    coverages = {
        item["id"]: cost_coverage([item], _ambiguous_calls=ambiguous)
        for item in calls
    }
    clipped = {(item["traceId"], item["id"]) for item in observations if item.get("pricingEvidenceClipped")}
    if clipped:
        # A clipped row might be a model-backed decision. Only its ancestors
        # and descendants can overlap with it. Sibling calls remain disjoint.
        unverified = clipped | (_nested_billable_calls(observations, include_clipped=True) - ambiguous)
        for _, identifier in unverified:
            if identifier in coverages:
                coverages[identifier] = _unverified_outline_coverage(coverages[identifier])
    return coverages


def combine_cost_coverage(coverages):
    """Combine already deduplicated, disjoint Trace coverage in a Session."""
    coverages = list(coverages)
    result = cost_coverage([])
    ownership_reasons = set()
    for item in coverages:
        for key in ("billableCalls", "knownCostCalls", "reportedCalls", "manualCalls", "aliasCalls",
                    "catalogCalls", "referenceCalls", "subscriptionCalls", "listPriceEquivalentCalls", "unknownCalls"):
            result[key] += item.get(key, 0)
        for reason, count in item.get("unknownReasons", {}).items():
            result["unknownReasons"][reason] = result["unknownReasons"].get(reason, 0) + count
        for reason, count in item.get("listPriceEquivalentUnknownReasons", {}).items():
            reasons = result.setdefault("listPriceEquivalentUnknownReasons", {})
            reasons[reason] = reasons.get(reason, 0) + count
        for field in ("listPriceEquivalentSources", "partialCostSources"):
            for source, count in item.get(field, {}).items():
                sources = result.setdefault(field, {})
                sources[source] = sources.get(source, 0) + count
        if item.get("ownershipReason"):
            ownership_reasons.add(item["ownershipReason"])
    result["additive"] = all(item.get("additive") is True for item in coverages)
    confirmed_overlap = any(
        item.get("additive") is False and not item.get("ownershipReason")
        for item in coverages
    )
    if result["additive"]:
        for field in ("knownSubtotal", "referenceSubtotal", "listPriceEquivalentSubtotal"):
            values = [_decimal(item.get(field)) for item in coverages if item.get(field) is not None]
            result[field] = _text(sum(values, Decimal(0))) if values else None
    elif ownership_reasons and not confirmed_overlap:
        if UNVERIFIED_BOUNDARY_OWNERSHIP_REASON in ownership_reasons:
            result["ownershipReason"] = UNVERIFIED_BOUNDARY_OWNERSHIP_REASON
        elif "outline_pricing_evidence_clipped" in ownership_reasons:
            result["ownershipReason"] = "outline_pricing_evidence_clipped"
        else:
            result["ownershipReason"] = sorted(ownership_reasons)[0]
    return result


def aggregate_usage(observations, *, prices=None, context=None, _ambiguous_calls=None) -> dict[str, Any]:
    """Aggregate unique billable calls; never count agent/chain rollups again."""
    observations = list(observations)
    unique = {}
    for observation in observations:
        kind = str(observation.get("type", "")).upper()
        if kind not in {"GENERATION", "EMBEDDING"}:
            continue
        key = (observation.get("traceId"), observation.get("id"))
        unique[key] = observation
    usages = [
        item.get("usage")
        or normalize_usage(
            item.get("attributes") or item,
            model=item.get("model"),
            provider=item.get("provider"),
            prices=prices,
            observed_at=item.get("startTime"),
        )
        for item in unique.values()
    ]
    result = {}
    sources = {}
    for field in FIELDS:
        reported = [usage[field] for usage in usages if usage[field] is not None]
        if not reported:
            result[field] = None
            continue
        if len(reported) != len(usages):
            result[field] = None
            continue
        result[field] = sum(reported)
        sources[field] = "aggregate_unique_calls"
    result.update(
        inputIncludesCache=True if result["input"] is not None else None,
        source=sources,
        raw={},
        observationCount=len(usages),
        unknownReason=None,
    )

    ambiguous = (
        _nested_billable_calls(context if context is not None else observations)
        if _ambiguous_calls is None and unique
        else (_ambiguous_calls or frozenset())
    )

    clipped = any(item.get("pricingEvidenceClipped") for item in observations)
    if ambiguous.intersection(unique) or clipped:
        result.update(dict.fromkeys(FIELDS))
        result["unknownReason"] = "outline_pricing_evidence_clipped" if clipped else "ambiguous_nested_generations"
        result["inputIncludesCache"] = None
        result["source"] = {}
    elif result["total"] is None:
        result["unknownReason"] = "usage_missing"
    evidence_calls = [{**item, "usage": usage} for item, usage in zip(unique.values(), usages)]
    result["costCoverage"] = cost_coverage(evidence_calls, _ambiguous_calls=ambiguous)
    if clipped:
        result["costCoverage"] = _unverified_outline_coverage(result["costCoverage"])
    costs = [usage["cost"] for usage in usages]
    result["cost"] = {
        "total": None,
        "input": None,
        "output": None,
        "source": "aggregate_unique_calls",
        "currency": "USD",
        "reason": "cost_missing",
        "pricingVersion": None,
    }
    if (
        costs
        and all(
            cost["total"] is not None and cost["currency"] == "USD" for cost in costs
        )
        and not clipped and result["unknownReason"] != "ambiguous_nested_generations"
    ):
        for field in ("total", "input", "output"):
            if all(cost[field] is not None for cost in costs):
                result["cost"][field] = _text(
                    sum((Decimal(cost[field]) for cost in costs), Decimal(0))
                )
        result["cost"]["reason"] = None
    return result
