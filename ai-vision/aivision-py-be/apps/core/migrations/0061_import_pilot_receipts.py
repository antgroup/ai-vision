import hashlib
import json
import os
import uuid

from django.db import migrations


def encode(value, *, canonical=False):
    return json.dumps(value, sort_keys=canonical, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def import_receipts(apps, schema_editor):
    alias = schema_editor.connection.alias
    pending = apps.get_model('core', 'PilotUpgradeReceipt').objects.using(alias)
    if not pending.exists():
        return
    path = os.environ.get('PILOT_UPGRADE_JSONL')
    if not path:
        raise RuntimeError('Set PILOT_UPGRADE_JSONL before restarting Pilot; see loongsuite-pilot.md')
    agents = apps.get_model('core', 'Agent').objects.using(alias)
    receipts = apps.get_model('core', 'PilotHttpReceipt').objects.using(alias)
    with open(path, encoding='utf-8') as source:
        for number, line in enumerate(source, 1):
            item = json.loads(line)
            agent = agents.select_related('space', 'agent_type').get(uuid=item['agent'])
            app = item['app']
            route = agent.agent_type.config_guide['pilot']['agent_id']
            if app != route and (app, route) != ('antigravity-cli', 'antigravity'):
                raise RuntimeError(f'Wrong Pilot application on line {number}')
            entry = item['entry']
            topic = 'topic' in entry
            event_id = entry['event.id']
            if not isinstance(event_id, str) or not event_id.strip() or len(event_id) > 255:
                raise RuntimeError(f'Invalid Pilot identity on line {number}')
            key = digest(encode([str(agent.uuid), 'topic' if topic else 'event',
                                 encode(entry) if topic else event_id]))
            legacy = pending.filter(pk=key).first()
            if legacy is None:
                raise RuntimeError(f'Unmatched or repeated Pilot input on line {number}')
            uid = digest(encode([str(agent.space.uuid), str(agent.uuid), app, event_id]))
            if not topic:
                entry.pop('observed_time_unix_nano', None)
            content = digest(encode([topic, entry], canonical=True))
            settled = legacy.state == 'settled'
            receipt, created = receipts.get_or_create(uid=uid, defaults={
                'digest': content, 'delivered': settled, 'partial_unknown': not settled,
                'attempt': None if settled else uuid.uuid4(),
            })
            if not created and (receipt.digest != content or receipt.delivered != settled
                                or receipt.partial_unknown == settled):
                raise RuntimeError(f'Conflicting Pilot receipt on line {number}')
            legacy.delete(using=alias)
    if pending.exists():
        raise RuntimeError('Incomplete PILOT_UPGRADE_JSONL; keep workers stopped')


class Migration(migrations.Migration):
    dependencies = [('core', '0060_pilot_legacy_bridge')]
    operations = [migrations.RunPython(import_receipts, migrations.RunPython.noop, atomic=True)]
