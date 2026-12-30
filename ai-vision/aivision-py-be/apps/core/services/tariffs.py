"""Versioned, Space-owned tariffs for measured model and API usage.

Native prices are recorded with a frozen conversion rate to USD, the existing
aggregation currency. Nothing is fetched from a provider on a trace read.
"""
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal, InvalidOperation, localcontext
import json
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

TOKEN_METERS = {"input", "output", "cacheReadInput", "cacheWriteInput", "reasoning"}
OTHER_METERS = {"images", "videoSeconds", "audioSeconds", "characters", "requests", "embeddingTokens"}
METERS = TOKEN_METERS | OTHER_METERS
_SUPPLIER_FIELDS = ("currency", "usdPerCurrencyUnit", "discount")


class TariffError(ValueError):
    pass


def decimal(value, *, positive=False):
    if isinstance(value, bool) or not isinstance(value, (int, str, float, Decimal)):
        raise TariffError("Expected a decimal amount")
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise TariffError("Invalid decimal amount") from None
    if (not number.is_finite() or number < 0 or (positive and not number)
            or number > Decimal("1e12") or number.as_tuple().exponent < -24):
        raise TariffError("Decimal amount is out of range")
    return number


def _fields(value, allowed, required=()):
    if not isinstance(value, dict) or set(value) - set(allowed) or not set(required) <= value.keys():
        raise TariffError("Invalid tariff fields")
    return value


def _money(value):
    return format(value, "f")


def _currency(value):
    if not isinstance(value, str) or not re.fullmatch("[A-Z]{3}", value):
        raise TariffError("Expected a three-letter currency code")
    return value


def _conversion(currency, raw):
    if currency == "USD":
        if decimal(raw.get("usdPerCurrencyUnit", 1), positive=True) != 1:
            raise TariffError("USD conversion must be one")
        return Decimal(1)
    return decimal(raw.get("usdPerCurrencyUnit"), positive=True)


def normalize_supplier_defaults(raw):
    """Validate defaults even when no rule uses them or a rule overrides them."""
    _fields(raw, _SUPPLIER_FIELDS)
    result = {}
    if "currency" in raw:
        currency = _currency(raw["currency"])
        conversion = _conversion(currency, raw)
        result.update(currency=currency, usdPerCurrencyUnit=_money(conversion))
    elif "usdPerCurrencyUnit" in raw:
        raise TariffError("Conversion requires an explicit currency")
    if "discount" in raw:
        discount = decimal(raw["discount"], positive=True)
        if discount > 1:
            raise TariffError("Discount must be greater than zero and at most one")
        result["discount"] = _money(discount)
    return result


def _rates(value):
    _fields(value, METERS)
    result = {}
    for key, rate in value.items():
        _fields(rate, ("price", "per"), ("price",))
        default_unit = 1000000 if key in TOKEN_METERS or key == "embeddingTokens" else 1
        result[key] = {
            "price": _money(decimal(rate["price"])),
            "per": _money(decimal(rate.get("per", default_unit), positive=True)),
        }
    return result


