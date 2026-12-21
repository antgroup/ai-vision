import hashlib
import json
from uuid import uuid4

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.core.models import Agent
from apps.core.models.observation import PilotHttpReceipt, PilotUpgradeReceipt
from apps.core.views.langfuse_ingest import _PILOT_APP_ALIASES, _PILOT_SHARED_PROJECTS
from apps.core.views.pilot_ingest import _json, _uid


def import_record(item):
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
    if not legacy:
        raise ValueError('Unmatched or repeated Pilot input')
    route = agent.agent_type.config_guide['pilot']['agent_id']
    explicit = entry.get('gen_ai.agent.type') or entry.get('agent.type')
    app = _PILOT_APP_ALIASES.get(explicit, explicit) or (route if topic else None)
    if not app or app != item['app'] or (app != route and _PILOT_SHARED_PROJECTS.get(app) != route):
        raise ValueError('Wrong Pilot application')
    settled = legacy.state == 'settled'
    if not isinstance(event_id, str) or not event_id.strip() or len(event_id) > 255:
        allowed = ('retire-settled',) if settled else ('verified-delivered', 'verified-missing')
        if item.get('disposition') not in allowed:
            raise ValueError('Unrepresentable identity; require ' + ' or '.join(allowed))
        legacy.disposition = item['disposition']
    else:
        if 'disposition' in item:
            raise ValueError('Cannot retire an identified event')
        project = (str(agent.space.uuid), str(agent.uuid))
        uid = _uid(project, app, entry)
        if not topic:
            entry.pop('observed_time_unix_nano', None)
        canonical = json.dumps([topic, entry], sort_keys=True, separators=(',', ':'), allow_nan=False)
        digest = hashlib.sha256(canonical.encode()).hexdigest()
        row, created = PilotHttpReceipt.objects.get_or_create(uid=uid, defaults={
            'digest': digest, 'delivered': settled, 'partial_unknown': not settled,
            'attempt': None if settled else uuid4(),
        })
        if not created and (row.digest != digest or row.delivered != settled or row.partial_unknown == settled):
            raise ValueError('Conflicting Pilot receipt')
        legacy.disposition = 'imported'
    legacy.save(update_fields=['disposition'])


class Command(BaseCommand):
    help = 'Verify original Pilot JSONL exports against the frozen upgrade snapshot.'

    def add_arguments(self, parser):
        parser.add_argument('manifest')

    @transaction.atomic
    def handle(self, *args, **options):
        with open(options['manifest'], encoding='utf-8') as source:
            for number, line in enumerate(source, 1):
                try:
                    import_record(json.loads(line))
                except (ValueError, TypeError, KeyError, AttributeError, Agent.DoesNotExist) as error:
                    raise CommandError(f'Line {number}: {error}') from error
        if PilotUpgradeReceipt.objects.filter(disposition='pending').exists():
            raise CommandError('Incomplete Pilot snapshot import')
