"""Verified identity of one retained native Trace incarnation."""

import json
import re
from dataclasses import asdict, dataclass

SOURCE_REFS_ATTRIBUTE = "aivision.internal.source_refs"
_TRACE_ID = re.compile(r"[0-9a-f]{32}")
_IDENTITY = re.compile(r"[A-Za-z0-9._:-]{1,128}")


@dataclass(frozen=True)
class NativeTraceSource:
    org_id: str
    space_id: str
    agent_id: str
    trace_id: str
    source_id: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.trace_id, str)
            or not _TRACE_ID.fullmatch(self.trace_id)
            or self.trace_id == "0" * 32
            or any(
                not isinstance(identifier, str) or not _IDENTITY.fullmatch(identifier)
                for identifier in (self.org_id, self.space_id, self.agent_id, self.source_id)
            )
        ):
            raise ValueError("invalid native Trace source identity")


def encode_source_refs(sources: list[NativeTraceSource]) -> str:
    """Encode for the trusted AgentLens telemetry route, keeping the keys stable."""
    return json.dumps([asdict(source) for source in dict.fromkeys(sources)], separators=(",", ":"))


def decode_source_refs(value: str) -> list[NativeTraceSource]:
    refs = json.loads(value)
    if not isinstance(refs, list):
        raise ValueError("invalid native Trace source references")
    return [NativeTraceSource(**ref) for ref in refs]


def exact_trace_ids(value: object) -> bool:
    """Only a bounded canonical ID set can narrow a deletion or writer fence."""
    return (
        isinstance(value, list)
        and 0 < len(value) <= 1000
        and all(isinstance(v, str) and _TRACE_ID.fullmatch(v) and v != "0" * 32 for v in value)
        and value == sorted(set(value))
    )
