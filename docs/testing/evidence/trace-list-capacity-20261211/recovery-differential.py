"""Review-only comparison of recovery responses with NativeTraceWindow.

Run from ai-vision/aivision-py-be with E2E_SMOKE=0 and
DJANGO_SETTINGS_MODULE=aivision_backend.settings.
"""

import hashlib
import json
from itertools import product
from pathlib import Path

import django

django.setup()

from apps.core.tests.test_trace_capacity_recovery import TraceCapacityRecoveryTests
from apps.core.tests.test_native_sessions import span, usage
from apps.core.trace_query.native_query import NativeTraceWindow


case = TraceCapacityRecoveryTests()
case.setUp()
try:
    case.details[0]["spans"][0]["attributes"].update({
        "gen_ai.user.id": "用户",
        "gen_ai.input.messages": {"content": ["needle", "中文"]},
        "langfuse.trace.tags": ["tag-a", "shared"],
    })
    case.details[1]["spans"][0]["attributes"].update({
        "gen_ai.user.id": "",
        "langfuse.trace.tags": ["tag-b", "shared"],
    })
    case.details[2]["spans"].append(span(
        "trace-2", "conversation", "child-2", second=4, parent="span-2",
        attrs={**usage(20, 30, 50), "gen_ai.request.model": "model-child"},
        resource={"ant.agent.scene": "chat"},
    ))
    baseline = NativeTraceWindow(case.details, project_id="space-a", include_previews=True)
    predicates = [
        {},
        {"username": "用户"},
        {"tags": ["shared"]},
        {"keyword": "needle", "searchType": "input"},
        {"filters": [{"field": "attributes.gen_ai.request.model", "op": "=", "value": "model-child"}]},
        {"filters": [{"field": "attributes.gen_ai.request.model", "op": "!=", "value": "model-child"}]},
        {"filters": [{"field": "span_count", "op": ">=", "value": 2}]},
        {"scene": "chat"},
        {"filters": {"total_tokens": 2}},
        {"filters": json.dumps([{"field": "name", "op": "LIKE", "value": "%call%"}])},
    ]
    orders = [
        "start_time_unix_nano.desc", "total_tokens.desc", "total_tokens.asc",
        "span_count.asc", "-trace_id", "userId.asc",
        "resource.attributes.ant.agent.scene.desc",
    ]
    count = 0
    for predicate, order, page in product(predicates, orders, (1, 2, 4)):
        params = {**case.params, **predicate, "orderBy": order, "page": page, "limit": 1}
        expected = baseline.list(params)
        actual = case.read(**params)
        assert expected["data"] == actual["data"], (params, expected["data"], actual["data"])
        assert baseline.facets(params) == actual["facets"], params
        for key in ("page", "limit", "totalItems", "totalPages"):
            assert expected["meta"][key] == actual["meta"][key], (params, key)
        count += 1
    print("Differential recovery/native comparisons passed:", count)
finally:
    case.doCleanups()

for name in ("provider.py", "session_recovery.py", "trace_recovery.py"):
    path = Path("apps/core/trace_query/signoz") / name
    print(hashlib.sha256(path.read_bytes()).hexdigest(), str(path))
