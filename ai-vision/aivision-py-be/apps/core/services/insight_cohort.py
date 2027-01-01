"""Local cohort selection and validation. No text or prototypes outlive a window."""

import re
from collections import defaultdict

from .insight_analysis import (
    EXCERPT_LENGTH,
    MODEL_BATCH_SIZE,
    UNMATCHED,
    InsightAnalysisError,
    _comparable,
    _excerpt,
    contrasts,
)


def assessment_batches(samples):
    """Rotate repeated requests across calls to avoid treating peers as context."""
    count = (len(samples) + MODEL_BATCH_SIZE - 1) // MODEL_BATCH_SIZE
    if count <= 1:
        return [samples] if samples else []
    by_request = defaultdict(list)
    for sample in samples:
        by_request[sample["input"]].append(sample)
    grouped = [s for group in by_request.values() for s in group]
    return [grouped[i::count] for i in range(count)]


def _units(samples):
    pairs = dict(contrasts(samples))
    peers = set(pairs.values())
    return [
        (i, pairs[i]) if i in pairs else (i,)
        for i in range(len(samples))
        if i not in peers
    ]


def _terms(samples, unit):
    # Mask variable numbers for diversity scoring only. Keep original values
    # for inference and never match different orders as counterexamples.
    text = " ".join(
        samples[i][k][:EXCERPT_LENGTH] for i in unit for k in ("input", "output")
    )
    text = re.sub(r"\d+", "#", text.casefold())
    return {text[i : i + 3] for i in range(max(1, len(text) - 2))}


def _similarity(left, right):
    return len(left & right) / len(left | right)


def _representatives(samples, units, room, *, balance):
    """Reserve temporal coverage, then fill unused slots with novel templates."""
    if balance:
        samples = [_excerpt(i, sample) for i, sample in enumerate(samples)]
    terms = [_terms(samples, unit) for unit in units]
    seen, chosen = set(), set()
    overlap = [0.0] * len(units)

    def score(i):
        novelty = len(terms[i] - seen) / len(terms[i])
        return (-overlap[i], novelty, len(units[i]), -i)

    def select(best):
        chosen.add(best)
        seen.update(terms[best])
        if balance:
            # A frequent template can otherwise occupy every spare slot once
            # all trigrams are seen. Discount incidental overlap by squaring.
            for i, candidate in enumerate(terms):
                if i not in chosen:
                    overlap[i] += _similarity(candidate, terms[best]) ** 2
        return len(units[best])

    # A contrast takes two slots. Leave room for one from every time slice.
    slices = room // 2
    for i in range(slices):
        start, end = i * len(units) // slices, (i + 1) * len(units) // slices
        room -= select(max(range(start, end), key=score))
    while room:
        available = (
            i for i, u in enumerate(units) if i not in chosen and len(u) <= room
        )
        best = max(available, key=score, default=None)
        if best is None:
            break
        room -= select(best)
    return chosen


def batches(samples, discover, *, compact=False, balance=False):
    if len(samples) <= MODEL_BATCH_SIZE:
        if samples:
            yield samples
        return
    units = _units(samples)
    limit = MODEL_BATCH_SIZE
    if discover:
        if compact:
            # Move spare capacity from the last batch to the expensive step
            # that has to both discover and assign. Keep even capacity for pairs.
            spare = -len(samples) % MODEL_BATCH_SIZE
            limit -= min(MODEL_BATCH_SIZE // 2, spare) // 2 * 2
        initial = _representatives(samples, units, limit, balance=balance)
        units = sorted(enumerate(units), key=lambda item: item[0] not in initial)
        units = [unit for _, unit in units]
    # Swap in a singleton at an odd boundary. When just pairs remain, a
    # short odd batch still fits in ceil(n / 40) because 40 is even.
    batch = []
    for i, unit in enumerate(units):
        if len(batch) == limit - 1 and len(unit) == 2:
            for j in range(i + 1, len(units)):
                if len(units[j]) == 1:
                    units[i], units[j] = units[j], unit
                    unit = units[i]
                    break
            else:
                yield batch
                batch = []
                limit = MODEL_BATCH_SIZE
        for index in unit:
            batch.append(samples[index])
            if len(batch) == limit:
                yield batch
                batch = []
                limit = MODEL_BATCH_SIZE
    if batch:
        yield batch


def order_related(batch):
    """Present related excerpts together without inferring a single assignment."""
    if len(batch) < 3:
        return batch
    # Preserve contrast pairs and the selected discovery cohort. Only compare
    # visible text within this bounded call, never across windows or batches.
    visible = [_excerpt(i, sample) for i, sample in enumerate(batch)]
    units = _units(batch)
    terms = [_terms(visible, unit) for unit in units]
    remaining = list(range(len(units)))
    ordered = []
    current = 0
    while remaining:
        remaining.remove(current)
        ordered.extend(batch[i] for i in units[current])
        if remaining:
            anchor = terms[current]
            # Equal similarities keep the original order. Numeric masking
            # affects proximity only; every row keeps its actual values.
            current = max(
                remaining,
                key=lambda i: _similarity(anchor, terms[i]),
            )
    return ordered


def link_comparisons(samples, evidence):
    """Pick the newest distinct reply of the opposite outcome, across batches."""
    rows = {row.trace_id: row for row in evidence}
    candidates = defaultdict(dict)
    for sample in samples:
        row = rows[sample["trace_id"]]
        if (
            row.outcome in ("problem", "success")
            and not row.truncated
            and _comparable(sample)
        ):
            # The two newest distinct replies suffice to exclude a self-match.
            replies = candidates[(row.outcome, sample["input"])]
            if len(replies) < 2:
                replies.setdefault(sample["output"].strip(), row.trace_id)
    for sample in samples:
        row = rows[sample["trace_id"]]
        if row.category and row.outcome and not row.truncated and _comparable(sample):
            opposite = "success" if row.outcome == "problem" else "problem"
            replies = candidates.get((opposite, sample["input"]), {})
            row.comparison_id = next(
                (
                    key
                    for answer, key in replies.items()
                    if answer != sample["output"].strip()
                ),
                "",
            )


def audit(samples, evidence, direction, categories):
    """Cross-batch invariant: exactly one decision per source and topic per target."""
    remaining = {sample["trace_id"] for sample in samples}
    if len(samples) != len(remaining):
        raise InsightAnalysisError()
    allowed = {
        (topic["name"], group["name"])
        for topic in categories
        for group in topic["subcategories"]
    }
    allowed.add((UNMATCHED, UNMATCHED))
    target = {"negative": "problem", "positive": "success", "usage": ""}[direction]
    valid = ("",) if direction == "usage" else ("problem", "success", "unknown")
    for row in evidence:
        if row.trace_id not in remaining or row.outcome not in valid:
            raise InsightAnalysisError()
        remaining.remove(row.trace_id)
        if row.outcome == target:
            if (row.category, row.subcategory) not in allowed:
                raise InsightAnalysisError()
        elif row.category or row.subcategory:
            raise InsightAnalysisError()
    if remaining:
        raise InsightAnalysisError()
    return {
        "insight.analyzed": len(evidence),
        "insight.unmatched_count": sum(row.category == UNMATCHED for row in evidence),
        "insight.unknown_count": sum(row.outcome == "unknown" for row in evidence),
    }
