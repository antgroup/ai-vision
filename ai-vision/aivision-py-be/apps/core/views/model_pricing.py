"""Space-authorized pricing; catalog refresh affects shared public metadata only."""
import logging

from django.db import transaction
from django.utils import timezone
from requests import ConnectionError, RequestException, Timeout
from rest_framework.views import APIView
from urllib3.exceptions import ReadTimeoutError

from apps.core.models import ModelPricingCatalogState, ModelPricingRule, Space
from apps.core.permissions.constants import MODEL_PRICING_MANAGE, MODEL_PRICING_READ
from apps.core.permissions.space import require_space_permission
from apps.core.services import model_pricing as pricing
from apps.core.services.model_pricing_delete_preview import (
    PRICING_PREVIEW_TOKEN_HEADER,
    PricingPreviewStaleError,
    PricingRuleNotFound,
    compute_pricing_config_version,
    preview_rule_deletion,
    verify_delete_preview_token,
)
from apps.core.trace_query.types import TraceQueryServiceError

from .common import error_response, success_response

logger = logging.getLogger(__name__)


def _context(request, space_id, permission=MODEL_PRICING_READ):
    return require_space_permission(user=request.user, space_id=space_id, permission=permission)


class ModelPricingView(APIView):
    def get(self, request, space_id):
        ctx = _context(request, space_id)
        rules = list(ModelPricingRule.objects.filter(space=ctx.space, gmt_deleted__isnull=True).order_by('-gmt_create'))
        try:
            history_at, rule_history = pricing.space_rule_history(
                space=ctx.space, rules=rules, params=request.query_params
            )
        except pricing.PricingValidationError as exc:
            return error_response(exc.public_message)
        return success_response({'catalog': pricing.catalog_status(), 'rules': [pricing.serialize_rule(rule) for rule in rules],
                                 'canManage': MODEL_PRICING_MANAGE in ctx.permissions,
                                 'historyAt': history_at, 'ruleHistory': rule_history})


class ModelPricingCatalogView(APIView):
    def get(self, request, space_id):
        _context(request, space_id)
        candidates = pricing.search_catalog(provider=request.query_params.get('provider', '')[:128],
            model=request.query_params.get('model', '')[:256], q=request.query_params.get('q', '')[:256],
            reference=request.query_params.get('reference') == 'true')
        return success_response({'catalog': pricing.catalog_status(), 'candidates': candidates, 'warnings': list(pricing.WARNINGS)})


class ModelPricingSyncView(APIView):
    def post(self, request, space_id):
        _context(request, space_id, MODEL_PRICING_MANAGE)
        options = request.data
        if not isinstance(options, dict) or set(options) - {'source', 'revision'}:
            return error_response('Unsupported catalog sync options')
        source, revision = options.get('source', 'auto'), options.get('revision')
        try:
            pricing.validate_sync_options(source, revision)
        except pricing.PricingValidationError as exc:
            return error_response(exc.public_message)
        try:
            pricing.sync_catalog(source=source, revision=revision)
        except pricing.PricingError:
            return error_response(
                'The models.dev pricing catalog could not be refreshed. Try again later.',
                status=502,
                data={'catalog': pricing.catalog_status()},
            )
        return success_response({'catalog': pricing.catalog_status()})


class ModelPricingRuleCreateView(APIView):
    def post(self, request, space_id):
        ctx = _context(request, space_id, MODEL_PRICING_MANAGE)
        try:
            rule = pricing.create_rule(space=ctx.space, user=request.user, data=request.data)
        except pricing.PricingRuleConflict as exc:
            return error_response(exc.public_message, data={'error_key': 'PRICING_RULE_CONFLICT'})
        except pricing.PricingValidationError as exc:
            return error_response(exc.public_message)
        except pricing.PricingError as exc:
            logger.warning("Could not save pricing rule (%s)", type(exc).__name__)
            return error_response("Could not save the pricing rule. Try again later.")
        return success_response(pricing.serialize_rule(rule))


class ModelPricingRuleImportView(APIView):
    def post(self, request, space_id):
        ctx = _context(request, space_id, MODEL_PRICING_MANAGE)
        try:
            result = pricing.import_rules(space=ctx.space, user=request.user, data=request.data)
        except pricing.PricingValidationError as exc:
            return error_response(exc.public_message)
        return success_response(result)


