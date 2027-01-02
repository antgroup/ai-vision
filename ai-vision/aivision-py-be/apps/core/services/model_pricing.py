"""Conservative USD/text-token estimates from a public catalog and Space rules.

A models.dev v1 projection is not a provider invoice: some upstream conditions
are absent from that endpoint. Explicit unsupported conditions are never priced.
"""
from __future__ import annotations

import hashlib
import json
import re
import stat
import zipfile
import zlib
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
from functools import cache
from io import BytesIO
from pathlib import Path

import requests as http_requests
import yaml
from django.conf import settings
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.core.models import Space, Agent
from apps.core.trace_query.routing import resolve_signoz_runtime_config
from apps.core.trace_query.semantics.usage import pricing_identity
from apps.core.trace_query.types import BaseTraceQuery, TraceQueryServiceError
from apps.core.models.model_pricing import ModelPricingCatalogSnapshot, ModelPricingCatalogState, ModelPricingRule
from apps.core.services.tariffs import TariffError, normalize_supplier_defaults, normalize_tariff
from apps.core.services.official_model_pricing import CATALOG_PRICE_PRIORITY
from apps.core.services.publisher_subscription_prices import subscription_price_supplements

CATALOG_URL = 'https://models.dev/api.json'
REPOSITORY_URL = 'https://github.com/anomalyco/models.dev'
REPOSITORY_ARCHIVE_URL = 'https://codeload.github.com/anomalyco/models.dev/tar.gz/'
MAX_CATALOG_BYTES = 20 * 1024 * 1024
BUNDLED_CATALOG_PATH = Path(__file__).resolve().parents[1] / 'data' / 'models-dev-api.zip'
# Repository prices can contain 19-place cache rates. Preserve their decimal
# text exactly rather than rounding a whole import to a binary float.
MAX_RATE_DECIMAL_PLACES = 24
RATE_KEYS = ('input', 'output', 'cacheReadInput', 'cacheWriteInput', 'reasoning')
V1_RATES = {'input': 'input', 'output': 'output', 'cache_read': 'cacheReadInput', 'cache_write': 'cacheWriteInput', 'reasoning': 'reasoning'}
PRIORITY = {'subscription': 500, 'manual': 400, 'alias': 300, 'catalog': CATALOG_PRICE_PRIORITY, 'reference': 100}
WARNINGS = [
    'Canonical text-token estimates use USD; subscription equivalents and display conversions are separate from provider invoices.',
    'models.dev v1 may omit context tiers, service/region multipliers and cache-write TTL conditions; verify provider tariffs.',
    'Catalog retrieval time is not a historical effective price. Automatic matches use current-catalog valuation.',
    'Repository imports retain rich conditions; unsupported token units, cache TTLs and conditional tariffs remain unknown.',
]


class PricingError(ValueError):
    pass


class PricingValidationError(PricingError):
    """An expected validation failure with an authored public message."""

    def __init__(self, public_message: str):
        super().__init__(public_message)
        self.public_message = public_message


class PricingRuleConflict(PricingValidationError):
    """An active rule already occupies the requested effective time."""


def _identity(value, name, maximum):
    if (not isinstance(value, str) or not value.strip() or len(value.strip()) > maximum
            or any(ord(c) < 32 or 0xd800 <= ord(c) <= 0xdfff for c in value)):
        raise PricingValidationError(f'Invalid {name}')
    return value.strip()


