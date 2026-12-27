import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from uuid import uuid4

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.core.models import Agent
from apps.core.models.observation import PilotHttpReceipt, PilotUpgradeReceipt
from apps.core.views.langfuse_ingest import _PILOT_APP_ALIASES, _PILOT_SHARED_PROJECTS
from apps.core.views.pilot_ingest import _json, _uid


@dataclass
class Original:
    legacy: PilotUpgradeReceipt
    digest: str
    outcome: str | None
    retain: bool
    line: int
    http: dict | None


def verify_record(item, number, groups, seen):
    agent = Agent.objects.select_related('space', 'agent_type').get(uuid=item['agent'])
    entry = item['entry']
    kind = item['kind']
    if kind not in ('topic', 'event'):
        raise ValueError('expected kind topic or event')
    topic = kind == 'topic'
    event_id = entry.get('event.id')
    seed = [str(agent.uuid), kind, _json(entry) if topic else event_id]
    key = hashlib.sha256(_json(seed).encode()).hexdigest()
    legacy = PilotUpgradeReceipt.objects.select_for_update().filter(pk=key, disposition='pending').first()
    if not legacy or key in seen:
        raise ValueError('Unmatched or repeated Pilot input')
    seen.add(key)
    route = agent.agent_type.config_guide['pilot']['agent_id']
    explicit = entry.get('gen_ai.agent.type') or entry.get('agent.type')
    app = _PILOT_APP_ALIASES.get(explicit, explicit) or (route if topic else None)
    if not app or app != item['app'] or (app != route and _PILOT_SHARED_PROJECTS.get(app) != route):
        raise ValueError('Wrong Pilot application')
    settled = legacy.state == 'settled'
    http = item.get('existing_http')
    if 'existing_http' in item and not isinstance(http, dict):
        raise ValueError('Invalid existing_http decision')
    if not isinstance(event_id, str) or not event_id.strip() or len(event_id) > 255:
        allowed = ('retire-settled',) if settled else ('verified-delivered', 'verified-missing')
        if http is not None or 'retain' in item or item.get('disposition') not in allowed:
            raise ValueError('Unrepresentable identity; require ' + ' or '.join(allowed))
        legacy.disposition = item['disposition']
    else:
        if 'disposition' in item and item['disposition'] not in ('verified-delivered', 'verified-missing'):
            raise ValueError('Invalid identified event disposition')
        if 'retain' in item and item['retain'] is not True:
            raise ValueError('Use retain: true only on the selected original')
        project = (str(agent.space.uuid), str(agent.uuid))
        uid = _uid(project, app, entry)
        if not topic:
            entry.pop('observed_time_unix_nano', None)
        canonical = json.dumps([topic, entry], sort_keys=True, separators=(',', ':'), allow_nan=False)
        digest = hashlib.sha256(canonical.encode()).hexdigest()
        groups[uid].append(Original(legacy, digest, item.get('disposition'), 'retain' in item, number, http))
        return
    legacy.save(update_fields=['disposition'])


