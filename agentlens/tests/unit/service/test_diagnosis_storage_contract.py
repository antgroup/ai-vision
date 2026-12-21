"""Portable routing examples shared with SigNoz's pkg/ingest contract tests."""

import json
from pathlib import Path

import pytest

from agentlens.service.diagnosis_storage import DiagnosisStorageError, resolve_diagnosis_storage

FIXTURE = Path(__file__).parents[2] / "fixtures" / "diagnosis_storage" / "v1.json"
CONTRACT = json.loads(FIXTURE.read_text())


@pytest.mark.parametrize("case", CONTRACT["cases"], ids=lambda case: case["id"])
def test_reader_uses_publication_destination(case):
    mode = case["mode"]
    source = "signoz_traces"
    outputs = "signoz_diagnosis_outputs"
    descriptor = {
        "schema_version": CONTRACT["schema_version"],
        "mode": mode,
        "installation_id": "a" * 32,
        "prefix": "signoz",
        "business_table": source,
        "result_table": outputs if mode == "split" else source,
    }
    if mode == "legacy":
        for expected in ("legacy", "split"):
            with pytest.raises(DiagnosisStorageError):
                resolve_diagnosis_storage(
                    expected_mode=expected, business_table=source, capability=descriptor
                )
        return
    storage = resolve_diagnosis_storage(
        expected_mode=mode, business_table=source, capability=descriptor
    )
    with pytest.raises(DiagnosisStorageError):
        resolve_diagnosis_storage(
            expected_mode="legacy",
            business_table=source,
            capability=descriptor,
        )
    # The provider tests enforce wire types, atomic rejection, and idempotent writes.
    # Here check that the two readers can recover exactly the promised physical keys.
    destinations = {source: set(case["business"]), outputs: set(case["results"])}
    published = set()
    business = set()
    for resource in case["resources"]:
        for span in resource["spans"]:
            key = "/".join((resource["org"], resource["space"], span["trace_id"], span["span_id"]))
            if not case["reject"]:
                (published if resource["publisher"] else business).add(key)
    assert destinations[storage.business_table] == business
    assert destinations[storage.result_table] == published