def _valid_text(value):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _condition(raw):
    _fields(raw, ("aboveInputTokens", "dimensions", "window"))
    if not raw:
        raise TariffError("A tariff override requires a condition")
    result = {}
    if "aboveInputTokens" in raw:
        count = raw["aboveInputTokens"]
        if type(count) is not int or not 0 <= count <= 10**12:
            raise TariffError("Invalid input token threshold")
        result["aboveInputTokens"] = count
    if "dimensions" in raw:
        dims = raw["dimensions"]
        if (not isinstance(dims, dict) or not dims or len(dims) > 16
                or any(not isinstance(k, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", k)
                       or not _valid_text(v) or len(v) > 128 for k, v in dims.items())):
            raise TariffError("Invalid tariff dimensions")
        result["dimensions"] = dict(dims)
    if "window" in raw:
        window = _fields(raw["window"], ("timezone", "weekdays", "startMinute", "endMinute"),
                         ("timezone", "weekdays", "startMinute", "endMinute"))
        if not _valid_text(window["timezone"]):
            raise TariffError("Unknown tariff time zone")
        try:
            ZoneInfo(window["timezone"])
        except (ZoneInfoNotFoundError, TypeError, ValueError):
            raise TariffError("Unknown tariff time zone") from None
        days = window["weekdays"]
        start, end = window["startMinute"], window["endMinute"]
        if (not isinstance(days, list) or not days or any(type(d) is not int or not 0 <= d <= 6 for d in days)
                or type(start) is not int or type(end) is not int or not 0 <= start < end <= 1440):
            raise TariffError("Invalid tariff time window")
        result["window"] = {"timezone": window["timezone"], "weekdays": sorted(set(days)),
                            "startMinute": start, "endMinute": end}
    return result


def normalize_tariff(raw):
    _fields(raw, (*_SUPPLIER_FIELDS, "rates", "overrides"), ("currency", "rates"))
    defaults = normalize_supplier_defaults({key: raw[key] for key in _SUPPLIER_FIELDS if key in raw})
    defaults.setdefault("discount", "1")
    rates = _rates(raw["rates"])
    if not rates:
        raise TariffError("At least one meter is required")
    overrides = raw.get("overrides", [])
    if not isinstance(overrides, list) or len(overrides) > 64:
        raise TariffError("Invalid tariff overrides")
    normalized = []
    for override in overrides:
        _fields(override, ("when", "rates"), ("when", "rates"))
        changes = _rates(override["rates"])
        if not changes or set(changes) - rates.keys():
            raise TariffError("Override meters must be present in base rates")
        normalized.append({"when": _condition(override["when"]), "rates": changes})
    return {**defaults, "rates": rates, "overrides": normalized}


def _matches(condition, usage, dims, observed_at):
    missing = False
    if "aboveInputTokens" in condition:
        count = usage.get("input")
        if count is None:
            missing = True
        elif count <= condition["aboveInputTokens"]:
            return False
    for field, expected in condition.get("dimensions", {}).items():
        actual = dims.get(field)
        if not _valid_text(actual):
            missing = True
        elif actual != expected:
            return False
    if "window" in condition:
        window = condition["window"]
        if observed_at is None:
            missing = True
        else:
            local = observed_at.astimezone(ZoneInfo(window["timezone"]))
            minute = local.hour * 60 + local.minute
            if local.weekday() not in window["weekdays"] or not window["startMinute"] <= minute < window["endMinute"]:
                return False
    return None if missing else True


def parse_metered_usage(raw):
    """Validate the complete billing object separately from standard token usage."""
    def unique_meters(pairs):
        meters = dict(pairs)
        if len(meters) != len(pairs):
            raise TariffError("Duplicate usage meter")
        return meters

    if isinstance(raw, str):
        try:
            raw = json.loads(raw, parse_float=Decimal, object_pairs_hook=unique_meters)
        except (ValueError, InvalidOperation, RecursionError) as exc:
            raise TariffError("Invalid metered usage") from exc
    if not isinstance(raw, Mapping) or not OTHER_METERS.issuperset(raw):
        raise TariffError("Invalid usage meters")
    return {key: decimal(value) for key, value in raw.items()}


def _quantities(usage, other, rates):
    quantities = {key: usage.get(key) for key in TOKEN_METERS}
    # The ordinary token count is the remainder of an inclusive measurement.
    unknown_bases = set()
    for key, base in (("cacheReadInput", "input"), ("cacheWriteInput", "input"), ("reasoning", "output")):
        value = quantities[key]
        if value is None and key in rates:
            unknown_bases.add(base)
        elif value is not None and quantities[base] is not None:
            quantities[base] -= value
    quantities.update({key: other.get(key) for key in OTHER_METERS})
    if any(v is not None and v < 0 for v in quantities.values()):
        raise TariffError("overlapping_usage_buckets")
    # Check for overlap before excluding a remainder we cannot determine.
    for base in unknown_bases:
        quantities[base] = None
    return quantities


def calculate_tariff(tariff, usage, other, dims, observed_at: datetime | None):
    """Return USD components, currency, native total and any reason for a partial estimate.

    Missing rates leave the total unknown, but independently priced usage
    can still contribute to a subtotal. A zero rate is an explicit price.
    """
    rates = dict(tariff["rates"])
    quantities = _quantities(usage, other, rates)
    unresolved = set()
    for override in tariff["overrides"]:
        affected = {key for key in override["rates"] if quantities[key]}
        if not affected:
            continue
        matches = _matches(override["when"], usage, dims, observed_at)
        if matches is None:
            unresolved.update(affected)
        elif matches:
            # A later matching override replaces earlier rates for these meters.
            rates.update(override["rates"])
            unresolved.difference_update(affected)
    reason = None
    if any(quantities[key] is None for key in rates):
        reason = "usage_missing"
    elif unresolved:
        reason = "tariff_condition_missing"
    elif any(value and key not in rates for key, value in quantities.items()):
        reason = "price_bucket_missing"
    priced = {key: rate for key, rate in rates.items() if quantities[key] is not None and key not in unresolved}
    if reason and not any(quantities[key] for key in priced):
        # Empty priced buckets do not prove any portion of the call was free.
        return {}, tariff["currency"], None, reason
    with localcontext() as context:
        context.prec = 40
        discount = decimal(tariff["discount"], positive=True)
        conversion = decimal(tariff["usdPerCurrencyUnit"], positive=True)
        native = {
            key: decimal(quantities[key]) * decimal(rate["price"])
            / decimal(rate["per"], positive=True) * discount
            for key, rate in priced.items()
        }
        converted = {key: value * conversion for key, value in native.items()}
        total = None if reason else sum(native.values(), Decimal(0))
        return converted, tariff["currency"], total, reason


def reported_cost(raw):
    _fields(raw, ("currency", "usdPerCurrencyUnit", "total"), ("currency", "total"))
    currency = _currency(raw["currency"])
    native = decimal(raw["total"])
    return native * _conversion(currency, raw), currency, native
