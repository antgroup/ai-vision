"""Trust the native table boundary only on a verified SigNoz installation."""

import re

import httpx
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


def verify_diagnosis_storage():
    """Check the deployment endpoint once at startup, never a Space-provided URL."""
    mode = settings.AIVISION_DIAGNOSIS_STORAGE_MODE
    key = settings.AIVISION_DIAGNOSIS_STORAGE_KEY
    if mode == "legacy" and not key:
        return
    url = settings.SIGNOZ_INTERNAL_URL.rstrip("/")
    table = settings.SIGNOZ_SPANS_TABLE
    match = re.fullmatch(r"([A-Za-z][A-Za-z0-9_]{0,31})_traces", table)
    if mode not in ("legacy", "split") or not key.strip() or not url or not match:
        raise ImproperlyConfigured("Invalid diagnosis storage configuration")
    # Only the operator's internal URL receives the capability key. A different
    # query endpoint could point at legacy data even with the same table name.
    query_url = settings.AIVISION_SIGNOZ_QUERY_ENDPOINT.strip().rstrip("/")
    if mode == "split" and query_url and query_url != url:
        raise ImproperlyConfigured(
            "Split diagnosis storage requires the verified SigNoz query endpoint"
        )
    try:
        response = httpx.get(
            url + "/v1/diagnosis-storage",
            headers={"X-AIVision-Diagnosis-Storage-Key": key},
            timeout=2,
            follow_redirects=False,
            trust_env=False,
        )
        descriptor = response.json() if response.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        raise ImproperlyConfigured("Cannot verify diagnosis storage") from None
    prefix = match[1]
    expected = {
        "schema_version": 1,
        "mode": mode,
        "prefix": prefix,
        "business_table": table,
        "result_table": f"{prefix}_diagnosis_outputs" if mode == "split" else table,
    }
    if (
        not isinstance(descriptor, dict)
        or type(descriptor.get("schema_version")) is not int
        or not isinstance(descriptor.get("installation_id"), str)
        or not re.fullmatch(r"[a-f0-9]{32}", descriptor["installation_id"])
        or any(descriptor.get(k) != v for k, v in expected.items())
    ):
        raise ImproperlyConfigured("Incompatible diagnosis storage")


def is_split_source(query):
    if settings.AIVISION_DIAGNOSIS_STORAGE_MODE != "split":
        return False
    from .routing import resolve_signoz_runtime_config

    config = resolve_signoz_runtime_config(query)
    endpoint = config.get("endpoint") or config.get("signoz_endpoint") or ""
    trusted = settings.SIGNOZ_INTERNAL_URL
    return bool(trusted) and endpoint.rstrip("/") == trusted.rstrip("/")
