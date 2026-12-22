"""Resolve the two telemetry roles once, before accepting work or serving requests."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

import httpx
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from agentlens.infra.signoz.client import SignozQueryError
from agentlens.infra.signoz.ob_client import SignozObClient

if TYPE_CHECKING:
    from agentlens.config import Settings


class DiagnosisStorageError(ValueError):
    """A bounded startup error, safe to report without a URL, response body or key."""


@dataclass(frozen=True)
class DiagnosisStorage:
    mode: str
    business_table: str
    result_table: str
    business_schema: str | None = None
    installation_id: str | None = None
    has_mixed_outputs: bool | None = None

    @property
    def mixed_table(self) -> str:
        return self.business_table.removesuffix("_traces") + "_diagnosis_mixed"


def resolve_diagnosis_storage(
    *, expected_mode: str, business_table: str, capability: Mapping[str, object] | None
) -> DiagnosisStorage:
    if (
        expected_mode != "split"
        or not isinstance(business_table, str)
        or not business_table.strip()
    ):
        raise DiagnosisStorageError("Invalid diagnosis storage configuration")
    if not isinstance(capability, Mapping):
        raise DiagnosisStorageError("Missing diagnosis storage capability")
    prefix = capability.get("prefix")
    if not isinstance(prefix, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,31}", prefix):
        raise DiagnosisStorageError("Invalid diagnosis storage prefix")
    installation_id = capability.get("installation_id")
    if not isinstance(installation_id, str) or not re.fullmatch(r"[0-9a-f]{32}", installation_id):
        raise DiagnosisStorageError("Invalid diagnosis storage installation ID")
    result = f"{prefix}_diagnosis_outputs"
    if (
        type(capability.get("schema_version")) is not int
        or capability["schema_version"] != 1
        or capability.get("mode") != expected_mode
        or business_table != f"{prefix}_traces"
        or capability.get("business_table") != business_table
        or capability.get("result_table") != result
    ):
        raise DiagnosisStorageError("Incompatible diagnosis storage capability")
    return DiagnosisStorage(expected_mode, business_table, result, installation_id=installation_id)


def _require_endpoint(endpoint: str) -> None:
    try:
        url = httpx.URL(endpoint)
    except httpx.InvalidURL:
        raise DiagnosisStorageError("Invalid diagnosis service endpoint") from None
    if (
        url.scheme not in ("http", "https")
        or not url.host
        or url.userinfo
        or url.query
        or url.fragment
    ):
        raise DiagnosisStorageError("Invalid diagnosis service endpoint")


def require_scoped_publisher(settings: Settings) -> None:
    _require_endpoint(settings.antcollector_url)
    _require_endpoint(settings.aivision_ingest_token_url)
    if not settings.token.strip() or not settings.signoz_org_id.strip():
        raise DiagnosisStorageError("Missing scoped diagnosis publisher credentials")
    if os.getenv("OTEL_SDK_DISABLED", "").strip().lower() == "true":
        raise DiagnosisStorageError("Split diagnosis publication requires an enabled OTLP SDK")


def _check_reader(settings: Settings, storage: DiagnosisStorage) -> DiagnosisStorage:
    """The direct SQL reader must see the same provisioned role as the HTTP provider."""
    marker_table = storage.business_table[: -len("_traces")] + "_diagnosis_storage"
    try:
        schema = make_url(settings.signoz_ob_url).database
        if not schema:
            raise DiagnosisStorageError("Missing SigNoz reader database")
        reader = SignozObClient(
            settings.signoz_ob_url, timeout_sec=settings.signoz_query_timeout_sec
        )
        try:
            # Identical names in different databases do not identify one installation.
            expected = {
                "storage_mode": "split",
                "schema_version": 1,
                "installation_id": storage.installation_id,
            }
            # Only offline migration can add mixed spans. Check the same installation
            # in one statement on every startup. Empty span IDs reserve retired traces.
            marker = reader.query(
                f"SELECT {', '.join(expected)}, "
                f"EXISTS (SELECT 1 FROM `{storage.mixed_table}` WHERE span_id <> '') "
                f"AS has_mixed_outputs FROM `{marker_table}` WHERE id = 1 AND ready = TRUE",
                log_sql=False,
            )
            if len(marker) != 1 or any(marker[0].get(k) != v for k, v in expected.items()):
                raise DiagnosisStorageError(
                    "Incompatible SigNoz reader storage mode or installation"
                )
            mixed = marker[0].get("has_mixed_outputs")
            if mixed not in (0, 1):
                raise DiagnosisStorageError("Invalid SigNoz mixed-span check")
            for table in (storage.business_table, storage.result_table, storage.mixed_table):
                reader.query(
                    f"SELECT org_id, space_id, trace_id, span_id FROM `{table}` LIMIT 0",
                    log_sql=False,
                )
        finally:
            reader.close()
    except (SignozQueryError, SQLAlchemyError):
        raise DiagnosisStorageError("SigNoz diagnosis storage unavailable") from None
    return replace(storage, business_schema=schema, has_mixed_outputs=bool(mixed))


def load_diagnosis_storage(settings: Settings) -> DiagnosisStorage:
    mode = settings.diagnosis_storage_mode
    key = settings.diagnosis_storage_key.get_secret_value()
    if mode != "split" or not key.strip():
        raise DiagnosisStorageError("Expected split diagnosis storage and a discovery key")
    require_scoped_publisher(settings)
    _require_endpoint(settings.signoz_ingest_endpoint)
    try:
        response = httpx.get(
            settings.signoz_ingest_endpoint.rstrip("/") + "/v1/diagnosis-storage",
            headers={"X-AIVision-Diagnosis-Storage-Key": key},
            follow_redirects=False,
            trust_env=False,
            timeout=5,
        )
        response.raise_for_status()
        capability = response.json()
    except (httpx.HTTPError, ValueError):
        raise DiagnosisStorageError("Failed to verify diagnosis storage") from None
    if not isinstance(capability, Mapping):
        raise DiagnosisStorageError("Invalid diagnosis storage response")
    storage = resolve_diagnosis_storage(
        expected_mode=mode, business_table=settings.signoz_spans_table, capability=capability
    )
    return _check_reader(settings, storage)
