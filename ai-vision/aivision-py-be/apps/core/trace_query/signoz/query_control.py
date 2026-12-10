"""One reader emergency control, shared by Trace, Session and facets."""
from dataclasses import replace

from django.conf import settings

from ..types import TraceQueryServiceError


def query_mode():
    mode = getattr(settings, "AIVISION_QUERY_MODE", "auto")
    if mode not in {"auto", "raw"}:
        raise TraceQueryServiceError("Invalid AIVISION_QUERY_MODE; expected auto or raw", 3011)
    return mode


class AgentTraceListScopeUnsupported(Exception):
    """The data backend explicitly rejected the optional list scope."""


def without_agent_trace_list_purpose(query):
    params = dict(query.query_params)
    params.pop("purpose")
    return replace(query, query_params=params)