def _rate(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise PricingValidationError(
            'Prices must be finite non-negative decimal numbers'
        )
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise PricingValidationError(
            'Prices must be finite non-negative decimal numbers'
        ) from exc
    if not result.is_finite() or result < 0 or result > Decimal('1000000000') or result.as_tuple().exponent < -MAX_RATE_DECIMAL_PLACES:
        raise PricingValidationError(
            f'Prices must be finite non-negative decimal numbers with at most {MAX_RATE_DECIMAL_PLACES} decimal places'
        )
    return format(result, 'f')


def _normalize_cost(cost):
    rates = {key: None for key in RATE_KEYS}
    reasons = []
    if cost is None:
        return rates, ['missing_prices']
    if not isinstance(cost, dict):
        raise PricingError('Invalid catalog cost object')
    if 'text' in cost:
        # Accept only the unconditional scalar subset of rich schema v2.
        unknown = sorted(set(cost) - {'text'})
        if unknown:
            reasons.append('unsupported_cost_fields: ' + ', '.join(unknown))
        text = cost['text']
        if not isinstance(text, dict):
            raise PricingError('Invalid catalog text cost')
        if set(text) - {'input', 'output'}:
            reasons.append('unsupported_text_cost_fields')
        for direction in ('input', 'output'):
            part = text.get(direction)
            if part is None:
                continue
            if not isinstance(part, dict):
                raise PricingError('Invalid rich catalog rate')
            rates[direction] = _rate(part.get('price'))
            if part.get('unit', 'token') != 'token':
                reasons.append('unsupported_' + direction + '_unit')
            allowed = {'price', 'unit', 'cache'} if direction == 'input' else {'price', 'unit', 'reasoning'}
            if set(part) - allowed:
                reasons.append('unsupported_' + direction + '_conditions: ' + ', '.join(sorted(set(part) - allowed)))
            if direction == 'output':
                rates['reasoning'] = _rate(part.get('reasoning'))
            elif part.get('cache') is not None:
                cache = part['cache']
                if not isinstance(cache, dict):
                    raise PricingError('Invalid catalog cache price')
                if set(cache) - {'read', 'write'}:
                    reasons.append('unsupported_cache_conditions')
                rates['cacheReadInput'] = _rate(cache.get('read'))
                write = cache.get('write')
                if isinstance(write, dict):
                    reasons.append('unsupported_cache_write_ttl')
                    for value in write.values():
                        _rate(value)
                else:
                    rates['cacheWriteInput'] = _rate(write)
    else:
        for source, target in V1_RATES.items():
            rates[target] = _rate(cost.get(source))
        unknown = sorted(set(cost) - set(V1_RATES))
        if unknown:
            reasons.append('unsupported_cost_fields: ' + ', '.join(unknown))
    if rates['input'] is None or rates['output'] is None:
        reasons.append('missing_input_or_output_price')
    return rates, reasons


def normalize_catalog(payload):
    if not isinstance(payload, dict) or not payload:
        raise PricingError('Catalog must be a non-empty provider map')
    rows = []
    for provider_key, provider in payload.items():
        provider_id = _identity(provider_key, 'catalog provider', 128)
        if not isinstance(provider, dict) or not isinstance(provider.get('models'), dict):
            raise PricingError('Invalid catalog provider models')
        for model_key, model in provider['models'].items():
            model_id = _identity(model_key, 'catalog model', 256)
            if not isinstance(model, dict):
                raise PricingError('Invalid catalog model')
            rates, reasons = _normalize_cost(model.get('cost'))
            experimental = model.get('experimental', {})
            if not isinstance(experimental, dict) or not isinstance(experimental.get('modes', {}), dict):
                raise PricingError('Invalid catalog mode definitions')
            modes = experimental.get('modes', {})
            if any(not isinstance(mode, dict) for mode in modes.values()):
                raise PricingError('Invalid catalog mode definition')
            if any('cost' in mode for mode in modes.values()):
                reasons.append('unsupported_mode_pricing')
            rows.append({'provider': provider_id, 'model': model_id,
                         'name': str(model.get('name') or model_id)[:256],
                         'canonicalModelId': str(model.get('canonical_model_id') or model.get('canonicalModelId') or model_id)[:512],
                         'rates': rates, 'supported': not reasons, 'unsupportedReasons': reasons})
            if len(rows) > 100000:
                raise PricingError('Catalog model limit exceeded')
    if not rows:
        raise PricingError('Catalog contains no models')
    return sorted(rows, key=lambda row: (row['provider'], row['model']))


@transaction.atomic
def store_catalog(payload, *, provenance=None, if_missing=False):
    rows = normalize_catalog(payload)
    metadata = {'sourceType': 'api', 'sourceUrl': CATALOG_URL, 'sourceRevision': ''}
    if provenance is not None:
        if not isinstance(provenance, dict) or set(provenance) - set(metadata):
            raise PricingError('Invalid catalog provenance')
        metadata.update(provenance)
    kind, revision, url = metadata['sourceType'], metadata['sourceRevision'], metadata['sourceUrl']
    if kind not in {'api', 'repository', 'local_repository', 'file', 'bundled'}:
        raise PricingError('Invalid catalog source')
    if not isinstance(revision, str) or len(revision) > 80:
        raise PricingError('Invalid catalog source revision')
    if kind == 'repository' and (not re.fullmatch(r'[0-9a-f]{40}', revision) or url != f'{REPOSITORY_URL}/tree/{revision}'):
        raise PricingError('Invalid repository provenance')
    if kind in {'local_repository', 'file', 'bundled'}:
        if (kind == 'bundled' or revision) and not re.fullmatch(r'sha256:[0-9a-f]{64}', revision):
            raise PricingError('Invalid local content revision')
        metadata['sourceUrl'] = None
    elif kind == 'api' and (url != CATALOG_URL or revision):
        raise PricingError('Invalid API provenance')
    # Derived eligibility can change when the parser learns a new tariff
    # condition. Include normalized rows so an unchanged upstream commit never
    # revives a snapshot built with older, less conservative interpretation.
    digest_builder = hashlib.sha256(b'pricing-catalog-v2\0')
    for material in (payload, metadata, rows):
        digest_builder.update(json.dumps(material, sort_keys=True, separators=(',', ':'), allow_nan=False).encode())
        digest_builder.update(b'\0')
    digest = digest_builder.hexdigest()
    state, _ = ModelPricingCatalogState.objects.select_for_update().get_or_create(key='models.dev')
    # Startup may have overlapped a successful manual or offline import.
    if if_missing and state.snapshot_id:
        return None
    snapshot, _ = ModelPricingCatalogSnapshot.objects.get_or_create(snapshot_id=digest, defaults={
        'models': rows, 'source_type': kind, 'source_url': metadata['sourceUrl'] or '', 'source_revision': revision,
    })
    state.snapshot = snapshot
    state.fetched_at = state.last_attempt_at = timezone.now()
    state.last_error = ''
    state.save()
    return snapshot


def parse_catalog_json(body):
    """Decode both network and offline catalog numbers without float rounding."""
    def reject_constant(_):
        raise ValueError

    try:
        payload = json.loads(body.decode('utf-8'), parse_float=Decimal, parse_constant=reject_constant)
        # JSONField and snapshot hashes receive decimal strings, never floats.
        return json.loads(json.dumps(payload, default=str))
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise PricingError('Catalog response is not valid JSON') from exc


def _download_catalog(url):
    response = None
    try:
        response = http_requests.get(url, timeout=(5, 20), allow_redirects=False, stream=True, headers={
            'Accept': 'application/json' if url == CATALOG_URL else 'application/gzip',
            'User-Agent': 'AI-Vision-model-pricing',
        })
        if response.status_code != 200:
            raise PricingError(f'Catalog fetch failed (HTTP {response.status_code})')
        declared = response.headers.get('Content-Length')
        if declared and (not str(declared).isdigit() or int(declared) > MAX_CATALOG_BYTES):
            raise PricingError('Catalog exceeds the size limit')
        body = bytearray()
        for chunk in response.iter_content(chunk_size=65536):
            body.extend(chunk)
            if len(body) > MAX_CATALOG_BYTES:
                raise PricingError('Catalog exceeds the size limit')
        return bytes(body)
    except http_requests.RequestException as exc:
        raise PricingError('Catalog request failed; retry later') from exc
    finally:
        if response is not None:
            response.close()


def validate_sync_options(source='auto', revision=None):
    if not isinstance(source, str) or source not in {'auto', 'api', 'repository'}:
        raise PricingValidationError('Catalog source must be auto, api or repository')
    if revision is not None and (source == 'api' or not isinstance(revision, str) or not re.fullmatch(r'[0-9a-f]{40}', revision)):
        raise PricingValidationError(
            'A repository revision must be a full lowercase commit SHA'
        )


@transaction.atomic
def _record_sync_failure(message, *, if_missing):
    state, _ = ModelPricingCatalogState.objects.select_for_update().get_or_create(key='models.dev')
    if if_missing and state.snapshot_id:
        return False
    state.last_attempt_at = timezone.now()
    state.last_error = message[:256]
    state.save(update_fields=['last_attempt_at', 'last_error'])
    return True


def sync_catalog(*, source='auto', revision=None, if_missing=False):
    validate_sync_options(source, revision)
    if if_missing and _catalog_exists():
        return None
    failures = []
    if source in {'auto', 'api'} and revision is None:
        try:
            return store_catalog(parse_catalog_json(_download_catalog(CATALOG_URL)), if_missing=if_missing)
        except PricingError as exc:
            failures.append(f'API: {exc}')
    if source in {'auto', 'repository'}:
        from .model_pricing_repository import catalog_from_archive, RepositoryCatalogError
        try:
            archive = _download_catalog(REPOSITORY_ARCHIVE_URL + (revision or 'refs/heads/dev'))
            payload, provenance = catalog_from_archive(archive, expected_revision=revision)
            return store_catalog(payload, provenance=provenance, if_missing=if_missing)
        except (PricingError, RepositoryCatalogError) as exc:
            failures.append(f'Repository: {exc}')
    message = '; '.join(failures) or 'Catalog synchronization failed'
    if _record_sync_failure(message, if_missing=if_missing):
        raise PricingError(message)
    return None


def _catalog_exists():
    return ModelPricingCatalogState.objects.filter(key='models.dev', snapshot__isnull=False).exists()


def import_bundled_catalog(*, if_missing=False):
    if if_missing and _catalog_exists():
        return None
    try:
        try:
            with BUNDLED_CATALOG_PATH.open('rb') as bundle:
                compressed = bundle.read(MAX_CATALOG_BYTES + 1)
            if len(compressed) > MAX_CATALOG_BYTES:
                raise PricingError('Bundled catalog exceeds the compressed size limit')
            with zipfile.ZipFile(BytesIO(compressed)) as archive:
                members = archive.infolist()
                if len(members) != 1:
                    raise PricingError('Bundled catalog must contain one api.json file')
                member = members[0]
                file_type = stat.S_IFMT(member.external_attr >> 16)
                if (member.orig_filename != 'api.json' or member.is_dir()
                        or file_type not in (0, stat.S_IFREG)):
                    raise PricingError('Bundled catalog must contain one api.json file')
                if member.file_size > MAX_CATALOG_BYTES:
                    raise PricingError('Bundled catalog exceeds the decoded size limit')
                with archive.open(member) as payload:
                    body = payload.read(MAX_CATALOG_BYTES + 1)
            if len(body) > MAX_CATALOG_BYTES:
                raise PricingError('Bundled catalog exceeds the decoded size limit')
        except (OSError, EOFError, RuntimeError, zipfile.BadZipFile, zlib.error) as exc:
            raise PricingError('Bundled models.dev catalog is unavailable or invalid') from exc
        return store_catalog(parse_catalog_json(body), provenance={
            'sourceType': 'bundled', 'sourceUrl': None,
            'sourceRevision': 'sha256:' + hashlib.sha256(body).hexdigest(),
        }, if_missing=if_missing)
    except PricingError as exc:
        if _record_sync_failure(str(exc), if_missing=if_missing):
            raise
        return None


def import_repository(path):
    from .model_pricing_repository import catalog_from_directory, RepositoryCatalogError
    try:
        payload, provenance = catalog_from_directory(path)
        return store_catalog(payload, provenance=provenance)
    except RepositoryCatalogError as exc:
        raise PricingError(str(exc)) from exc


def catalog_status():
    state = ModelPricingCatalogState.objects.select_related('snapshot').filter(key='models.dev').first()
    snapshot = state.snapshot if state else None
    return {'snapshotId': snapshot.snapshot_id if snapshot else None,
            'fetchedAt': state.fetched_at.isoformat() if state and state.fetched_at else None,
            'modelCount': len(snapshot.models) if snapshot else 0,
            'status': 'error' if state and state.last_error else ('ready' if snapshot else 'empty'),
            'lastError': state.last_error if state else None, 'scope': 'global', 'warnings': list(WARNINGS),
            'sourceType': snapshot.source_type if snapshot else None,
            'sourceUrl': snapshot.source_url or None if snapshot else None,
            'sourceRevision': snapshot.source_revision or None if snapshot else None}


def _current_snapshot():
    state = ModelPricingCatalogState.objects.select_related('snapshot').filter(key='models.dev').first()
    return state.snapshot if state else None


def search_catalog(*, provider='', model='', q='', reference=False):
    snapshot = _current_snapshot()
    if not snapshot:
        return []
    provider, model, q = provider.strip(), model.strip(), q.strip().casefold()
    matches = []
    for row in snapshot.models:
        same_provider = row['provider'].casefold() == provider.casefold()
        if provider and not same_provider and not reference:
            continue
        if q and q not in (row['provider'] + ' ' + row['model'] + ' ' + row['name']).casefold():
            continue
        exact = row['model'] == model
        score = (100 if exact else round(SequenceMatcher(None, model.casefold(), row['model'].casefold()).ratio() * 80)) if model else 0
        reasons = (['provider_match'] if same_provider else ['reference_only']) + (['exact_model'] if exact else ['candidate_requires_confirmation'])
        matches.append({**row, 'score': score, 'reasons': reasons, 'catalogSnapshot': snapshot.snapshot_id})
    return sorted(matches, key=lambda row: (-row['score'], row['provider'], row['model']))[:100]


def serialize_rule(rule):
    return {'uuid': rule.uuid, 'provider': rule.provider, 'model': rule.model, 'kind': rule.kind,
            'rates': {key: value for key, value in rule.rates.items() if key != 'tariff'},
            **({'tariff': rule.rates['tariff']} if 'tariff' in rule.rates else {}),
            'estimateListPrice': rule.estimate_list_price,
            'effectiveFrom': rule.effective_from.isoformat(), 'version': rule.uuid,
            'catalogProvider': rule.catalog_provider or None, 'catalogModel': rule.catalog_model or None,
            'catalogSnapshot': rule.catalog_snapshot or None, 'active': rule.gmt_deleted is None,
            'createdAt': rule.gmt_create.isoformat()}


def _lock_pricing_space(space, user):
    from apps.core.permissions.constants import MODEL_PRICING_MANAGE
    from apps.core.permissions.space import require_space_permission
    space = Space.objects.select_for_update().get(pk=space.pk)
    require_space_permission(user=user, space_id=space.uuid, permission=MODEL_PRICING_MANAGE, lock=True)
    return space


@transaction.atomic
def create_rule(*, space, user, data):
    return _create_locked_rule(space=_lock_pricing_space(space, user), user=user, data=data,
                               get_snapshot=_current_snapshot)


def _create_locked_rule(*, space, user, data, get_snapshot, defer_insert=False):
    if not isinstance(data, dict):
        raise PricingValidationError('Rule must be an object')
    allowed = {'provider', 'model', 'kind', 'rates', 'effectiveFrom', 'catalogProvider', 'catalogModel', 'catalogSnapshot', 'estimateListPrice', 'tariff'}
    if set(data) - allowed:
        raise PricingValidationError('Unknown pricing rule fields')
    provider = _identity(data.get('provider'), 'provider', 128)
    model = _identity(data.get('model'), 'model', 256)
    if not pricing_identity(provider):
        raise PricingValidationError('Enter a known billing provider.')
    if not pricing_identity(model):
        raise PricingValidationError('Enter a known model ID.')
    kind = data.get('kind')
    if kind not in ('manual', 'alias', 'reference', 'subscription'):
        raise PricingValidationError('Invalid pricing rule kind')
    if 'tariff' in data and (kind != 'manual' or 'rates' in data):
        raise PricingValidationError('Tariffs are a manual rule alternative to token rates')
    estimate_list_price = data.get('estimateListPrice', False)
    if type(estimate_list_price) is not bool or (estimate_list_price and kind != 'subscription'):
        raise PricingValidationError(
            'estimateListPrice must be boolean and enabled only for subscription markers'
        )
    try:
        effective = parse_datetime(data.get('effectiveFrom') or '')
    except (TypeError, ValueError):
        effective = None
    if effective is None or timezone.is_naive(effective):
        raise PricingValidationError(
            'effectiveFrom must be an explicit ISO timestamp with timezone'
        )
    if not defer_insert and ModelPricingRule.objects.filter(space=space, provider=provider, model=model, kind=kind,
            effective_from=effective, gmt_deleted__isnull=True).exists():
        raise PricingRuleConflict(
            'Deactivate the existing rule for this model, kind and effective time before replacing it'
        )
    catalog_provider = catalog_model = catalog_snapshot = ''
    if kind == 'subscription':
        if 'rates' in data and data['rates'] != {}:
            raise PricingValidationError(
                'Subscription markers cannot define token rates'
            )
        if any(data.get(key) for key in ('catalogProvider', 'catalogModel', 'catalogSnapshot')):
            raise PricingValidationError(
                'Subscription markers cannot select a catalog model'
            )
        rates = {}
    elif kind == 'manual':
        if 'tariff' in data:
            try:
                rates = {'tariff': normalize_tariff(data['tariff'])}
            except TariffError as exc:
                raise PricingValidationError(str(exc)) from None
        else:
            material = data.get('rates')
            if not isinstance(material, dict) or set(material) - set(RATE_KEYS):
                raise PricingValidationError('Unsupported rate fields')
            rates = {key: _rate(material.get(key)) for key in RATE_KEYS}
            if rates['input'] is None or rates['output'] is None:
                raise PricingValidationError(
                    'Manual input and output rates are required; use explicit zero for free tokens'
                )
        if any(data.get(key) for key in ('catalogProvider', 'catalogModel', 'catalogSnapshot')):
            raise PricingValidationError('Manual rules cannot select a catalog model')
    else:
        catalog_provider = _identity(data.get('catalogProvider'), 'catalog provider', 128)
        catalog_model = _identity(data.get('catalogModel'), 'catalog model', 256)
        if kind == 'alias' and provider.casefold() != catalog_provider.casefold():
            raise PricingValidationError(
                'Aliases require the same billing provider; explicitly use reference for another host'
            )
        snapshot = get_snapshot()
        if not snapshot or (data.get('catalogSnapshot') and data['catalogSnapshot'] != snapshot.snapshot_id):
            raise PricingValidationError(
                'Catalog changed or is unavailable; refresh candidates before saving'
            )
        candidate = next((row for row in snapshot.models if row['provider'] == catalog_provider and row['model'] == catalog_model), None)
        if candidate is None or not candidate['supported']:
            raise PricingValidationError(
                'Catalog model is missing or uses unsupported pricing conditions'
            )
        rates = candidate['rates']
        catalog_snapshot = snapshot.snapshot_id
    # A batch checks for conflicts inside its savepoint after the insert.
    create = ModelPricingRule if defer_insert else ModelPricingRule.objects.create
    return create(space=space, creator=user, provider=provider, model=model, kind=kind,
        effective_from=effective, rates=rates, estimate_list_price=estimate_list_price,
        catalog_provider=catalog_provider, catalog_model=catalog_model,
        catalog_snapshot=catalog_snapshot)


MAX_RULE_IMPORT_BYTES = 1024 * 1024
MAX_RULE_IMPORT_COUNT = 500
# Bound the work replayed to locate the first bad row in an invalid import.
RULE_IMPORT_BATCH_SIZE = 50


def _unique_rule_mapping(pairs):
    result = {}
    for key, value in pairs:
        if not isinstance(key, str) or key in result:
            raise PricingValidationError('Rule document keys must be unique strings')
        result[key] = value
    return result


def _parse_rule_yaml(material):
    """Read plain data nodes without dispatching to document-selected constructors."""
    for token in yaml.scan(material, Loader=yaml.SafeLoader):
        if isinstance(token, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken, yaml.tokens.TagToken)):
            raise PricingValidationError('YAML anchors, aliases and explicit tags are unsupported')

    loader = yaml.SafeLoader(material)

    def read(node):
        if isinstance(node, yaml.MappingNode):
            return _unique_rule_mapping((read(key), read(value)) for key, value in node.value)
        if isinstance(node, yaml.SequenceNode):
            return [read(item) for item in node.value]
        if not isinstance(node, yaml.ScalarNode):
            raise PricingValidationError('Invalid YAML rule document')
        if node.tag in ('tag:yaml.org,2002:str', 'tag:yaml.org,2002:timestamp'):
            return node.value
        if node.tag == 'tag:yaml.org,2002:float':
            return Decimal(node.value)
        if node.tag == 'tag:yaml.org,2002:int':
            return loader.construct_yaml_int(node)
        if node.tag == 'tag:yaml.org,2002:bool':
            return loader.construct_yaml_bool(node)
        if node.tag == 'tag:yaml.org,2002:null':
            return None
        raise PricingValidationError('Unsupported YAML scalar')

    try:
        return read(loader.get_single_node())
    finally:
        loader.dispose()


