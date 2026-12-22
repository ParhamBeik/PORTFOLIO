from django.urls import path

from .views import ClientPerfIngestView, PerfReportView, UsageView

urlpatterns = [
    path("client/", ClientPerfIngestView.as_view(), name="perf-client"),
    path("usage/", UsageView.as_view(), name="perf-usage"),
    path("report/", PerfReportView.as_view(), name="perf-report"),
]
