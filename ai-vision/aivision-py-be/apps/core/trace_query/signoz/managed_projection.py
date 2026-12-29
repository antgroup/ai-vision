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
import os
from time import monotonic
import uuid

import requests
from apps.core.services.model_pricing import get_space_model_prices
from django.conf import settings
from django.db import close_old_connections

from ..types import BaseTraceQuery, TraceQueryServiceError
from .provider import SignozTraceProvider
from .read_model import PATH, projection_context
from .read_model_projection import ProjectionDeferred, project_batch

logger = logging.getLogger(__name__)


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


def _env_int(name, default, *, minimum=1, maximum=8):
    try:
        value = int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(value, maximum))


class ManagedProjector:
    def __init__(self, *, limit=500, min_workers=None, max_workers=None, scale_up_threshold=None):
        self.limit = limit
        self.min_workers = min_workers if min_workers is not None else _env_int('AIVISION_PROJECTION_MIN_WORKERS', 1, minimum=1, maximum=8)
        self.max_workers = max(self.min_workers, max_workers if max_workers is not None else _env_int('AIVISION_PROJECTION_MAX_WORKERS', 4, minimum=1, maximum=8))
        self.scale_up_threshold = scale_up_threshold if scale_up_threshold is not None else _env_int('AIVISION_PROJECTION_SCALE_UP_THRESHOLD', 25, minimum=1, maximum=500)
        self.current_workers = self.min_workers
        self._has_backlog = False
        self.cursors = {}
        self._pending_pages = {}
        self.worker_id = uuid.uuid4().hex
        self._pending = deque()
        self._last_served = None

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

    def iteration(self):
        # Never continue a previous route after a failed discovery or refresh.
        self._pending.clear()
        close_old_connections()
        targets = discover_targets()
        active = {target.key for target in targets}
        self.cursors = {key: cursor for key, cursor in self.cursors.items() if key in active}
        self._pending_pages = {key: state for key, state in self._pending_pages.items() if key in active}
        pending = deque()
        # Give every route one list batch before any optional supplements.
        for target in targets:
            remaining = self._prepare_batch(target, self.limit)
            if remaining:
                pending.append((target, remaining))
        results = []
        backlog_detected = False
        for target in targets:
            cursor, attempts = self._pending_pages.get(target.key, ('', 0))
            prefer_pending = attempts < _MAX_PENDING_ATTEMPTS
            # Count failed attempts too, so a failing page cannot starve repair.
            self._pending_pages[target.key] = (cursor, attempts + 1 if prefer_pending else 0)
            try:
                result = project_batch(target.client, space_id=target.space_id,
                                       prices=target.prices, limit=self.limit,
                                       after_trace_id=self.cursors.get(target.key, ''), backfill=True,
                                       workers=self.current_workers)
                self.cursors[target.key] = result['afterTraceId']
                if result.get('afterTraceId') or result.get('seen', 0) >= self.scale_up_threshold:
                    backlog_detected = True
                results.append({'space_id': target.space_id, 'state': 'ready', 'workers': self.current_workers, **result})
            except (ProjectionDeferred, TraceQueryServiceError, requests.RequestException, ValueError) as exc:
                results.append({'space_id': target.space_id, 'state': 'retry', 'error': type(exc).__name__})
                logger.warning('Projection maintenance will retry: space=%s error=%s',
                               target.space_id, type(exc).__name__)
        self._has_backlog = backlog_detected
        if backlog_detected:
            self.current_workers = min(self.max_workers, self.current_workers + 1)
        elif self.current_workers > self.min_workers:
            self.current_workers = max(self.min_workers, self.current_workers - 1)
        self._pending = pending
        return results

    def wait_for_next_iteration(self, stopped, interval):
        """Use the existing discovery interval for bounded, round-robin list work."""
        effective_interval = min(interval, 0.1) if self._has_backlog else interval
        deadline = monotonic() + effective_interval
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