class ModelPricingRuleDetailView(APIView):
    def delete(self, request, space_id, rule_id):
        ctx = _context(request, space_id, MODEL_PRICING_MANAGE)
        has_preview_token = PRICING_PREVIEW_TOKEN_HEADER in request.headers
        with transaction.atomic():
            Space.objects.select_for_update().get(pk=ctx.space.pk)
            ctx = require_space_permission(
                user=request.user,
                space_id=space_id,
                permission=MODEL_PRICING_MANAGE,
                lock=True,
            )
            catalog_snapshot_id = None
            if has_preview_token:
                state, _ = ModelPricingCatalogState.objects.select_for_update().get_or_create(
                    key='models.dev'
                )
                catalog_snapshot_id = state.snapshot_id
            active_rules = list(
                ModelPricingRule.objects.select_for_update()
                .filter(space=ctx.space, gmt_deleted__isnull=True)
                .order_by('uuid')
            )
            rule = next((item for item in active_rules if item.uuid == rule_id), None)
            if rule is None:
                transaction.set_rollback(True)
                return error_response(
                    'Pricing rule not found',
                    status=404,
                    data={'error_key': 'PRICING_RULE_NOT_FOUND'},
                )
            if has_preview_token:
                try:
                    current_version = compute_pricing_config_version(
                        ctx.space,
                        rules=active_rules,
                        snapshot_id=catalog_snapshot_id,
                    )
                    verify_delete_preview_token(
                        request.headers.get(PRICING_PREVIEW_TOKEN_HEADER),
                        space_uuid=ctx.space.uuid,
                        rule_uuid=rule.uuid,
                        pricing_config_version=current_version,
                    )
                except PricingPreviewStaleError:
                    transaction.set_rollback(True)
                    return error_response(
                        'Pricing configuration changed since preview. Refresh the preview before deleting.',
                        status=409,
                        data={'error_key': 'PRICING_PREVIEW_STALE'},
                    )
            rule.gmt_deleted = timezone.now()
            rule.save(update_fields=['gmt_deleted'])
            return success_response({'uuid': rule.uuid, 'deleted': True})


class ModelPricingRuleDeletePreviewView(APIView):
    def get(self, request, space_id, rule_id):
        ctx = _context(request, space_id, MODEL_PRICING_MANAGE)
        try:
            data = preview_rule_deletion(
                space=ctx.space,
                user=request.user,
                rule_id=rule_id,
                params=request.query_params,
            )
        except PricingRuleNotFound:
            return error_response(
                'Pricing rule not found',
                status=404,
                data={'error_key': 'PRICING_RULE_NOT_FOUND'},
            )
        except pricing.InventoryScopeNotFound:
            return error_response(
                'Agent not found in this Space',
                status=404,
                data={'error_key': 'AGENT_NOT_FOUND'},
            )
        except pricing.PricingValidationError as exc:
            return error_response(exc.public_message)
        except pricing.PricingError as exc:
            logger.warning('Could not preview pricing rule deletion (%s)', type(exc).__name__)
            return error_response('Could not preview pricing rule deletion. Try again later.')
        except TraceQueryServiceError as exc:
            if exc.code == 3036:
                return error_response(
                    _PRICING_DELETE_PREVIEW_CAPACITY_MESSAGES.get(
                        exc.reason, _DEFAULT_PRICING_DELETE_PREVIEW_CAPACITY_MESSAGE
                    ),
                    code=exc.code,
                    status=413,
                    data=exc.public_data(),
                )
            if exc.code == 3037:
                response = error_response(
                    'Pricing delete preview is busy. Retry shortly.',
                    code=exc.code,
                    status=429,
                    data=exc.public_data(),
                )
                retry_after = exc.public_retry_after()
                if retry_after is not None:
                    response['Retry-After'] = retry_after
                return response
            return error_response(exc.message, code=exc.code, status=422)
        except RequestException as exc:
            if isinstance(exc, Timeout) or (
                isinstance(exc, ConnectionError) and exc.args and isinstance(exc.args[0], ReadTimeoutError)
            ):
                return error_response('Native pricing delete preview query timed out; retry shortly', code=3035, status=504)
            return error_response('Native pricing delete preview query failed; retry shortly', code=3035, status=502)
        return success_response(data)


