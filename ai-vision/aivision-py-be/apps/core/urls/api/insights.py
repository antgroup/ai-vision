from django.urls import path

from apps.core.views.insights import (
    InsightDetailView,
    InsightListView,
    InsightRunListView,
)

base = "v1/spaces/<str:space_id>/insights"
urlpatterns = [
    path(base, InsightListView.as_view()),
    path(base + "/<str:uuid>", InsightDetailView.as_view()),
    path(base + "/<str:uuid>/runs", InsightRunListView.as_view()),
]