def parse_rule_import(data):
    """Accept a bounded, credential-free JSON or YAML rule document."""
    if not isinstance(data, dict) or set(data) - {'catalogSnapshot'} != {'format', 'document', 'preview'}:
        raise PricingValidationError('Expected format, document and preview')
    if 'catalogSnapshot' in data:
        _identity(data['catalogSnapshot'], 'catalog snapshot', 64)
    material, format_name, preview = data['document'], data['format'], data['preview']
    try:
        if (not isinstance(material, str) or len(material.encode('utf-8')) > MAX_RULE_IMPORT_BYTES
                or format_name not in ('json', 'yaml') or type(preview) is not bool):
            raise PricingValidationError('Invalid import format or document size')
        if format_name == 'json':
            parsed = json.loads(material, parse_float=Decimal, object_pairs_hook=_unique_rule_mapping)
        else:
            parsed = _parse_rule_yaml(material)
    except (ValueError, InvalidOperation, yaml.YAMLError, RecursionError) as exc:
        if isinstance(exc, PricingValidationError):
            raise
        raise PricingValidationError('Invalid rule import document') from None
    if (not isinstance(parsed, dict) or set(parsed) - {'rules', 'supplierDefaults'}
            or not isinstance(parsed.get('rules'), list) or not 1 <= len(parsed['rules']) <= MAX_RULE_IMPORT_COUNT):
        raise PricingValidationError('Expected a rules array of 1 to 500 entries')
    defaults = parsed.get('supplierDefaults', {})
    if not isinstance(defaults, dict) or len(defaults) > MAX_RULE_IMPORT_COUNT:
        raise PricingValidationError('Invalid supplier defaults')
    normalized_defaults = {}
    for provider, fields in defaults.items():
        provider = _identity(provider, 'supplier default provider', 128)
        if provider in normalized_defaults or not pricing_identity(provider):
            raise PricingValidationError('Supplier defaults require unique known providers')
        if not isinstance(fields, dict) or set(fields) - {'currency', 'usdPerCurrencyUnit', 'discount'}:
            raise PricingValidationError('Supplier defaults allow currency, conversion and discount only')
        try:
            normalized_defaults[provider] = normalize_supplier_defaults(fields)
        except TariffError as exc:
            raise PricingValidationError(f'Invalid supplier defaults: {exc}') from None
    rules = []
    for rule in parsed['rules']:
        if isinstance(rule, dict) and isinstance(rule.get('provider'), str) and isinstance(rule.get('tariff'), dict):
            fields = normalized_defaults.get(rule['provider'].strip(), {}).copy()
            if 'currency' in rule['tariff'] and rule['tariff']['currency'] != fields.get('currency'):
                fields.pop('usdPerCurrencyUnit', None)
            rule = {**rule, 'tariff': {**fields, **rule['tariff']}}
        rules.append(rule)
    return rules, preview


