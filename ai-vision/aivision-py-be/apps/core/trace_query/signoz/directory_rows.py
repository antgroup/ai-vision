"""Bounded display evidence for a Trace whose summary could not be built."""

from ..content import parse_content_filter
from ..native_query import _decode
from ..types import TraceQueryServiceError


DISPLAY_FIELDS = ('trace_id', 'summaryState', 'start_time_unix_nano', 'span_count', 'normalizedBytes')
STORAGE_FIELDS = {*DISPLAY_FIELDS, 'sourceRevision', 'resource.attributes.aivision.agent.id',
                  'resource.attributes.aivision.space.id'}


def check_directory_request(params):
    """This display option cannot participate in filtering, ranking or strict reads."""
    order = params.get('orderBy', params.get('order_by', 'start_time_unix_nano.desc'))
    if (params.get('allow_partial_summaries') is not True
            or not {'trace_id', 'start_time_unix_nano', 'span_count'} <= set(params['fields'])
            or not all(isinstance(params.get(key), str) and params[key].strip()
                       for key in ('agent_product', 'agent_uuid'))
            or order not in ('start_time_unix_nano.asc', 'start_time_unix_nano.desc')
            or params.get('searchType', params.get('search_type', 'traceId')) != 'traceId'
            or parse_content_filter(params).active
            or _decode(params.get('filters') or [])
            or any(params.get(key) for key in ('keyword', 'input_keyword', 'trace_id', 'traceId', 'session_id',
                   'sessionId', 'tags', 'tag', 'env', 'scene', 'username', 'purpose', 'entry_only',
                   'bucket', 'groupBy', 'allow_partial_content'))):
        raise TraceQueryServiceError('Directory rows require an unfiltered Agent list ordered by time', 3027)


def validated_directory_rows(rows, meta, *, enabled, descending):
    """Verify a mixed page before splitting directory evidence from canonical summaries."""
    def invalid():
        raise TraceQueryServiceError('Invalid Trace directory evidence', 3035)

    directory = {}
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            invalid()
        if row.get('summaryState') != 'directory_only':
            continue
        if (not enabled or set(row) != STORAGE_FIELDS
                or row['resource.attributes.aivision.agent.id'] != meta['agent_uuid']
                or row['resource.attributes.aivision.space.id'] != meta['space_id']
                or type(row['sourceRevision']) is not int or row['sourceRevision'] < 1
                or not all(type(row[k]) is int and 0 < row[k] < 2**53 for k in ('span_count', 'normalizedBytes'))):
            invalid()
        start = row['start_time_unix_nano']
        if (not isinstance(start, str) or len(start) > 20 or not start.isascii() or not start.isdigit()
                or not meta['from'] * 10**6 <= int(start) < min(meta['to'] * 10**6, 2**64)):
            invalid()
        directory[index] = {key: row[key] for key in DISPLAY_FIELDS}

    count = meta.get('directoryItems', 0)
    if (type(count) is not int or not len(directory) <= count <= meta['totalItems'] - len(rows) + len(directory)
            or count and (not enabled or meta.get('summaryCoverageComplete') is not False
                          or 'windowTotalItems' not in meta)):
        invalid()
    if directory:
        # A directory row occupies its real position, including timestamp ties.
        keys = []
        for row in rows:
            start, identifier = row.get('start_time_unix_nano'), row.get('trace_id')
            if (not isinstance(identifier, str) or not identifier or not isinstance(start, str)
                    or len(start) > 20 or not start.isascii() or not start.isdigit()):
                invalid()
            keys.append((int(start), identifier))
        if keys != sorted(keys, reverse=descending):
            invalid()
    return directory
