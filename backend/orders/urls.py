from django.urls import include, path
from rest_framework.routers import DefaultRouter
from .overview_views import OrderOverviewView, WorkbenchView
from .settlement_views import PriceConfirm, PriceHistory, PricePreview
from .customer_inspection_views import OrderCustomerInspectionView, OrderCustomerInspectionPrintView, ProductCustomerInspectionView

from .views import (
    BusinessImportCommitView,
    BusinessImportCutLengthView,
    BusinessImportMoldCheckView,
    BusinessImportErrorReportView,
    BusinessImportHistoryDetailView,
    BusinessImportHistoryView,
    BusinessImportPreviewView,
    BusinessImportTemplateView,
    BusinessOrderViewSet,
    MaterialReceiptViewSet,
    ProductInspectionCriterionViewSet,
    ProductSpecificationViewSet,
    PurchaseImageRecognizeView,
    PurchaseImagePreviewView,
)


router = DefaultRouter()
router.register(
    "product-specifications",
    ProductSpecificationViewSet,
    basename="product-specification",
)
router.register("orders", BusinessOrderViewSet, basename="business-order")
router.register("material-receipts", MaterialReceiptViewSet, basename="material-receipt")
router.register(
    "inspection-criteria",
    ProductInspectionCriterionViewSet,
    basename="product-inspection-criterion",
)


urlpatterns = [
    path("settlement-prices/", PriceHistory.as_view(), name="settlement-prices"),
    path("settlement-prices/preview/", PricePreview.as_view(), name="settlement-preview"),
    path("settlement-prices/confirm/", PriceConfirm.as_view(), name="settlement-confirm"),
    path("orders/<int:pk>/customer-inspection/", OrderCustomerInspectionView.as_view(), name="order-customer-inspection"),
    path("orders/<int:pk>/customer-inspection/print/", OrderCustomerInspectionPrintView.as_view(), name="order-customer-inspection-print"),
    path("product-specifications/<int:pk>/customer-inspection/", ProductCustomerInspectionView.as_view(), name="product-customer-inspection"),
    path("workbench/", WorkbenchView.as_view(), name="orders-workbench"),
    path("orders/<int:pk>/overview/", OrderOverviewView.as_view(), name="order-overview"),
    path("imports/purchase-images/recognize/", PurchaseImageRecognizeView.as_view(), name="purchase-image-recognize"),
    path("imports/purchase-images/preview/", PurchaseImagePreviewView.as_view(), name="purchase-image-preview"),
    path("imports/template/", BusinessImportTemplateView.as_view(), name="business-import-template"),
    path("imports/preview/", BusinessImportPreviewView.as_view(), name="business-import-preview"),
    path("imports/commit/", BusinessImportCommitView.as_view(), name="business-import-commit"),
    path("imports/<uuid:token>/cut-length/", BusinessImportCutLengthView.as_view(), name="business-import-cut-length"),
    path("imports/<uuid:token>/mold-check/", BusinessImportMoldCheckView.as_view(), name="business-import-mold-check"),
    path("imports/history/", BusinessImportHistoryView.as_view(), name="business-import-history"),
    path(
        "imports/history/<uuid:token>/",
        BusinessImportHistoryDetailView.as_view(),
        name="business-import-history-detail",
    ),
    path(
        "imports/<uuid:token>/errors/",
        BusinessImportErrorReportView.as_view(),
        name="business-import-error-report",
    ),
    path("", include(router.urls)),
]