@transaction.atomic
def _insert_rule_batch(space, rows):
    ModelPricingRule.objects.bulk_create(rows)
    # Use the database's collation and timestamp precision for conflicts with
    # both earlier rules and rows in this batch. Ignore unrelated legacy ties.
    duplicates = ModelPricingRule.objects.filter(
        space=space, gmt_deleted__isnull=True,
        provider__in={row.provider for row in rows}, model__in={row.model for row in rows},
    ).values('provider', 'model', 'kind', 'effective_from').annotate(
        total=Count('pk'), incoming=Count('pk', filter=Q(pk__in=[row.pk for row in rows])),
    ).filter(total__gt=1, incoming__gt=0)
    if duplicates.exists():
        transaction.set_rollback(True)
        return False
    return True


@transaction.atomic
def import_rules(*, space, user, data):
    rules, preview = parse_rule_import(data)
    space = _lock_pricing_space(space, user)
    # All catalog-backed rows in this transaction use the same immutable rates.
    get_snapshot = cache(_current_snapshot)
    reviewed = data.get('catalogSnapshot')

    def import_row(index, rule, *, defer_insert=False):
        try:
            if isinstance(rule, dict) and rule.get('kind') in ('alias', 'reference'):
                pin = rule.get('catalogSnapshot')
                if reviewed and pin and pin != reviewed:
                    raise PricingValidationError('Catalog snapshot differs from the preview')
                if not preview and not (reviewed or pin):
                    raise PricingValidationError('Preview catalog prices before importing')
                rule = {**rule, 'catalogSnapshot': reviewed or pin}
            return _create_locked_rule(space=space, user=user, data=rule, get_snapshot=get_snapshot,
                                       defer_insert=defer_insert)
        except PricingValidationError as exc:
            raise PricingValidationError(f'Rule {index}: {exc.public_message}') from None

    saved = []
    for start in range(0, len(rules), RULE_IMPORT_BATCH_SIZE):
        batch = list(enumerate(rules[start:start + RULE_IMPORT_BATCH_SIZE], start=start + 1))
        if len(batch) == 1:
            saved.append(import_row(*batch[0]))
            continue
        try:
            pending = [import_row(i, rule, defer_insert=True) for i, rule in batch]
        except PricingValidationError:
            # An earlier conflict may take precedence over this validation error.
            pending = []
        if pending and _insert_rule_batch(space, pending):
            saved.extend(pending)
        else:
            # Replay only this batch to report the original first error and row number.
            saved.extend(import_row(i, rule) for i, rule in batch)
    if preview:
        transaction.set_rollback(True)
    return {'count': len(saved), 'preview': preview, 'rules': [serialize_rule(row) for row in saved]}