_PRICING_DELETE_PREVIEW_CAPACITY_MESSAGES = {
    "window_source_limit": (
        "Pricing delete preview exceeds the query window budget. Narrow the time range."
    ),
    "page_encoded_limit": (
        "Pricing delete preview exceeds the encoded response budget. Narrow the time range."
    ),
    "single_trace_limit": (
        "Pricing delete preview includes a Trace that exceeds the single-Trace payload budget."
    ),
    "source_trace_payload_limit": (
        "Pricing delete preview includes a Trace that exceeds the single-Trace payload budget."
    ),
    "single_span_limit": (
        "Pricing delete preview includes a Span that exceeds the single-Span payload budget."
    ),
    "span_payload_limit": (
        "Pricing delete preview includes a Span that exceeds the single-Span payload budget."
    ),
}
_DEFAULT_PRICING_DELETE_PREVIEW_CAPACITY_MESSAGE = (
    "Pricing delete preview exceeds the query budget. Narrow the time range."
)


_PRICING_CAPACITY_MESSAGES = {
    "window_source_limit": (
        "Pricing inventory exceeds the query window budget. Narrow the time range."
    ),
    "page_encoded_limit": (
        "Pricing inventory exceeds the encoded response budget. Narrow the time range."
    ),
    "single_trace_limit": (
        "Pricing inventory includes a Trace that exceeds the single-Trace payload budget."
    ),
    "source_trace_payload_limit": (
        "Pricing inventory includes a Trace that exceeds the single-Trace payload budget."
    ),
    "single_span_limit": (
        "Pricing inventory includes a Span that exceeds the single-Span payload budget."
    ),
    "span_payload_limit": (
        "Pricing inventory includes a Span that exceeds the single-Span payload budget."
    ),
}
_DEFAULT_PRICING_CAPACITY_MESSAGE = (
    "Pricing inventory exceeds the query budget. Narrow the time range."
)


class ModelPricingInventoryView(APIView):
    def get(self, request, space_id):
        ctx = _context(request, space_id)
        try:
            data = pricing.native_inventory(space=ctx.space, user=request.user, params=request.query_params)
        except pricing.InventoryScopeNotFound:
            return error_response("Agent not found in this Space", status=404)
        except pricing.PricingValidationError as exc:
            return error_response(exc.public_message)
        except pricing.PricingError as exc:
            logger.warning("Could not query pricing inventory (%s)", type(exc).__name__)
            return error_response("Could not query the pricing inventory. Try again later.")
        except TraceQueryServiceError as exc:
            if exc.code == 3036:
                return error_response(
                    _PRICING_CAPACITY_MESSAGES.get(
                        exc.reason, _DEFAULT_PRICING_CAPACITY_MESSAGE
                    ),
                    code=exc.code,
                    status=413,
                    data=exc.public_data(),
                )
            if exc.code == 3037:
                response = error_response(
                    'Pricing inventory is busy. Retry shortly.',
                    code=exc.code,
                    status=429,
                    data=exc.public_data(),
                )
                retry_after = exc.public_retry_after()
                if retry_after is not None:
                    response['Retry-After'] = retry_after
                return response
            return error_response(exc.message, code=exc.code, status=422)
        except RequestException as exc:
            # Requests wraps streamed body read timeouts as connection errors.
            if isinstance(exc, Timeout) or (
                isinstance(exc, ConnectionError) and exc.args and isinstance(exc.args[0], ReadTimeoutError)
            ):
                return error_response('Native pricing inventory query timed out; retry shortly', code=3035, status=504)
            # Do not expose upstream URLs, credentials or database error bodies.
            return error_response('Native pricing inventory query failed; retry shortly', code=3035, status=502)
        return success_response(data)


class ModelPricingExplainView(APIView):
    def get(self, request, space_id):
        ctx = _context(request, space_id)
        try:
            data = pricing.explain_model_pricing(space=ctx.space, params=request.query_params)
        except pricing.PricingValidationError as exc:
            return error_response(exc.public_message)
        return success_response(data)
