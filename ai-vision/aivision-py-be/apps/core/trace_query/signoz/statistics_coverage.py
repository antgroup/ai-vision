"""Shared window coverage contract for dashboard counts and recent operations."""
from ..types import TraceQueryServiceError


def decode_window_coverage(payload, wire):
    """Accept only explicit, version-fenced capacity exclusions in one Agent."""
    meta = payload['meta']
    if payload.get('complete') is True and meta.get('complete') is True and 'coverage' not in meta:
        return None

    coverage = meta.get('coverage')
    generation = meta.get('maintenance_generation')
    if (wire.get('allow_partial') != 'true' or not wire.get('agent_uuid')
            or payload.get('complete') is not False or meta.get('complete') is not False
            or type(generation) is not int or not 1 <= generation < 2**63
            or not isinstance(coverage, dict)
            or set(coverage) != {'reason', 'includedTraceCount', 'excludedTraceCount'}
            or coverage['reason'] != 'summary_limit'):
        raise TraceQueryServiceError('Invalid statistics window coverage', 3035)
    included, excluded = coverage['includedTraceCount'], coverage['excludedTraceCount']
    # Match the bounded source probe and the pre-exclusion window limit.
    if (type(included) is not int or type(excluded) is not int or not 1 <= excluded <= 64
            or included < 1 or included + excluded > 50000):
        raise TraceQueryServiceError('Invalid statistics window counts', 3035)
    return coverage