def get_space_model_prices(space):
    from apps.core.trace_query.semantics.usage import IndexedModelPrices
    legacy = getattr(settings, 'AIVISION_MODEL_PRICES', [])
    if legacy is None:
        legacy = []
    if not isinstance(legacy, (list, tuple)) or any(not isinstance(row, dict) for row in legacy):
        # Keep explicit malformed configuration unknown; never silently drop it
        # and let an automatic catalog price replace the user's configuration.
        # Keep loading Space billing markers: invalid token prices must not
        # turn subscription SDK list-price telemetry into a billed amount.
        prices = [None]
    else:
        prices = [{**row, 'pricingPriority': 350} for row in legacy]
    if not isinstance(space, Space) or not space.pk or space._state.adding:
        return IndexedModelPrices(prices)
    snapshot = _current_snapshot()
    if snapshot:
        for row in snapshot.models:
            entry = {**row['rates'], 'provider': row['provider'], 'model': row['model'], 'currency': 'USD',
                     'unitTokens': 1000000, 'version': snapshot.snapshot_id, 'pricingSource': 'catalog',
                     'pricingPriority': PRIORITY['catalog'], 'valuationBasis': 'current_catalog',
                     'canonicalModelId': row.get('canonicalModelId') or row['model'],
                     'catalogProvider': row['provider'], 'catalogModel': row['model'], 'catalogSnapshot': snapshot.snapshot_id}
            if row['unsupportedReasons']:
                entry['unsupportedReason'] = '; '.join(row['unsupportedReasons'])
            prices.append(entry)
    for rule in ModelPricingRule.objects.filter(space=space, gmt_deleted__isnull=True).order_by('effective_from', 'gmt_create'):
        prices.append({**rule.rates, 'provider': rule.provider, 'model': rule.model, 'currency': 'USD',
                       'unitTokens': 1000000, 'version': rule.uuid, 'effectiveFrom': rule.effective_from.isoformat(),
                       'pricingSource': rule.kind, 'pricingPriority': PRIORITY[rule.kind], 'valuationBasis': 'effective_price',
                       'estimateListPrice': rule.estimate_list_price,
                       'catalogProvider': rule.catalog_provider or None, 'catalogModel': rule.catalog_model or None,
                       'catalogSnapshot': rule.catalog_snapshot or None})
    prices.extend(subscription_price_supplements())
    return IndexedModelPrices(prices)


