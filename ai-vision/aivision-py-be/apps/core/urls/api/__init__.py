"""Internal and compatibility API URL registrations."""

from django.urls import path
from apps.core.views.powercontext import (
    PowerContextBindingListView,
    PowerContextBindingView,
    PowerContextConnectionTestView,
    PowerContextOutcomeView,
    PowerContextSavedTracesView,
)

from .biz import urlpatterns as biz_urlpatterns
from .diagnose import urlpatterns as diagnose_urlpatterns
from .insights import urlpatterns as insight_urlpatterns
from .traces import urlpatterns as trace_urlpatterns
from .v2 import urlpatterns as v2_urlpatterns
from .sandbox import urlpatterns as sandbox_urlpatterns
from .telemetry_import import urlpatterns as telemetry_import_urlpatterns

urlpatterns = [
    *biz_urlpatterns,
    *trace_urlpatterns,
    *v2_urlpatterns,
    *diagnose_urlpatterns,
    *insight_urlpatterns,
    *sandbox_urlpatterns,
    *telemetry_import_urlpatterns,
]

from .model_pricing import urlpatterns as model_pricing_urlpatterns
urlpatterns += model_pricing_urlpatterns
from .model_exchange_rates import urlpatterns as model_exchange_rate_urlpatterns
urlpatterns += model_exchange_rate_urlpatterns


_pc_agent = "v1/spaces/<str:space_id>/integrations/powercontext/agents/<str:agent_id>/"
urlpatterns += [
    path("v1/spaces/<str:space_id>/integrations/powercontext/connection", PowerContextBindingView.as_view()),
    path("v1/spaces/<str:space_id>/integrations/powercontext/connection/test", PowerContextConnectionTestView.as_view()),
    path("v1/spaces/<str:space_id>/integrations/powercontext/bindings", PowerContextBindingListView.as_view()),
    path(_pc_agent + "saved-traces", PowerContextSavedTracesView.as_view()),
    path(_pc_agent + "binding", PowerContextBindingView.as_view()),
    path(_pc_agent + "traces/<str:trace_id>/<str:action>", PowerContextOutcomeView.as_view()),
]
