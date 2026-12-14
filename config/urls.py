from django.contrib import admin
from django.urls import include, path, re_path
from rest_framework.routers import DefaultRouter
from audits.views import (
    AuditViewSet,
    EvidenceViewSet,
    FindingViewSet,
    ModuleViewSet,
    EmailTokenObtainPairView,
    LogoutView,
    RefreshCookieView,
    RegisterView,
    health_check,
    public_report,
    public_report_evidence,
    report_by_code,
    report_pdf_by_code,
    shared_audit,
)

router = DefaultRouter()
router.register("audits", AuditViewSet, basename="audit")
router.register("modules", ModuleViewSet, basename="module")
router.register("evidence", EvidenceViewSet, basename="evidence")
router.register("findings", FindingViewSet, basename="finding")

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/auth/token/", EmailTokenObtainPairView.as_view(), name="token_obtain_pair"),
    path("api/auth/register/", RegisterView.as_view(), name="register"),
    path("api/auth/token/refresh/", RefreshCookieView.as_view(), name="token_refresh"),
    path("api/auth/logout/", LogoutView.as_view(), name="logout"),
    path("api/health/", health_check, name="health_check"),
    path("api/shared-audits/<uuid:token>/", shared_audit, name="shared_audit"),
    path("api/shared-audits/<uuid:token>/report/", public_report, name="public_report"),
    path("api/shared-audits/<uuid:token>/evidence/<int:evidence_id>/", public_report_evidence, name="public_report_evidence"),
    path("api/", include(router.urls)),
    re_path(r"^audit/(?P<code>[A-Za-z0-9]{8})/$", report_by_code, name="report_by_code"),
    re_path(r"^audit/(?P<code>[A-Za-z0-9]{8})/pdf/$", report_pdf_by_code, name="report_pdf_by_code"),
]