_MAX_EPOCH_MS = 253402300799999


def _parse_explain_time(params):
    if 'at' not in params:
        return timezone.now().astimezone(UTC), None
    raw = params.get('at')
    if not isinstance(raw, str) or not raw.strip():
        raise PricingValidationError('at must be an explicit ISO timestamp with timezone or epoch milliseconds')
    text = raw.strip()
    if text.isascii() and text.isdigit():
        try:
            ms = int(text)
            if ms > _MAX_EPOCH_MS:
                raise OverflowError
            seconds, millis = divmod(ms, 1000)
            return datetime.fromtimestamp(seconds, tz=UTC).replace(microsecond=millis * 1000), text
        except (ValueError, TypeError, OverflowError, OSError):
            raise PricingValidationError('at must be a valid epoch millisecond timestamp') from None
    try:
        parsed = parse_datetime(text)
        if parsed is None or timezone.is_naive(parsed):
            raise ValueError
        return parsed.astimezone(UTC), text
    except (TypeError, ValueError, OverflowError, OSError):
        raise PricingValidationError('at must be an explicit ISO timestamp with timezone or epoch milliseconds') from None


def space_rule_history(*, space, rules, params=None):
    """Evaluate server-resolved history for all active Space rule groups in one pass."""
    from apps.core.services.model_pricing_explain import explain_model_price

    at_dt, _ = _parse_explain_time(params or {})
    history_at = at_dt.isoformat()
    if not rules:
        return history_at, []

    groups = {}
    for rule in rules:
        groups.setdefault((rule.provider, rule.model), {})[rule.uuid] = rule.gmt_create

    prices = get_space_model_prices(space)
    history = []
    for provider, model in sorted(
        groups, key=lambda item: (item[0].casefold(), item[1].casefold(), item[0], item[1])
    ):
        explained = explain_model_price(
            provider=provider,
            model=model,
            prices=prices,
            at=at_dt,
            space_rule_meta=groups[provider, model],
        )
        history.append({
            'provider': explained['provider'],
            'model': explained['model'],
            'requestedProvider': explained['requestedProvider'],
            'requestedModel': explained['requestedModel'],
            'at': explained['at'],
            'valuationContext': explained['valuationContext'],
            'hasInvalidPriceConfiguration': explained['hasInvalidPriceConfiguration'],
            'resolution': explained['resolution'],
            'savedVersions': explained['savedVersions'],
            'intervals': explained['intervals'],
        })
    return history_at, history


