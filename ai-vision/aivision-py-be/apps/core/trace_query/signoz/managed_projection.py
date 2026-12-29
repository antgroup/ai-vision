"""Discover live native routes and continuously maintain canonical summaries.

No database credentials or raw SQL enter this process. Multiple backend replicas
may work on a scope safely: the data plane owns enrollment locks and revision
CAS publication. Lost in-memory cursors only repeat bounded idempotent work.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import hashlib
import json
import logging
from time import monotonic
import uuid

import requests
from apps.core.services.model_pricing import get_space_model_prices
from django.db import close_old_connections

from ..types import BaseTraceQuery, TraceQueryServiceError
from .provider import SignozTraceProvider
from .read_model import PATH, projection_context
from .read_model_projection import ProjectionDeferred, project_batch

logger = logging.getLogger(__name__)

# A completed dirty page can be followed by more Spans of the same Trace.
# Spend only part of the normal discovery wait looking for those revisions.
_FOLLOW_ROUNDS = 6
_FOLLOW_BATCHES = 12
_FOLLOW_INTERVAL = 0.2
_FOLLOW_GRACE = 0.35


@dataclass(frozen=True)
class ProjectionTarget:
    key: str
    space_id: str
    client: object
    prices: list = field(default_factory=list)


def discover_targets():
    from apps.core.models import Agent

    agents = (Agent.objects.select_related('space', 'agent_type')
              .filter(status__in=(1, 2), gmt_deleted__isnull=True, space__status=1, space__gmt_deleted__isnull=True,
                      agent_type__status=1, agent_type__gmt_deleted__isnull=True,
                      agent_type__datasources__source_system='signoz',
                      agent_type__datasources__datasource_type='traces',
                      agent_type__datasources__enabled=1,
                      agent_type__datasources__gmt_deleted__isnull=True)
              .order_by('space_id', 'id').distinct())
    targets = {}
    pricing = {}
    for agent in agents.iterator(chunk_size=200):
        try:
            client, _ = SignozTraceProvider._context(BaseTraceQuery(agent.space, None, {
                'agent_product': agent.agent_type.agent_product, 'agent_uuid': str(agent.uuid)}))
        except TraceQueryServiceError as exc:
            # A disabled/reconfigured route must not prevent other spaces from
            # making progress. Never log credential-bearing config or errors.
            logger.warning('Projection route unavailable: agent=%s code=%s', agent.uuid, exc.code)
            continue
        # Keep one consistent price snapshot per Space for this discovery only.
        space_id = str(agent.space.uuid)
        if space_id not in pricing:
            prices = get_space_model_prices(agent.space)
            pricing[space_id] = prices, projection_context(prices)
        prices, context = pricing[space_id]
        identity = [space_id, client.endpoint, client.api_key, context]
        key = hashlib.sha256(json.dumps(identity, separators=(',', ':')).encode()).hexdigest()
        targets.setdefault(key, ProjectionTarget(key, space_id, client, prices))
    return list(targets.values())


class ManagedProjector:
    def __init__(self, *, limit=500):
        self.limit = limit
        self.cursors = {}
        self.worker_id = uuid.uuid4().hex
        self._pending = deque()
        self._last_served = None
        self.has_list_backlog = False
        self.has_projection_backlog = False
        self._recent = []
        self._rotation = 0
        self._grace_until = {}

    def resume_maintenance(self, internal_key):
        """Explicit operator recovery only; ordinary iterations never resume."""
        if not internal_key:
            raise TraceQueryServiceError('SIGNOZ_INGEST_INTERNAL_KEY is required for explicit recovery', 3011)
        seen = set()
        resumed = 0
        for target in discover_targets():
            identity = (target.client.endpoint, target.client.api_key)
            if identity in seen:
                continue
            seen.add(identity)
            result = target.client.post(PATH + '/maintenance/resume', payload={'space_id': target.space_id},
                                        headers={'X-Signoz-Ingest-Key': internal_key})
            if result.get('supported') is not True or result.get('resumed') is not True:
                raise TraceQueryServiceError('Projection maintenance could not resume', 3035)
            resumed += 1
        return resumed

    def _prepare_batch(self, target, remaining):
        """Return unused capacity only when this route made full progress."""
        from .list_preparation import process_prepared_list_batch

        limit = min(remaining, 25)
        try:
            result = process_prepared_list_batch(target.client, space_id=target.space_id,
                prices=target.prices, limit=limit, worker_id=self.worker_id)
        except (ProjectionDeferred, TraceQueryServiceError, requests.RequestException, ValueError) as exc:
            logger.warning('Trace list preparation will retry: space=%s error=%s',
                           target.space_id, type(exc).__name__)
            return 0
        if result['claimed'] != limit or result['published'] != limit or result['conflicts'] or result['failed']:
            return 0
        return remaining - limit

    def _prepare_lists(self, targets, budget, stopped):
        """Poll each route once, then spend the remaining slice on productive leases."""
        from .list_preparation import process_prepared_list_batch

        deadline = monotonic() + budget
        pending = deque(targets)
        initial = len(pending)
        while pending and (initial or monotonic() < deadline):
            if stopped is not None and stopped.is_set():
                return False
            target = pending.popleft()
            if initial:
                initial -= 1
            try:
                counts = process_prepared_list_batch(
                    target.client, space_id=target.space_id, prices=target.prices,
                    limit=min(self.limit, 100), worker_id=self.worker_id)
            except (ProjectionDeferred, TraceQueryServiceError, requests.RequestException, ValueError) as exc:
                logger.warning('Trace list preparation will retry: space=%s error=%s',
                               target.space_id, type(exc).__name__)
                continue
            # A lease conflict can return partial progress. Retrying it in this
            # slice would spin on the same revision and penalize other spaces.
            if (budget and counts['claimed'] and counts['published'] == counts['claimed']
                    and not counts['conflicts'] and not counts['failed']):
                pending.append(target)
        return bool(pending)

    def _project(self, target, limit, *, backfill):
        try:
            result = project_batch(target.client, space_id=target.space_id,
                                   prices=target.prices, limit=limit,
                                   after_trace_id=self.cursors.get(target.key, ''), backfill=backfill)
            self.cursors[target.key] = result['afterTraceId']
            return {'space_id': target.space_id, 'state': 'ready', **result}
        except (ProjectionDeferred, TraceQueryServiceError, requests.RequestException, ValueError) as exc:
            logger.warning('Projection maintenance will retry: space=%s error=%s',
                           target.space_id, type(exc).__name__)
            return {'space_id': target.space_id, 'state': 'retry', 'error': type(exc).__name__}

    def iteration(self, *, list_budget=0, stopped=None):
        close_old_connections()
        self._recent = []
        previous_grace, self._grace_until = self._grace_until, {}
        self._pending.clear()
        pending = deque()
        targets = discover_targets()
        active = {target.key for target in targets}
        self.cursors = {key: cursor for key, cursor in self.cursors.items() if key in active}
        # The continuous worker may negotiate large leases at the default limit.
        # Preserve per-route budgets for smaller --limit values and one-shot work.
        self.has_list_backlog = False
        if list_budget and self.limit >= 100:
            self.has_list_backlog = self._prepare_lists(targets, list_budget, stopped)
        else:
            for target in targets:
                if stopped is not None and stopped.is_set():
                    break
                remaining = self._prepare_batch(target, self.limit)
                if remaining:
                    pending.append((target, remaining))
        # Give regular projection a turn even under sustained interactive load.
        # Keep that turn small while readers are waiting for a prepared page.
        # A list can arrive just after an idle poll. Yield between native
        # source batches instead of blocking it behind a 500-row rebuild.
        projection_limit = self.limit
        if list_budget:
            projection_limit = min(self.limit, 25 if self.has_list_backlog else 100)
        self.has_projection_backlog = False
        results = []
        for target in targets:
            if stopped is not None and stopped.is_set():
                break
            result = self._project(target, projection_limit, backfill=True)
            results.append(result)
            if (list_budget and result.get('published', 0) > 0
                    and not result.get('conflicts') and not result.get('errors')):
                if result['afterTraceId']:
                    self.has_projection_backlog = True
                elif result.get('backfillComplete') and not result.get('deferred'):
                    self._recent.append((target, False))
            elif (list_budget and result.get('backfillComplete') and result.get('seen') == 0
                  and target.key in previous_grace and monotonic() < previous_grace[target.key]):
                # Discovery can fall between a late publication in the last
                # slice and the next write. Carry only one empty probe over.
                self._recent.append((target, True))
        self._pending = pending
        return results

    def wait_for_discovery(self, interval, stopped):
        """Recheck recently productive routes without repeating discovery or backfill."""
        if not self._recent or interval <= _FOLLOW_INTERVAL:
            self.wait_for_next_iteration(stopped, interval)
            return []
        deadline = monotonic() + interval
        pending = deque(self._recent)
        # Rotate the first route between discovery cycles when a short time
        # slice or many active spaces prevent a complete follow-up round.
        pending.rotate(-self._rotation)
        self._rotation = (self._rotation + 1) % len(pending)
        updates = []
        remaining = _FOLLOW_BATCHES
        for _ in range(_FOLLOW_ROUNDS):
            delay = _FOLLOW_GRACE if any(empty for _, empty in pending) else _FOLLOW_INTERVAL
            if not pending or not remaining or monotonic() + delay >= deadline:
                break
            if stopped.wait(delay):
                return updates
            for _ in range(min(len(pending), remaining)):
                if stopped.is_set() or monotonic() >= deadline:
                    return updates
                target, was_empty = pending.popleft()
                self._grace_until.pop(target.key, None)
                result = self._project(target, min(self.limit, 25), backfill=False)
                remaining -= 1
                if result.get('seen') or result['state'] == 'retry':
                    updates.append(result)
                if (result['state'] == 'retry' or result.get('conflicts')
                        or result.get('errors') or result.get('deferred')):
                    continue
                if result.get('published'):
                    # A full page returns immediately to normal discovery.
                    # Give interactive leases and all other routes their turn.
                    if result['afterTraceId']:
                        return updates
                    self._grace_until[target.key] = monotonic() + _FOLLOW_INTERVAL + _FOLLOW_GRACE
                    pending.append((target, False))
                elif not was_empty and not result.get('seen'):
                    # A single empty probe may have landed between two writes.
                    pending.append((target, True))
        # The probes use the original idle interval, never extend it.
        if not stopped.is_set():
            stopped.wait(max(0, deadline - monotonic()))
        return updates

    def wait_for_next_iteration(self, stopped, interval):
        """Use the existing discovery interval for bounded, round-robin list work."""
        deadline = monotonic() + interval
        pending, self._pending = self._pending, deque()
        # Even if only one extra batch fits, rotate the first route next time.
        for index, (target, _) in enumerate(pending):
            if target.key == self._last_served:
                pending.rotate(-index - 1)
                break
        while pending and not stopped.is_set() and monotonic() < deadline:
            target, remaining = pending.popleft()
            self._last_served = target.key
            remaining = self._prepare_batch(target, remaining)
            if remaining:
                pending.append((target, remaining))
        delay = deadline - monotonic()
        if delay > 0 and not stopped.is_set():
            stopped.wait(delay)