def resolve_http(row, originals, lines):
    if row.attempt or row.partial_unknown:
        if row.attempt and row.lease_until and row.lease_until <= timezone.now():
            raise CommandError(f'Lines {lines}: verify expired HTTP attempt before reconciliation: '
                               f'uid={row.uid} attempt={row.attempt}')
        raise CommandError(f'Lines {lines}: reconcile unresolved HTTP receipt first')
    if row.lease_until is not None and row.lease_until <= timezone.now() and not (
            row.delivered or row.permanently_rejected):
        state = 'retryable'
    elif row.lease_until is None and row.delivered != row.permanently_rejected:
        state = 'delivered' if row.delivered else 'rejected'
    else:
        raise CommandError(f'Lines {lines}: active lease or invalid HTTP receipt state')
    expected = {'digest': row.digest, 'state': state}
    decisions = [record.http for record in originals if record.http is not None]
    selected = [record for record in originals if record.retain]
    if (len(decisions) != 1 or decisions[0] not in [dict(expected, retain=role) for role in ('http', 'legacy')]
            or not all(record.outcome for record in originals)):
        raise CommandError(f'Lines {lines}: conflicting existing HTTP receipt {row.digest} ({state}); '
                           'verify each original and supply one existing_http decision')
    decision = decisions[0]
    keep_http = decision['retain'] == 'http'
    if len(selected) != int(not keep_http):
        raise CommandError(f'Lines {lines}: retain exactly one side')
    if keep_http:
        if state == 'retryable':
            if any(record.outcome != 'verified-missing' for record in originals):
                raise CommandError(f'Lines {lines}: retain retryable HTTP receipt only when every legacy original '
                                   'is verified missing')
        if row.permanently_rejected and any(record.digest == row.digest and record.outcome == 'verified-delivered'
                                            for record in originals):
            raise CommandError(f'Lines {lines}: cannot reject verified delivered content')
    else:
        chosen = selected[0]
        if chosen.outcome != 'verified-delivered':
            raise CommandError(f'Lines {lines}: retain verified-delivered legacy content only')
        if row.digest != chosen.digest or not row.delivered:
            if row.evidence_pending:
                raise CommandError(f'Lines {lines}: pending evidence; retain the HTTP receipt and replay it after import')
            row.digest = chosen.digest
            row.delivered = True
            row.permanently_rejected = False
            row.lease_until = None
            row.save(update_fields=['digest', 'delivered', 'permanently_rejected', 'lease_until'])
    for record in originals:
        record.legacy.disposition = ('retained-' if record.retain else 'excluded-') + record.outcome
        record.legacy.http_decision = json.dumps(dict(decision, uid=row.uid, legacy_digest=record.digest))
        record.legacy.save(update_fields=['disposition', 'http_decision'])


def import_group(uid, originals):
    lines = ', '.join(str(record.line) for record in originals)
    receipts = PilotHttpReceipt.objects.select_for_update()
    row = receipts.filter(pk=uid).first()
    if any(record.http is not None for record in originals):
        if not row:
            raise CommandError(f'Lines {lines}: missing existing HTTP receipt')
        return resolve_http(row, originals, lines)
    different = len({record.digest for record in originals}) > 1
    settled = all(record.legacy.state == 'settled' for record in originals)
    selected = [record for record in originals if record.retain]
    explicit = any(record.outcome for record in originals) or bool(selected)
    if different or (len(originals) > 1 and not settled) or explicit:
        if len(originals) == 1 or not all(record.outcome for record in originals):
            raise CommandError(f'Lines {lines}: verify each conflicting original; no overrides on singletons')
        if len(selected) != int(different):
            raise CommandError(f'Lines {lines}: retain exactly one original only for different content')
        settled = any(record.outcome == 'verified-delivered' and record.digest == (selected or originals)[0].digest
                      for record in originals)
    digest = (selected or originals)[0].digest
    if row is None:
        PilotHttpReceipt.objects.create(uid=uid, digest=digest, delivered=settled,
                                        partial_unknown=not settled, attempt=None if settled else uuid4())
    elif row.digest != digest or row.delivered != settled or row.partial_unknown == settled:
        return resolve_http(row, originals, lines)
    for record in originals:
        role = ('retained-' if record.retain else 'excluded-') if different else ''
        record.legacy.disposition = role + (record.outcome or 'imported')
        record.legacy.save(update_fields=['disposition'])


class Command(BaseCommand):
    help = 'Verify original Pilot JSONL exports against the frozen upgrade snapshot.'

    def add_arguments(self, parser):
        parser.add_argument('manifest')

    @transaction.atomic
    def handle(self, *args, **options):
        groups = defaultdict(list)
        seen = set()
        with open(options['manifest'], encoding='utf-8') as source:
            for number, line in enumerate(source, 1):
                try:
                    verify_record(json.loads(line), number, groups, seen)
                except (ValueError, TypeError, KeyError, AttributeError, Agent.DoesNotExist) as error:
                    raise CommandError(f'Line {number}: {error}') from error
        for uid, originals in groups.items():
            import_group(uid, originals)
        if PilotUpgradeReceipt.objects.filter(disposition='pending').exists():
            raise CommandError('Incomplete Pilot snapshot import')
