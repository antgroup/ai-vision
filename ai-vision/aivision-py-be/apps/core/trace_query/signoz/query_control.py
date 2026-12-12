"""One reader emergency control, shared by Trace, Session and facets."""
from dataclasses import replace

from django.conf import settings

from ..types import TraceQueryServiceError


def query_mode():
    mode = getattr(settings, "AIVISION_QUERY_MODE", "auto")
    if mode not in {"auto", "raw"}:
        raise TraceQueryServiceError("Invalid AIVISION_QUERY_MODE; expected auto or raw", 3011)
    return mode


DIAGNOSIS_OUTPUT_EXCLUSION_LIMIT = "diagnosis_output_exclusion_limit"


class AgentTraceListScopeUnsupported(Exception):
    """The data backend explicitly rejected the optional list scope."""


class AgentTraceListScopeCapacity(TraceQueryServiceError):
    """The backend supports the scope but cannot exclude this window's outputs."""

    def __init__(self, reason):
        super().__init__("Agent Traces cannot exclude diagnosis outputs in this time range; "
                         "narrow the time range and retry", 3036, reason=reason)


def rejects_agent_trace_list_scope(reason):
    """True only when the backend refused the optional parameter itself.

    A supported backend reports other reasons, such as
    ``diagnosis_output_exclusion_limit`` when the excluded set is too large.
    """
    return isinstance(reason, str) and "purpose" in reason.lower()


def without_agent_trace_list_purpose(query):
    params = dict(query.query_params)
    params.pop("purpose")
    return replace(query, query_params=params)
