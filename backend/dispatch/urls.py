from django.urls import path

from .views import BoardView, AuditView, ReportView

urlpatterns = [
    path("", BoardView.as_view(), name="dispatch-board"),
    path("audit/", AuditView.as_view(), name="dispatch-audit"),
    path("report/", ReportView.as_view(), name="dispatch-report"),
]
