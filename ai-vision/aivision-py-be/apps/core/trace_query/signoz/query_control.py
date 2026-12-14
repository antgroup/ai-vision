"""One reader emergency control, shared by Trace, Session and facets."""
import threading
import time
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

# A backend either supports the optional list scope or it does not; probing it
# on every request would charge every list and facet read one rejected round
# trip for as long as the pinned image lacks the parameter. Remember the answer
# briefly so the cost is paid once per interval instead of once per request.
AGENT_TRACE_LIST_SCOPE_TTL_SECONDS = 120.0

_scope_lock = threading.Lock()
_scope_unsupported_until: dict[tuple[str, str], float] = {}


def _scope_key(space, agent_product):
    return (str(getattr(space, "uuid", "") or ""), str(agent_product or ""))


def agent_trace_list_scope_active(space, agent_product, *, now=None):
    """False while this backend is known to reject the optional scope."""
    with _scope_lock:
        until = _scope_unsupported_until.get(_scope_key(space, agent_product))
    if until is None:
        return True
    return until <= (time.monotonic() if now is None else now)


def remember_agent_trace_list_scope_unsupported(space, agent_product, *, now=None):
    """Skip the scope on later requests so they keep the previous call count."""
    deadline = (time.monotonic() if now is None else now) + AGENT_TRACE_LIST_SCOPE_TTL_SECONDS
    with _scope_lock:
        _scope_unsupported_until[_scope_key(space, agent_product)] = deadline


def forget_agent_trace_list_scope():
    """Drop the memo; used by tests and by an explicit capability re-probe."""
    with _scope_lock:
        _scope_unsupported_until.clear()
