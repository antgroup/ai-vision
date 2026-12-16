"""Optional v1 topic proof for a complete, canonical native Trace."""
from ..content import FILE_TYPES, CONTENT_TYPES, ContentFilter, native_trace_content_types
from ..native_query import _content_source
from ..types import TraceQueryServiceError

# Stable storage layout shared with SigNoz. A file sets its undirected bit
# and the corresponding direction bit. Operation bits ignore direction.
_OPERATIONS = ('conversation', 'mcp', 'skill', 'memory')
_FILES = ('image', 'audio', 'video', 'pdf', 'markdown', 'html', 'powerpoint')
_ALL = ContentFilter(tuple(sorted(CONTENT_TYPES)))


def visible_topic_filter(content, allow_media):
    if not content.can_match(allow_media=allow_media):
        return None
    topics = content.types or sorted(FILE_TYPES)
    visible = [topic for topic in topics if allow_media or topic not in FILE_TYPES]
    return ':'.join((content.mode if content.types else 'any', content.direction, ','.join(visible)))


def valid_models(models):
    return (isinstance(models, list) and len(models) <= 128
            and all(isinstance(name, str) and name and len(name.encode()) <= 255 for name in models))


def project_topics(trace):
    # A decline differs from a complete empty set. A targeted lookup can
    # succeed even when scanning every type would exceed an inspection bound.
    declined = {'mask': -1, 'sources': []}
    first = {}
    try:
        native_trace_content_types(trace, _ALL, allow_media=True, sources=first, by_direction=True)
    except TraceQueryServiceError as exc:
        if exc.reason == 'content_inspection_limit':
            return declined
        raise
    except (TypeError, ValueError, RecursionError):
        # Malformed optional evidence must not invalidate the ordinary list.
        return declined
    mask = 0
    sources = []
    for (topic, direction), (span, _) in first.items():
        source = _content_source(topic, span, direction)
        identifier = source['spanId']
        if (not isinstance(identifier, str) or not 1 <= len(identifier) <= 16
                or any(c not in '0123456789abcdef' for c in identifier)):
            return declined
        for field in ('spanStartNs', 'sourceRevision'):
            value = source.get(field)
            if (not isinstance(value, str) or not value.isascii() or not value.isdigit()
                    or len(value) > 20 or int(value) >= 2**64 or field == 'sourceRevision' and not int(value)):
                return declined
        if direction:
            bit = 1 << (len(_OPERATIONS) + _FILES.index(topic))
            mask |= bit | (bit << (len(_FILES) if direction == 'input' else 2 * len(_FILES)))
        else:
            mask |= 1 << _OPERATIONS.index(topic)
        sources.append(source)
    return {'mask': mask, 'sources': sources}


def select_sources(row, content, allow_media):
    """Return None for missing proof and [] for a verified exclusion."""
    sources = row.get('_visibleTopicsV1')
    if (row.get('_topicsAllowMedia') is not allow_media or not isinstance(sources, list)
            or len(sources) > len(_OPERATIONS) + 2 * len(_FILES)):
        return None
    first = {}
    for source in sources:
        if not isinstance(source, dict):
            return None
        topic = source.get('topic')
        if not isinstance(topic, str) or topic not in CONTENT_TYPES:
            return None
        if topic in FILE_TYPES:
            direction = source.get('direction')
            if not allow_media or direction not in ('input', 'output'):
                return None
            if content.direction not in ('any', direction):
                continue
        first.setdefault(topic, source)
    return [first[topic] for topic in content.matching_types(set(first)) or ()]
