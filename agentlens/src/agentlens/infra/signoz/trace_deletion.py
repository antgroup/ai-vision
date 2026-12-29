"""Client for the paired SigNoz native Trace deletion control plane."""

import re

import httpx

from agentlens.domain.errors import Conflict, ExternalUnavailable
from agentlens.domain.trace_source import NativeTraceSource, exact_trace_ids

_TRACE_ID = re.compile(r"[0-9a-f]{32}")


class NativeTraceDeletionClient:
    def __init__(
        self,
        endpoint: str,
        key: str,
        org_id: str,
        *,
        client: httpx.Client | None = None,
    ) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.key = key
        self.org_id = org_id
        self.http = client or httpx.Client(timeout=10, follow_redirects=False)

    def resolve(self, space: str, trace_ids: list[str]) -> dict[str, NativeTraceSource]:
        ids = list(dict.fromkeys(i for i in trace_ids if _TRACE_ID.fullmatch(i) and int(i, 16)))
        refs: dict[str, NativeTraceSource] = {}
        for offset in range(0, len(ids), 1000):
            batch = ids[offset : offset + 1000]
            try:
                response = self.http.post(
                    self.endpoint + "/v1/trace-deletions/resolve",
                    headers={"X-AIVision-Trace-Deletion-Key": self.key},
                    json={"org_id": self.org_id, "space_id": space, "trace_ids": batch},
                )
                if response.status_code == 409:
                    raise Conflict("source_busy")
                response.raise_for_status()
                body = response.json()
                if body["phase"] != "open" or not isinstance(body["sources"], list):
                    raise ValueError("invalid native Trace source response")
                for item in body["sources"]:
                    source = NativeTraceSource(**item)
                    if (
                        (source.org_id, source.space_id) != (self.org_id, space)
                        or source.trace_id not in batch
                        or source.trace_id in refs
                    ):
                        raise ValueError("unexpected native Trace source")
                    refs[source.trace_id] = source
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                raise ExternalUnavailable("native Trace source resolution unavailable") from exc
        return refs

    def is_current(self, ref: NativeTraceSource) -> bool:
        return self.resolve(ref.space_id, [ref.trace_id]).get(ref.trace_id) == ref

    def verify_command(
        self, request_id: str, sources: list[NativeTraceSource], phases: set[str]
    ) -> list[str] | None:
        scope = sources[0]
        try:
            response = self.http.post(
                self.endpoint + "/v1/trace-deletions/state",
                headers={"X-AIVision-Trace-Deletion-Key": self.key},
                json={
                    "org_id": scope.org_id,
                    "space_id": scope.space_id,
                    "agent_id": scope.agent_id,
                    "request_id": request_id,
                },
            )
            if response.status_code in (404, 409):
                raise Conflict("source_busy")
            response.raise_for_status()
            state = response.json()
            recorded = {NativeTraceSource(**item) for item in state["sources"]}
            if (
                state["phase"] not in phases
                or recorded != set(sources)
                or len(recorded) != len(state["sources"])
            ):
                raise Conflict("trace_not_deletable")
            if "trace_ids" not in state and "request_id" not in state:
                return None
            ids = state.get("trace_ids")
            if (
                state.get("request_id") != request_id
                or not exact_trace_ids(ids)
                or not {item.trace_id for item in recorded}.issubset(ids)
            ):
                raise Conflict("trace_not_deletable")
            return ids
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            raise ExternalUnavailable(
                "native Trace deletion command could not be verified"
            ) from exc