def explain_model_pricing(*, space, params):
    """Explain the effective price rule and history for a provider/model at a time."""
    from apps.core.services.model_pricing_explain import explain_model_price

    allowed = {'provider', 'model', 'at', 'billingMode', 'responseModel'}
    if set(params) - allowed:
        raise PricingValidationError('Unknown explain query parameter')
    provider = _identity(params.get('provider'), 'provider', 128)
    model = _identity(params.get('model'), 'model', 256)
    at_dt, requested_at = _parse_explain_time(params)
    billing_mode = None
    if 'billingMode' in params:
        raw_mode = params.get('billingMode')
        if raw_mode not in ('pay_as_you_go', 'subscription'):
            raise PricingValidationError('billingMode must be pay_as_you_go or subscription')
        billing_mode = raw_mode
    response_model = None
    if 'responseModel' in params:
        response_model = _identity(params.get('responseModel'), 'responseModel', 256)

    prices = get_space_model_prices(space)
    norm_provider, norm_model = pricing_identity(provider), pricing_identity(model)
    lookup_provider, lookup_model = (
        (norm_provider, norm_model) if norm_provider and norm_model else (provider, model)
    )
    space_rule_meta = dict(
        ModelPricingRule.objects.filter(
            space=space,
            provider=lookup_provider,
            model=lookup_model,
            gmt_deleted__isnull=True,
        ).values_list('uuid', 'gmt_create')
    )
    result = explain_model_price(
        provider=provider,
        model=model,
        prices=prices,
        at=at_dt,
        requested_at=requested_at,
        billing_mode=billing_mode,
        response_model=response_model,
        space_rule_meta=space_rule_meta,
    )
    return {**result, 'warnings': list(WARNINGS)}


