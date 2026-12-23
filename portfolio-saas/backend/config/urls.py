"""Root URL configuration."""
from django.contrib import admin
from django.urls import include, path
from accounts.views import CookieTokenRefreshView
from marketdata.explore_api import CandleView, StockDossierView, StockEvidenceView, StockSearchView
from marketdata.news_api import NewsCatalogView, NewsSeriesView, NewsSnapshotView
from marketdata.shared_series import SharedMarketSeriesView
from research.views import ResearchRunDetailView, ResearchRunView, ResearchSettingsView
from portfolio.views.admin_ops import AdminCleanPricesExecuteView, AdminCleanPricesScanView
from .health import HealthView, PriceFeedView, ReadyView

# Monkeypatch django admin index page to inject operational telemetry
from marketdata.admin_telemetry import get_admin_telemetry_context

original_admin_index = admin.site.index

def custom_admin_index(request, extra_context=None):
    if extra_context is None:
        extra_context = {}
    try:
        extra_context.update(get_admin_telemetry_context())
    except Exception as e:
        import logging
        logging.getLogger(__name__).error("Failed to fetch admin telemetry context: %s", e)
    return original_admin_index(request, extra_context=extra_context)

admin.site.index = custom_admin_index

urlpatterns = [
    path("api/marketdata/shared-series/", SharedMarketSeriesView.as_view(), name="shared-market-series"),
    path("api/marketdata/news/catalog/", NewsCatalogView.as_view(), name="news-market-catalog"),
    path("api/marketdata/news/series/", NewsSeriesView.as_view(), name="news-market-series"),
    path("api/marketdata/news/snapshot/", NewsSnapshotView.as_view(), name="news-market-snapshot"),
    path("admin/", admin.site.urls),
    path("api/health/", HealthView.as_view(), name="health"),
    path("api/health/ready/", ReadyView.as_view(), name="health-ready"),
    path("api/health/prices/", PriceFeedView.as_view(), name="health-prices"),
    path("api/auth/", include("accounts.urls")),
    path("api/admin/clean-prices/scan/", AdminCleanPricesScanView.as_view(), name="admin-clean-prices-scan"),
    path("api/admin/clean-prices/execute/", AdminCleanPricesExecuteView.as_view(), name="admin-clean-prices-execute"),
    path("api/admin/", include("marketdata.admin_api")),
    path("api/explore/candles/<str:symbol>/", CandleView.as_view(), name="explore-candles"),
    path("api/explore/stocks/", StockSearchView.as_view(), name="explore-stock-search"),
    path("api/explore/stocks/<str:symbol>/evidence/<int:extraction_id>/", StockEvidenceView.as_view(), name="explore-stock-evidence"),
    path("api/explore/stocks/<str:symbol>/", StockDossierView.as_view(), name="explore-stock-dossier"),
    path("api/research/settings/", ResearchSettingsView.as_view(), name="research-settings"),
    path("api/research/runs/", ResearchRunView.as_view(), name="research-runs"),
    path("api/research/runs/<int:run_id>/", ResearchRunDetailView.as_view(), name="research-run-detail"),
    path("api/perf/", include("perf.urls")),
    path("api/", include("portfolio.urls")),
    path(
        "api/token/refresh/",
        CookieTokenRefreshView.as_view(),
        name="token_refresh",
    ),
]