def native_inventory(*, space, user, params):
    """Only complete native windows may establish observed model coverage."""
    from collections import defaultdict
    from apps.core.services.onboarding_demo import reserved_demo_agent_uuid
    from apps.core.trace_query.signoz.provider import SignozTraceProvider
    from apps.core.trace_query.semantics.usage import aggregate_usage, ambiguous_call_ids, unverified_boundary_coverage
    from apps.core.trace_query.semantics.observations import timestamp_ns
    allowed = {'from', 'to', 'agent_product', 'agent_uuid'}
    if set(params) - allowed:
        raise PricingValidationError(
            'Unknown inventory query parameter; only native SigNoz is supported'
        )
    frozen = {}
    for key in ('from', 'to'):
        value = params.get(key)
        try:
            if isinstance(value, str) and value.isdigit():
                boundary = int(value)
            else:
                timestamp = parse_datetime(value or '')
                if timestamp is None or timezone.is_naive(timestamp):
                    raise ValueError
                boundary = int(timestamp.timestamp() * 1000)
        except (ValueError, TypeError, OverflowError):
            raise PricingValidationError(
                'Inventory requires explicit from/to timestamps with timezone'
            ) from None
        frozen[key] = boundary
    if frozen['from'] >= frozen['to'] or frozen['to'] - frozen['from'] > 31 * 86400000:
        raise PricingValidationError(
            'Inventory window must be positive and at most 31 days'
        )
    for key in ('agent_product', 'agent_uuid'):
        if params.get(key):
            frozen[key] = _identity(params[key], key, 128)
    if frozen.get('agent_uuid'):
        agent = Agent.objects.filter(space=space, uuid=frozen['agent_uuid'], gmt_deleted__isnull=True).first()
        if agent is None:
            raise InventoryScopeNotFound('Agent not found in this Space')
        if frozen.get('agent_product') and frozen['agent_product'] != agent.agent_product:
            raise PricingValidationError('Agent and product scope do not match')
        frozen['agent_product'] = agent.agent_product
    query = BaseTraceQuery(space, user, frozen)
    try:
        resolve_signoz_runtime_config(query)
    except TraceQueryServiceError as exc:
        raise PricingValidationError(
            'Native SigNoz inventory is not configured; external Langfuse inventory is unsupported'
        ) from exc
    # Reuse the bounded metrics snapshot, including canonical per-observation
    # pricing and ancestry, without hydrating every Trace's messages. The
    # provider retains its verified raw fallback for older data planes.
    provider = SignozTraceProvider()
    try:
        window, meta = provider._window(
            query, _metrics=True, _pricing_inventory=bool(query.agent_uuid), _pricing_context=True,
        )
    except TraceQueryServiceError as exc:
        if exc.code != 3036 or not query.agent_uuid:
            raise
        # Older data planes budget the metrics snapshot across the product.
        # Probe one record first. Only a complete page can supply billing data.
        from apps.core.trace_query.signoz.pagination import query_trace_page
        from apps.core.trace_query.types import TraceListQuery
        page = query_trace_page(provider, TraceListQuery(space, user, {**frozen, 'page': 1, 'limit': 1}),
                                complete_window=True)
        if page is None:
            raise
        window, meta = page
    result = {'from': frozen['from'], 'to': frozen['to'], 'complete': True, 'provider': 'signoz',
              'scope': {'agentProduct': frozen.get('agent_product'), 'agentUuid': frozen.get('agent_uuid')},
              'warnings': list(WARNINGS)}
    if 'pricingInventory' in meta:
        return {**result, **meta['pricingInventory']}
    if (meta.get('complete') is not True or meta.get('from') != frozen['from'] or meta.get('to') != frozen['to']
            or meta.get('totalItems') != len(window.traces)):
        raise TraceQueryServiceError('Inventory requires a verified complete native window; narrow the range and retry', 3035)
    # Space/product pricing inventory describes production usage. Agent-specific
    # inventory may inspect the example, including its illustrative costs.
    demo_uuid = reserved_demo_agent_uuid(space) if window.traces and not frozen.get('agent_uuid') else None
    observations = []
    for row, trace in zip(window.rows, window.traces, strict=True):
        # Compact facts omit resource attributes. Their verified summary scope
        # applies to every Span, since mixed-Agent traces cannot be projected.
        projected_agent = row.get('resource.attributes.aivision.agent.id')
        for observation in trace['observations']:
            if demo_uuid is not None:
                resource = observation.get('resourceAttributes')
                owner = resource.get('aivision.agent.id') if resource is not None else projected_agent
                if owner == demo_uuid:
                    continue
            observations.append(observation)
    context_observations = []
    for observation in meta.get('pricingContextObservations', ()):
        if demo_uuid is not None:
            resource = observation.get('resourceAttributes') or {}
            if resource.get('aivision.agent.id') == demo_uuid:
                continue
        context_observations.append(observation)
    # A call inside the time window can have a billable parent outside it.
    ambiguous = ambiguous_call_ids([*observations, *context_observations])
    selected = [observation for observation in observations
                if (stamp := timestamp_ns(observation.get('startTime'))) is not None
                and frozen['from'] * 1000000 <= stamp < frozen['to'] * 1000000]
    if meta.get('pricingContext') == 'v1':
        unverified_trace_ids = frozenset()
    elif 'unverifiedRawTraceIds' in meta:
        unverified_trace_ids = frozenset(meta['unverifiedRawTraceIds'])
    else:
        unverified_trace_ids = frozenset(
            trace.get('id') or row.get('trace_id')
            for row, trace in zip(window.rows, window.traces, strict=True)
        )
    groups = defaultdict(list)
    for observation in selected:
        if observation.get('type') in {'GENERATION', 'EMBEDDING'}:
            groups[(pricing_identity(observation.get('provider')), pricing_identity(observation.get('model')))].append(observation)
    models = []
    for (provider_name, model), calls in sorted(groups.items(), key=lambda row: (row[0][0] or '', row[0][1] or '')):
        usage = aggregate_usage(calls, _ambiguous_calls=ambiguous)
        coverage = usage['costCoverage']
        if coverage['additive'] and any(call.get('traceId') in unverified_trace_ids for call in calls):
            coverage = unverified_boundary_coverage(coverage)
        models.append({'provider': provider_name, 'model': model, 'calls': coverage['billableCalls'], 'costCoverage': coverage})
    overall = aggregate_usage(selected, _ambiguous_calls=ambiguous)['costCoverage']
    if overall['additive'] and any(obs.get('type') in {'GENERATION', 'EMBEDDING'} and obs.get('traceId') in unverified_trace_ids for obs in selected):
        overall = unverified_boundary_coverage(overall)
    return {**result, 'models': models, 'costCoverage': overall}


class InventoryScopeNotFound(PricingError):
    pass
