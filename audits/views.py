from datetime import date
from io import BytesIO
import logging
import os
from types import SimpleNamespace
import time
from xml.sax.saxutils import escape
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.models import update_last_login
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.http import FileResponse, Http404, HttpResponse
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.http import require_GET
from django.utils import timezone
from django.utils.text import slugify
from rest_framework import filters, permissions, status, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response
from rest_framework_simplejwt.views import TokenObtainPairView
from rest_framework_simplejwt.exceptions import AuthenticationFailed, InvalidToken, TokenError
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.tokens import RefreshToken
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    HRFlowable,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from .catalog import ENGAGEMENT_PACKAGES
from .request_logging import mask_email
from .models import Audit, AuditModule, AuditVersion, Evidence, Finding
from .site_capture import CAPTURE_NOTE, CAPTURE_PREFIX, CaptureError, capture_site, image_extension, is_captured_evidence
from .site_images import SLOTS as SITE_IMAGE_SLOTS, fill_missing, fill_missing_in_background, is_uploaded, save_slot, site_images, slot_of, website_module
from .pdf_report import DANGER as PDF_DANGER, PORTRAIT_RATIO, build_pdf, image_reader, score_pill as pdf_score_pill
from reportlab.lib.colors import white as PDF_WHITE
from .scoring import CHECK_LABELS, SCORE_CAP, as_list, effective_score
from .serializers import (
    AuditModuleSerializer,
    AuditSerializer,
    AuditVersionSerializer,
    EmailTokenObtainPairSerializer,
    EvidenceSerializer,
    FindingSerializer,
    RegisterSerializer,
    SharedAuditSerializer,
)


logger = logging.getLogger("auditpulse")


class EmailTokenObtainPairView(TokenObtainPairView):
    serializer_class = EmailTokenObtainPairSerializer
    permission_classes = [permissions.AllowAny]

    def post(self, request, *args, **kwargs):
        email = mask_email(request.data.get("email", "") if hasattr(request.data, "get") else "")
        logger.info("   login: attempt for %s", email)
        started = time.perf_counter()
        serializer = self.get_serializer(data=request.data)
        try:
            serializer.is_valid(raise_exception=True)
        except ValidationError:
            logger.warning("   login: rejected for %s after %.0f ms", email, (time.perf_counter() - started) * 1000)
            raise
        checked_ms = (time.perf_counter() - started) * 1000
        tokens = dict(serializer.validated_data)
        refresh_token = tokens.pop("refresh")
        update_last_login(None, serializer.user)
        response = Response(tokens, status=status.HTTP_200_OK)
        set_refresh_cookie(response, refresh_token)
        logger.info("   login: success for %s (credentials + tokens %.0f ms, total %.0f ms)", email, checked_ms, (time.perf_counter() - started) * 1000)
        return response


def set_refresh_cookie(response, token):
    response.set_cookie(
        key=settings.AUTH_REFRESH_COOKIE,
        value=token,
        max_age=int(settings.SIMPLE_JWT["REFRESH_TOKEN_LIFETIME"].total_seconds()),
        httponly=True,
        secure=settings.AUTH_REFRESH_COOKIE_SECURE,
        samesite=settings.AUTH_REFRESH_COOKIE_SAMESITE,
        path="/api/auth/",
    )


def clear_refresh_cookie(response):
    response.delete_cookie(
        key=settings.AUTH_REFRESH_COOKIE,
        path="/api/auth/",
        samesite=settings.AUTH_REFRESH_COOKIE_SAMESITE,
    )


class RefreshCookieView(GenericAPIView):
    serializer_class = TokenRefreshSerializer
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self, request, *args, **kwargs):
        refresh_token = request.COOKIES.get(settings.AUTH_REFRESH_COOKIE)
        if not refresh_token:
            logger.info("   refresh: no session cookie sent (user is signed out, or frontend and API use different hosts)")
            response = Response({"detail": "Refresh session is missing. Please sign in again."}, status=status.HTTP_401_UNAUTHORIZED)
            clear_refresh_cookie(response)
            return response
        serializer = self.get_serializer(data={"refresh": refresh_token})
        try:
            serializer.is_valid(raise_exception=True)
        except (AuthenticationFailed, InvalidToken, TokenError):
            logger.info("   refresh: session cookie is invalid or expired")
            response = Response({"detail": "Refresh session is invalid or expired. Please sign in again."}, status=status.HTTP_401_UNAUTHORIZED)
            clear_refresh_cookie(response)
            return response
        tokens = dict(serializer.validated_data)
        rotated_refresh = tokens.pop("refresh", None)
        logger.info("   refresh: session renewed")
        response = Response(tokens, status=status.HTTP_200_OK)
        if rotated_refresh:
            set_refresh_cookie(response, rotated_refresh)
        return response


class LogoutView(GenericAPIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self, request, *args, **kwargs):
        refresh_token = request.COOKIES.get(settings.AUTH_REFRESH_COOKIE)
        if refresh_token:
            try:
                RefreshToken(refresh_token).blacklist()
            except (AuthenticationFailed, InvalidToken, TokenError):
                pass
        logger.info("   logout: session ended")
        response = Response(status=status.HTTP_204_NO_CONTENT)
        clear_refresh_cookie(response)
        return response


class RegisterView(GenericAPIView):
    serializer_class = RegisterSerializer
    permission_classes = [permissions.AllowAny]

    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                result = serializer.save()
        except IntegrityError:
            return Response(
                {"email": ["An account with this email already exists. Sign in instead."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        refresh_token = result.pop("refresh")
        logger.info("   register: new account %s", mask_email(request.data.get("email", "")))
        response = Response(result, status=status.HTTP_201_CREATED)
        set_refresh_cookie(response, refresh_token)
        return response


class OwnedAuditQuerysetMixin:
    def get_queryset(self):
        queryset = super().get_queryset()
        user = self.request.user
        if user.is_staff:
            return queryset
        return queryset.filter(owner=user)


def audit_accepts_edits(audit):
    # The review/approval workflow is switched off for this version of AuditPulse:
    # users create, update, save and download audits on their own, so every audit
    # stays editable. (Kept as a function so it can be re-enabled in one place.)
    return True


class AuditViewSet(OwnedAuditQuerysetMixin, viewsets.ModelViewSet):
    serializer_class = AuditSerializer
    queryset = Audit.objects.all()
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ["client", "audit_type", "goal"]
    ordering_fields = ["created_at", "updated_at", "client", "status"]

    def get_queryset(self):
        return super().get_queryset().select_related("owner").prefetch_related("modules")

    def perform_update(self, serializer):
        if "status" in self.request.data:
            raise ValidationError({"status": "Use the submit-for-review workflow action to change audit status."})
        editable_post_approval_fields = {"delivery_data", "commercial_data"}
        approved_follow_up_update = (
            serializer.instance.status == Audit.Status.APPROVED
            and bool(self.request.data)
            and set(self.request.data.keys()).issubset(editable_post_approval_fields)
        )
        if not audit_accepts_edits(serializer.instance) and not approved_follow_up_update:
            raise ValidationError({"detail": "Audits cannot be edited while in review or after approval."})
        audit = serializer.save()
        if "website_url" in self.request.data:
            fill_missing_in_background(audit.pk)  # start the website screenshots early, so the report has them ready

    def perform_destroy(self, instance):
        attachments = [
            (evidence.attachment.storage, evidence.attachment.name)
            for evidence in instance.evidence.exclude(attachment="")
            if evidence.attachment
        ]
        with transaction.atomic():
            # Findings protect their area (so an area with findings can't be removed on its own);
            # when the whole audit goes, remove its findings first or the delete is refused.
            instance.findings.all().delete()
            instance.delete()
            for storage, name in attachments:
                transaction.on_commit(lambda storage=storage, name=name: storage.delete(name))

    @action(detail=True, methods=["post"])
    def submit_for_review(self, request, pk=None):
        audit = self.get_object()
        if audit.status not in {Audit.Status.IN_PROGRESS, Audit.Status.NEEDS_CHANGES}:
            return Response(
                {"detail": "Only an in-progress audit or an audit returned for changes can be submitted."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        missing = audit.modules.filter(required=True).exclude(status=AuditModule.Status.COMPLETE)
        if missing.exists():
            return Response(
                {"detail": "Complete every required module before submitting for review.", "missing_modules": list(missing.values_list("title", flat=True))},
                status=status.HTTP_400_BAD_REQUEST,
            )
        audit.status = Audit.Status.IN_REVIEW
        audit.review_feedback = ""
        audit.quality_checks = {}
        audit.save(update_fields=["status", "review_feedback", "quality_checks", "updated_at"])
        return Response(self.get_serializer(audit).data)

    @action(detail=True, methods=["post"])
    def quality_checks(self, request, pk=None):
        if not request.user.is_staff:
            return Response({"detail": "Only a quality reviewer can record the review checklist."}, status=status.HTTP_403_FORBIDDEN)
        audit = self.get_object()
        if audit.status != Audit.Status.IN_REVIEW:
            return Response({"detail": "Quality checks are available while an audit is in review."}, status=status.HTTP_400_BAD_REQUEST)
        checks = request.data.get("checks")
        required_checks = {
            "completeness",
            "technical_accuracy",
            "client_relevance",
            "clarity",
            "design",
            "methodology",
        }
        if not isinstance(checks, dict) or set(checks) != required_checks or any(type(value) is not bool for value in checks.values()):
            return Response(
                {"checks": "Provide a true or false value for each of the six quality review checks."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        notes = request.data.get("notes", "")
        if not isinstance(notes, str) or len(notes) > 4000:
            return Response({"notes": "Reviewer notes must be 4,000 characters or fewer."}, status=status.HTTP_400_BAD_REQUEST)
        audit.quality_checks = {
            **checks,
            "reviewer_notes": notes,
            "checked_by": request.user.get_full_name() or request.user.email or request.user.get_username(),
            "checked_at": timezone.now().isoformat(),
        }
        audit.save(update_fields=["quality_checks", "updated_at"])
        return Response(self.get_serializer(audit).data)

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        if not request.user.is_staff:
            return Response({"detail": "A quality reviewer must approve this audit."}, status=status.HTTP_403_FORBIDDEN)
        audit = self.get_object()
        if audit.status != Audit.Status.IN_REVIEW:
            return Response({"detail": "Only audits in review can be approved."}, status=status.HTTP_400_BAD_REQUEST)
        required_checks = {
            "completeness",
            "technical_accuracy",
            "client_relevance",
            "clarity",
            "design",
            "methodology",
        }
        if not required_checks.issubset(audit.quality_checks) or not all(audit.quality_checks[key] is True for key in required_checks):
            return Response(
                {"detail": "Complete and pass all six quality checks before approving this audit."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        audit.status = Audit.Status.APPROVED
        audit.approved_by = request.user
        audit.approved_at = timezone.now()
        audit.save(update_fields=["status", "approved_by", "approved_at", "updated_at"])
        return Response(self.get_serializer(audit).data)

    @action(detail=True, methods=["post"])
    def close_deal(self, request, pk=None):
        audit = self.get_object()
        commercial_data = audit.commercial_data or {}
        package = ENGAGEMENT_PACKAGES.get(commercial_data.get("package_id"))
        if package is None:
            return Response({"detail": "Select an implementation package before marking the deal won."}, status=status.HTTP_400_BAD_REQUEST)
        commercial_data.update(package)
        commercial_data.update({"status": "won", "closed_at": timezone.now().isoformat()})
        audit.commercial_data = commercial_data
        audit.save(update_fields=["commercial_data", "updated_at"])
        return Response(self.get_serializer(audit).data)

    @action(detail=True, methods=["get"])
    def warnings(self, request, pk=None):
        """Things to check before the report goes out. Warnings only: saving a version still works."""
        return Response({"warnings": build_report_warnings(self.get_object())})

    @action(detail=True, methods=["get"])
    def report(self, request, pk=None):
        audit = self.get_object()
        return render_report_pdf(snapshot_audit(audit), version_label="", audit=audit)

    @action(detail=True, methods=["get", "post"])
    def versions(self, request, pk=None):
        """GET: version history (newest first). POST {"kind": "minor"|"major", "note": ""}: save a new version."""
        audit = self.get_object()
        if request.method == "GET":
            versions = audit.versions.select_related("created_by").all()
            return Response(AuditVersionSerializer(versions, many=True).data)
        kind = request.data.get("kind", "minor")
        if kind not in {"minor", "major"}:
            return Response({"kind": "Choose either a minor or a major version."}, status=status.HTTP_400_BAD_REQUEST)
        note = str(request.data.get("note", "") or "").strip()
        if len(note) > 500:
            return Response({"note": "Version notes must be 500 characters or fewer."}, status=status.HTTP_400_BAD_REQUEST)
        with transaction.atomic():
            locked = Audit.objects.select_for_update().get(pk=audit.pk)
            latest = locked.versions.order_by("-major", "-minor").first()
            if latest is None:
                major, minor = 1, 0
            elif kind == "major":
                major, minor = latest.major + 1, 0
            else:
                major, minor = latest.major, latest.minor + 1
            version = AuditVersion.objects.create(
                audit=locked,
                major=major,
                minor=minor,
                note=note,
                snapshot=snapshot_audit(locked),
                created_by=request.user,
            )
        logger.info("   versions: saved %s for %s", version.label, locked.client)
        return Response(AuditVersionSerializer(version).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["get"], url_path=r"versions/(?P<version_id>[0-9]+)/report")
    def version_report(self, request, pk=None, version_id=None):
        audit = self.get_object()
        version = audit.versions.filter(pk=version_id).first()
        if version is None:
            return Response({"detail": "This audit version does not exist."}, status=status.HTTP_404_NOT_FOUND)
        return render_report_pdf(version.snapshot, version_label=version.label, report_date=version.created_at, audit=audit)

    @action(detail=True, methods=["post"], url_path="website-images")
    def website_images(self, request, pk=None):
        """Upload a website screenshot into a slot (home-desktop, home-mobile, page-1); replaces the one there."""
        audit = self.get_object()
        if not audit_accepts_edits(audit):
            return Response({"detail": "Audits cannot be edited while in review or after approval."}, status=status.HTTP_400_BAD_REQUEST)
        slot = str(request.data.get("slot") or "")
        upload = request.FILES.get("attachment")
        if slot not in SITE_IMAGE_SLOTS:
            return Response({"slot": "Choose homepage (desktop), homepage (mobile) or key page."}, status=status.HTTP_400_BAD_REQUEST)
        if upload is None:
            return Response({"attachment": "Choose an image to upload."}, status=status.HTTP_400_BAD_REQUEST)
        if upload.size > 10 * 1024 * 1024:
            return Response({"attachment": "Images must be 10 MB or smaller."}, status=status.HTTP_400_BAD_REQUEST)
        body = upload.read()
        ext = image_extension(body)
        if not ext:
            return Response({"attachment": "Upload a PNG or JPG image."}, status=status.HTTP_400_BAD_REQUEST)
        if website_module(audit) is None:
            return Response({"detail": "This audit has no modules to attach images to."}, status=status.HTTP_400_BAD_REQUEST)
        evidence = save_slot(audit, slot, body, ext, request.user, uploaded=True)
        logger.info("   site images: %s uploaded for %s", slot, audit.client)
        return Response(EvidenceSerializer(evidence, context={"request": request}).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="capture-images")
    def capture_images(self, request, pk=None):
        """Screenshot the client's website and save the images as evidence (replaces the previous capture)."""
        audit = self.get_object()
        module = website_module(audit)
        if module is None:
            return Response({"detail": "This audit has no modules to attach images to."}, status=status.HTTP_400_BAD_REQUEST)
        uploaded_slots = {slot_of(item) for item in site_images(audit) if is_uploaded(item)}
        try:
            result = capture_site(audit.website_url)
        except CaptureError as error:
            return Response({"detail": str(error)}, status=status.HTTP_400_BAD_REQUEST)
        if not result["images"]:
            reason = (
                "The website could not be opened from our server."
                if not result["site"]["reachable"]
                else "The screenshot service did not respond in time."
            )
            return Response(
                {"detail": f"Could not capture images. {reason} Try again in a minute, or upload images as evidence."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            # screenshots the team uploaded are kept; only automatic ones are replaced
            old = [item for item in site_images(audit) if not is_uploaded(item)]
            for item in old:
                storage, name = item.attachment.storage, item.attachment.name
                item.delete()
                transaction.on_commit(lambda storage=storage, name=name: storage.delete(name))
            for image in result["images"]:
                if image["slot"] in uploaded_slots:
                    continue
                evidence = Evidence(
                    audit=audit,
                    module=module,
                    label=image["caption"][:180],
                    source_url=image["source_url"][:1000],
                    notes=CAPTURE_NOTE,
                    added_by=request.user,
                )
                evidence.attachment.save(f"{CAPTURE_PREFIX}{image['slot']}.{image['ext']}", ContentFile(image["body"]), save=False)
                evidence.save()
        logger.info("   capture: saved %s image(s) for %s, replaced %s", len(result["images"]), audit.client, len(old))

        evidence = audit.evidence.select_related("module", "added_by").all()
        counts = {}
        for item in evidence:
            counts[item.module.key] = counts.get(item.module.key, 0) + 1
        saved = len(result["images"])
        message = f"Captured {saved} website image{'s' if saved != 1 else ''}."
        if result["missed"]:
            message += f" Not ready in time: {', '.join(caption.split(' · ', 1)[-1] for caption in result['missed'])}."
        return Response({
            "captured": saved,
            "missed": result["missed"],
            "message": message,
            "evidence": EvidenceSerializer(evidence, many=True, context={"request": request}).data,
            "evidence_counts": counts,
        }, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"])
    def request_changes(self, request, pk=None):
        if not request.user.is_staff:
            return Response({"detail": "A quality reviewer must request changes."}, status=status.HTTP_403_FORBIDDEN)
        audit = self.get_object()
        if audit.status != Audit.Status.IN_REVIEW:
            return Response({"detail": "Only audits in review can be returned for changes."}, status=status.HTTP_400_BAD_REQUEST)
        feedback = request.data.get("feedback", "").strip()
        if not feedback:
            return Response({"feedback": ["Explain what needs to change before returning this audit."]}, status=status.HTTP_400_BAD_REQUEST)
        audit.status = Audit.Status.NEEDS_CHANGES
        audit.review_feedback = feedback
        audit.quality_checks = {}
        audit.approved_by = None
        audit.approved_at = None
        audit.save(update_fields=["status", "review_feedback", "quality_checks", "approved_by", "approved_at", "updated_at"])
        return Response(self.get_serializer(audit).data)

    @action(detail=True, methods=["post"])
    def share(self, request, pk=None):
        audit = self.get_object()
        if audit.share_token is None or not audit.share_code:
            if audit.share_token is None:
                audit.share_token = uuid4()
                audit.shared_at = timezone.now()
            audit.assign_share_code()
            audit.save(update_fields=["share_token", "shared_at", "share_code", "updated_at"])
        return Response({
            "token": audit.share_token,
            "code": audit.share_code,
            "report_url": request.build_absolute_uri(reverse("report_by_code", kwargs={"code": audit.share_code})),
            "pdf_url": request.build_absolute_uri(reverse("report_pdf_by_code", kwargs={"code": audit.share_code})),
            "shared_at": audit.shared_at,
            "message": "The audit is ready for secure client sharing.",
        })

    @action(detail=True, methods=["post"])
    def revoke_share(self, request, pk=None):
        audit = self.get_object()
        if audit.share_token is None:
            return Response({"detail": "This audit does not have an active share link."}, status=status.HTTP_400_BAD_REQUEST)
        audit.share_token = None
        audit.share_code = None
        audit.shared_at = None
        audit.save(update_fields=["share_token", "share_code", "shared_at", "updated_at"])
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=["get"])
    def review_queue(self, request):
        queryset = self.get_queryset().filter(status=Audit.Status.IN_REVIEW)
        return Response(self.get_serializer(queryset, many=True).data)


class ModuleViewSet(OwnedAuditQuerysetMixin, viewsets.ModelViewSet):
    serializer_class = AuditModuleSerializer
    http_method_names = ["get", "patch", "head", "options"]

    def get_queryset(self):
        queryset = AuditModule.objects.select_related("audit").prefetch_related("evidence")
        queryset = queryset.filter(audit__owner=self.request.user)
        if self.request.user.is_staff:
            queryset = AuditModule.objects.select_related("audit").prefetch_related("evidence")
        audit_id = self.request.query_params.get("audit")
        if audit_id:
            queryset = queryset.filter(audit_id=audit_id)
        return queryset

    def perform_update(self, serializer):
        if not audit_accepts_edits(serializer.instance.audit):
            raise ValidationError({"detail": "Modules cannot be edited while the audit is in review or approved."})
        serializer.save()


class AuditScopedViewSetMixin:
    def get_queryset(self):
        queryset = super().get_queryset().select_related("audit", "audit__owner")
        if self.request.user.is_staff:
            owned = queryset
        else:
            owned = queryset.filter(audit__owner=self.request.user)
        audit_id = self.request.query_params.get("audit")
        return owned.filter(audit_id=audit_id) if audit_id else owned

    def perform_create(self, serializer):
        audit = serializer.validated_data["audit"]
        if not self.request.user.is_staff and audit.owner_id != self.request.user.id:
            raise ValidationError({"audit": "You do not have access to this audit."})
        if not audit_accepts_edits(audit):
            raise ValidationError({"audit": "Findings and evidence cannot be changed while the audit is in review or approved."})
        serializer.save(**self.get_create_kwargs())

    def perform_update(self, serializer):
        if not audit_accepts_edits(serializer.instance.audit):
            raise ValidationError({"detail": "Findings and evidence cannot be changed while the audit is in review or approved."})
        serializer.save()

    def perform_destroy(self, instance):
        if not audit_accepts_edits(instance.audit):
            raise ValidationError({"detail": "Findings and evidence cannot be changed while the audit is in review or approved."})
        instance.delete()

    def get_create_kwargs(self):
        return {}


class EvidenceViewSet(AuditScopedViewSetMixin, viewsets.ModelViewSet):
    serializer_class = EvidenceSerializer
    http_method_names = ["get", "post", "delete", "head", "options"]
    queryset = Evidence.objects.all()

    def get_create_kwargs(self):
        return {"added_by": self.request.user}

    @action(detail=True, methods=["get"])
    def download(self, request, pk=None):
        evidence = self.get_object()
        if not evidence.attachment:
            return Response({"detail": "This evidence item has no uploaded file."}, status=status.HTTP_404_NOT_FOUND)
        return FileResponse(
            evidence.attachment.open("rb"),
            as_attachment=True,
            filename=evidence.attachment.name.rsplit("/", 1)[-1],
            content_type="application/octet-stream",
        )


class FindingViewSet(AuditScopedViewSetMixin, viewsets.ModelViewSet):
    serializer_class = FindingSerializer
    queryset = Finding.objects.all()


@api_view(["GET"])
@permission_classes([permissions.AllowAny])
def shared_audit(request, token):
    audit = Audit.objects.filter(share_token=token).prefetch_related("findings__module").first()
    if audit is None:
        return Response({"detail": "This client audit link is invalid or no longer active."}, status=status.HTTP_404_NOT_FOUND)
    return Response(SharedAuditSerializer(audit).data)


PRIORITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}
PRIORITY_LABELS = {"critical": "Critical", "high": "High", "medium": "Medium", "low": "Low"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg"}


def is_image_attachment(attachment):
    return bool(attachment) and os.path.splitext(attachment.name)[1].lower() in IMAGE_EXTENSIONS


def display_name(user):
    if user is None:
        return ""
    return user.get_full_name() or user.email or user.get_username()


PHASE_END_DAY = {"Days 1\u201330": 30, "Days 31\u201360": 60, "Days 61\u201390": 90}


def first_number(text):
    """'2,390' -> 2390.0, 'Under 0.8s' -> 0.8; None when there is no number."""
    import re

    match = re.search(r"-?\d[\d,]*(?:\.\d+)?", str(text or ""))
    return float(match.group().replace(",", "")) if match else None


def kpi_days(kpi):
    """Deadline of a target in days: the timeframe chosen in the app, or '... 60 days' written in its unit."""
    import re

    if str(kpi.get("timeframe") or "") in {"30", "60", "90"}:
        return int(kpi["timeframe"])
    match = re.search(r"(\d+)\s*days?", str(kpi.get("unit") or ""), re.IGNORECASE)
    return int(match.group(1)) if match else None


def build_report_warnings(audit):
    """Things to check before a report goes out (warnings only, saving still works). Agreed with the marketing team."""
    warnings = []

    def warn(step, text):
        warnings.append({"step": step, "text": text})

    # 4. Scope fields left empty
    scope = audit.scope_data or {}
    missing = [label for label, ok in (("target markets", str(scope.get("target_markets") or "").strip()),
                                       ("tools used", scope.get("tools_used") or str(scope.get("tools_other") or "").strip()),
                                       ("date range", scope.get("date_from") and scope.get("date_to"))) if not ok]
    if missing:
        warn("Client profile", f"Scope & Method is missing the {', '.join(missing)}.")

    findings = list(audit.findings.select_related("module").all())
    for module in audit.modules.prefetch_related("evidence").all():
        module_findings = [finding for finding in findings if finding.module_id == module.id]
        info = effective_score(module.key, module.assessment_score, module.checks, module_findings, module.not_covered, module.score_manual)
        notes = (module.assessment_notes or "").strip()
        empty = info["score"] is None and not module_findings and not notes and not module.evidence.exists()
        if module.not_covered or empty:
            # 7. Not covered with no reason (an empty area shows as "Not covered" in the report)
            if not (module.not_covered_reason or "").strip():
                warn("Assessment", f"{module.title}: shows as not covered, but has no reason. Add a score and notes, or tick \"Not covered\" and give a reason.")
            continue
        # 2. Findings but no score
        if module_findings and info["score"] is None:
            warn("Assessment", f"{module.title}: has {len(module_findings)} finding{'s' if len(module_findings) != 1 else ''} but no score. Tick its score checks or type a score.")
        # 3. Scored below 70 with no findings
        if info["score"] is not None and info["score"] < 70 and not module_findings:
            warn("Findings", f"{module.title}: scored {info['score']}/100 but has no findings, so its gaps won't reach the roadmap.")

    roadmap = audit.roadmap_data or {}
    kpis = [kpi for kpi in roadmap.get("kpis", []) if isinstance(kpi, dict)]
    for kpi in kpis:
        # 1. Target on the wrong side of the baseline
        baseline, target = first_number(kpi.get("baseline")), first_number(kpi.get("target"))
        if baseline is None or target is None:
            continue
        lower_better = kpi.get("direction") == "lower"
        if (lower_better and target > baseline) or (not lower_better and target < baseline):
            better = "lower" if lower_better else "higher"
            warn("Roadmap", f"Target \"{kpi.get('name', '')}\": the target ({kpi.get('target')}) is {'above' if lower_better else 'below'} "
                            f"today's figure ({kpi.get('baseline')}), but {better} is better. Check the numbers or the direction.")
    by_name = {str(kpi.get("name", "")).strip(): kpi for kpi in kpis}
    for item in roadmap.get("items", []):
        if not isinstance(item, dict) or not str(item.get("title", "")).strip():
            continue
        title = item["title"].strip()
        # 5. Action with no owner or outcome
        gaps = [label for label, value in (("owner", item.get("owner")), ("expected outcome", item.get("description"))) if not str(value or "").strip()]
        if gaps:
            warn("Roadmap", f"Action \"{title}\": no {' or '.join(gaps)}.")
        # 6. Action timing later than its target's deadline
        kpi = by_name.get(str(item.get("kpi") or "").strip())
        end_day, due = PHASE_END_DAY.get(item.get("phase")), kpi_days(kpi) if kpi else None
        if kpi and end_day and due and end_day > due:
            warn("Roadmap", f"Action \"{title}\" is planned for {item.get('phase', '').lower()}, but its target \"{kpi.get('name')}\" is due in {due} days.")
    return warnings


def module_score_snapshot(module, findings):
    """Score fields for the report: the shown score (checks or typed, capped if needed) and each check's result."""
    module_findings = [finding for finding in findings if finding.module_id == module.id]
    info = effective_score(module.key, module.assessment_score, module.checks, module_findings, module.not_covered, module.score_manual)
    checks = as_list(module.key, module.checks)
    return {
        "assessment_score": info["score"],
        "score_source": info["source"],
        "score_base": info["base"],
        "score_capped": info["capped"],
        "urgency": module.urgency,
        # shown only once something is ticked, so untouched default checks stay out of the report
        "checks": checks if not module.not_covered and any(item.get("result") for item in checks) else [],
    }


def snapshot_audit(audit):
    """Freeze everything the report needs, so a saved version never changes later."""
    modules = list(audit.modules.prefetch_related("evidence").all())
    findings = list(audit.findings.select_related("module").all())
    return {
        "client": audit.client,
        "audit_type": audit.audit_type,
        "report_title": audit.report_title,
        "report_description": audit.report_description,
        "goal": audit.goal,
        "contact_email": audit.contact_email,
        "website_url": audit.website_url,
        "industry": audit.industry,
        "audit_category": audit.audit_category,
        "team_assignments": audit.team_assignments or {},
        "client_assets": audit.client_assets or [],
        "roadmap_data": audit.roadmap_data or {},
        "scope_data": audit.scope_data or {},
        "research_data": audit.research_data or {},
        "delivery_data": audit.delivery_data or {},
        "commercial_data": audit.commercial_data or {},
        "owner_name": display_name(audit.owner),
        "created_at": audit.created_at.isoformat() if audit.created_at else None,
        "updated_at": audit.updated_at.isoformat() if audit.updated_at else None,
        "modules": [
            {
                "key": module.key,
                "title": module.title,
                "category": module.category,
                "status": module.status,
                **module_score_snapshot(module, findings),
                "assessment_notes": module.assessment_notes,
                "benchmark_notes": module.benchmark_notes,
                "not_covered": module.not_covered,
                "not_covered_reason": module.not_covered_reason,
                "evidence": [
                    {
                        "id": item.id,
                        "finding_id": item.finding_id,
                        "is_image": is_image_attachment(item.attachment),
                        "label": item.label,
                        "source_url": item.source_url,
                        "notes": item.notes,
                        "attachment_name": os.path.basename(item.attachment.name) if item.attachment else "",
                    }
                    for item in module.evidence.all()
                ],
            }
            for module in modules
        ],
        "findings": [
            {
                "id": finding.id,
                "module_key": finding.module.key,
                "module_title": finding.module.title,
                "title": finding.title,
                "problem": finding.problem,
                "why_it_matters": finding.why_it_matters,
                "evidence": finding.evidence,
                "impact": finding.impact,
                "recommendation": finding.recommendation,
                "strategic_opportunity": finding.strategic_opportunity,
                "priority": finding.priority,
                "status": finding.status,
                "owner_name": finding.owner_name,
                "due_date": finding.due_date.isoformat() if finding.due_date else None,
                "created_at": finding.created_at.isoformat() if finding.created_at else "",
            }
            for finding in findings
        ],
    }


class ReportFinding(SimpleNamespace):
    def get_priority_display(self):
        return PRIORITY_LABELS.get(self.priority, str(self.priority).title())


def build_pdf_context(snapshot, version_label="", report_date=None, load_images=True, captures=None):
    """Everything the PDF shows, worked out from a snapshot (the live audit or a saved version).

    The HTML report uses the same data (load_images=False: it shows pictures by link, so no image files are read).
    captures: the audit's current website screenshots (site_images). They are always the latest ones,
    also for older versions, and replace the screenshots stored in the snapshot.
    """
    client = snapshot.get("client") or "Client"
    # the report's main heading: the auditor's report title, or the audit type when it was left empty
    audit_type = (snapshot.get("report_title") or "").strip() or nice_title(snapshot.get("audit_type") or "Digital audit")
    team = snapshot.get("team_assignments") or {}
    findings = sorted(
        (ReportFinding(**finding) for finding in snapshot.get("findings", [])),
        key=lambda finding: (PRIORITY_ORDER.get(finding.priority, 2), finding.created_at or ""),
    )
    modules = snapshot.get("modules", [])

    # Evidence pictures still on file (a saved version keeps the ids; deleted pictures are skipped)
    image_ids = [item["id"] for module in modules for item in module.get("evidence", []) if item.get("is_image") and item.get("id")] if load_images else []
    stored = {item.id: item for item in Evidence.objects.filter(pk__in=image_ids)} if image_ids else {}
    readers = {}

    def reader_for(evidence_id):
        if evidence_id not in readers:
            item = stored.get(evidence_id)
            data = b""
            if item is not None and is_image_attachment(item.attachment):
                try:
                    with item.attachment.open("rb") as handle:
                        data = handle.read()
                except (FileNotFoundError, OSError, ValueError):
                    data = b""
            readers[evidence_id] = image_reader(data) if data else None
        return readers[evidence_id]

    # Current website screenshots (uploaded or cached automatic ones), grouped by area
    live_captures = {}
    for item in captures or []:
        reader = None
        if load_images:
            try:
                with item.attachment.open("rb") as handle:
                    reader = image_reader(handle.read())
            except (FileNotFoundError, OSError, ValueError):
                reader = None
            if reader is None:
                continue
        live_captures.setdefault(item.module.key, []).append(
            {"reader": reader, "label": item.label, "notes": "", "home_desktop": slot_of(item) == "home-desktop"})

    areas, scorecard, not_covered = [], [], []
    cover_image = None
    screenshot_total = 0
    covered_modules = []
    for module in modules:
        key = module.get("key")
        module_findings = [finding for finding in findings if finding.module_key == key]
        notes = (module.get("assessment_notes") or "").strip()
        # Not covered: marked so by the auditor, or nothing at all was recorded for it.
        # Such areas appear only in the scorecard, and stay off the cover, the overall score and the areas count.
        empty = module.get("assessment_score") is None and not module_findings and not notes and not module.get("evidence")
        if module.get("not_covered") or empty:
            reason = (module.get("not_covered_reason") or "").strip() if module.get("not_covered") else ""
            not_covered.append({"title": module.get("title", ""), "reason": reason})
            scorecard.append({"title": module.get("title", ""), "score": None, "finding_count": 0, "top_priority": None,
                              "not_covered": True, "reason": reason})
            continue
        covered_modules.append(module)
        images = []
        finding_images = {}  # finding id -> pictures shown right under that finding
        for item in sorted((item for item in module.get("evidence", []) if item.get("is_image") and item.get("finding_id")), key=lambda item: item["id"]):
            reader = reader_for(item["id"]) if load_images else None
            if reader is not None or not load_images:
                finding_images.setdefault(item["finding_id"], []).append({"id": item["id"], "reader": reader, "label": item.get("label", ""), "notes": item.get("notes", "")})
        # Website screenshots first, then the team's own pictures
        pictures = sorted(
            (item for item in module.get("evidence", []) if item.get("is_image") and item.get("id") and not item.get("finding_id")
             and not (captures is not None and str(item.get("attachment_name", "")).startswith(CAPTURE_PREFIX))),
            key=lambda item: (not str(item.get("attachment_name", "")).startswith(CAPTURE_PREFIX), item["id"]),
        )
        if load_images:
            for capture in live_captures.get(key, []):
                images.append(capture)
                if cover_image is None and capture["home_desktop"]:
                    cover_image = capture["reader"]
        for item in pictures:
            reader = reader_for(item["id"])
            if reader is None:
                continue
            images.append({"reader": reader, "label": item.get("label", ""), "notes": item.get("notes", "") if item.get("notes") != CAPTURE_NOTE else ""})
            if cover_image is None and str(item.get("attachment_name", "")).startswith(f"{CAPTURE_PREFIX}home-desktop"):
                cover_image = reader
        top = module_findings[0].priority if module_findings else None
        # "Most urgent" chosen by the auditor wins; "none" shows a dash
        urgency = module.get("urgency") or ""
        shown_top = None if urgency == "none" else (urgency if urgency in PRIORITY_ORDER else top)
        score = module.get("assessment_score")
        scorecard.append({"title": module.get("title", ""), "score": score, "finding_count": len(module_findings),
                          "top_priority": shown_top if shown_top in PRIORITY_ORDER else None, "not_covered": False, "reason": ""})
        benchmark = (module.get("benchmark_notes") or "").strip()
        screenshot_total += len(images) + sum(len(pictures) for pictures in finding_images.values())
        areas.append({
            "key": key,
            "title": module.get("title", ""),
            "score": score,
            "notes": notes,
            "benchmark": benchmark,
            "checks": [{"label": item.get("label", ""), "result": item.get("result", ""), "result_label": CHECK_LABELS.get(item.get("result"), "Not checked")}
                       for item in module.get("checks") or []],
            "score_capped": bool(module.get("score_capped")),
            "score_source": module.get("score_source"),
            "score_base": module.get("score_base"),
            "findings": [
                {
                    "priority": finding.priority if finding.priority in PRIORITY_ORDER else "medium",
                    "title": finding.title,
                    "problem": (finding.problem or "").strip(),
                    "evidence": (finding.evidence or "").strip(),
                    "impact": (finding.impact or "").strip(),
                    "why": (finding.why_it_matters or "").strip(),
                    "action": (finding.recommendation or "").strip(),
                    "images": finding_images.get(getattr(finding, "id", None), []),
                }
                for finding in module_findings
            ],
            "images": images,
            "best_rank": PRIORITY_ORDER.get(top, 9) if top else 9,
        })

    # Top opportunities: the 3 areas with the most urgent findings, with the real priority mix
    ranked = sorted((area for area in areas if area["findings"]), key=lambda area: (area["best_rank"], -len(area["findings"])))[:3]
    opportunities = []
    for area in ranked:
        mix = []
        for key in PRIORITY_ORDER:
            count = sum(1 for finding in area["findings"] if finding["priority"] == key)
            if count:
                mix.append(f"{count} {PRIORITY_LABELS.get(key, key.title()).replace(' Priority', '')}")
        opportunities.append({"key": area["key"], "title": area["title"], "desc": area["findings"][0]["title"], "priority": area["findings"][0]["priority"],
                              "count": len(area["findings"]), "mix": " · ".join(mix)})

    scored = [module.get("assessment_score") for module in covered_modules if module.get("assessment_score") is not None]
    average = round(sum(scored) / len(scored)) if scored else None
    urgent = sum(1 for finding in findings if finding.priority in {"critical", "high"})
    evidence_total = sum(len(module.get("evidence", [])) for module in covered_modules)
    unscored = len(covered_modules) - len(scored)
    stats = [
        ("Overall score", str(average) if average is not None else "—", pdf_score_pill(average),
         f"Average of the {len(scored)} scored area{'s' if len(scored) != 1 else ''}" if scored else "No areas scored yet"),
        ("Areas reviewed", str(len(covered_modules)), None, f"{len(scored)} scored" + (f", {unscored} not scored" if unscored else "")),
        ("Findings", str(len(findings)), None, ""),
        ("Critical & high", str(urgent), ("Act first", PDF_DANGER, PDF_WHITE) if urgent else None, ""),
        ("Evidence items", str(evidence_total), None, f"{screenshot_total} screenshot{'s' if screenshot_total != 1 else ''} shown in this report"),
    ]

    roadmap_data = snapshot.get("roadmap_data") or {}
    groups = {}
    for item in roadmap_data.get("items", []):
        if item.get("title"):
            groups.setdefault(item.get("phase") or "Next steps", []).append(item)
    ordered = PHASE_ORDER + [phase for phase in groups if phase not in PHASE_ORDER]
    roadmap = []
    if groups:
        for phase in ordered:
            items = groups.get(phase, [])
            heading, title = PHASE_TITLES.get(phase, (phase, "Next Steps"))
            roadmap.append({
                "heading": heading, "title": title,
                "items": [{"title": item.get("title", ""), "detail": (item.get("description") or "").strip(), "owner": (item.get("owner") or "").strip()} for item in items],
            })
    kpis = [
        {"name": kpi.get("name") or "KPI", "baseline": str(kpi.get("baseline") or "—"), "target": str(kpi.get("target") or "—"), "unit": str(kpi.get("unit") or "").strip()}
        for kpi in roadmap_data.get("kpis", [])
    ]
    competitors = [
        {"name": str(asset.get("label", "")).strip(), "url": str(asset.get("url") or "").strip(), "notes": str(asset.get("notes") or "").strip()}
        for asset in snapshot.get("client_assets", []) or []
        if isinstance(asset, dict) and asset.get("category") == "Competitor" and str(asset.get("label", "")).strip()
    ]

    website = (snapshot.get("website_url") or "").strip()
    if not website.startswith(("http://", "https://")):
        website = ""
    domain = website.split("//", 1)[-1].split("/", 1)[0].removeprefix("www.") if website else ""
    include_summary = bool((snapshot.get("delivery_data") or {}).get("include_summary"))
    summary_modules = [{"title": area["title"], "finding_count": len(area["findings"]), "best_rank": area["best_rank"]} for area in areas]
    summary = build_report_summary(client, audit_type, summary_modules or modules, findings, average) if include_summary and modules else ""

    scope_data = snapshot.get("scope_data") or {}
    tools = [str(tool) for tool in scope_data.get("tools_used") or [] if str(tool).strip()]
    if str(scope_data.get("tools_other") or "").strip():
        tools.append(str(scope_data["tools_other"]).strip())

    def nice_date(value):
        try:
            return date.fromisoformat(str(value)).strftime("%d %b %Y")
        except ValueError:
            return ""

    date_from, date_to = nice_date(scope_data.get("date_from")), nice_date(scope_data.get("date_to"))
    scope = {
        "markets": str(scope_data.get("target_markets") or "").strip(),
        "tools": tools,
        "date_range": f"{date_from} – {date_to}" if date_from and date_to else "",
        "areas": [module.get("title", "") for module in covered_modules],
        "not_covered": not_covered,
    }

    research_data = snapshot.get("research_data") or {}
    research = {}
    for section in ("crawl", "backlinks"):
        values = {key: str(value).strip() for key, value in (research_data.get(section) or {}).items() if str(value or "").strip()}
        if values:
            research[section] = values
    keyword_data = research_data.get("keywords") or {}
    movers = [row for row in keyword_data.get("movers") or [] if isinstance(row, dict) and str(row.get("item") or "").strip()]
    rankings = [row for row in keyword_data.get("rankings") or [] if isinstance(row, dict) and str(row.get("keyword") or "").strip()]
    if movers or rankings or str(keyword_data.get("notes") or "").strip():
        research["keywords"] = {"movers": movers, "rankings": rankings, "notes": str(keyword_data.get("notes") or "").strip()}

    covered_titles = [module.get("title", "") for module in covered_modules]
    return {
        "client": client,
        "audit_type": audit_type,
        "description": str(snapshot.get("report_description") or "").strip(),
        "industry": str(snapshot.get("industry") or "").strip(),
        "cover_sub": " • ".join(covered_titles[:4]) + (f" • +{len(covered_titles) - 4} more" if len(covered_titles) > 4 else ""),
        "scope": scope,
        "research": research,
        "website": website,
        "domain": domain,
        "initials": "".join(word[:1] for word in client.split()[:2]).upper() or "AP",
        "goal": (snapshot.get("goal") or "").strip(),
        "summary": summary,
        "report_date": timezone.localtime(report_date or timezone.now()),
        "version_label": version_label,
        "creator": team.get("creator_name") or snapshot.get("owner_name") or "",
        "manager": team.get("reporting_manager", ""),
        "owner_name": team.get("creator_name") or snapshot.get("owner_name") or "AuditPulse",
        "reporting_manager": team.get("reporting_manager", ""),
        "findings": findings,
        "cover_image": cover_image,
        "opportunities": opportunities,
        "areas": areas,
        "stats": stats,
        "scorecard": scorecard,
        "roadmap": roadmap,
        "kpis": kpis,
        "competitors": competitors,
        "app_url": getattr(settings, "AUDITPULSE_APP_URL", "https://auditpulse.vestaging.in/"),
        "ve_url": "https://www.virtualemployee.com/",
    }


def render_report_pdf(snapshot, version_label="", report_date=None, audit=None):
    """The PDF report, laid out like the HTML client report (A4 landscape, no browser needed).

    Only the audit's own modules are included and findings are ordered Critical -> High -> Medium -> Low.
    """
    started = time.perf_counter()
    captures = None
    if audit is not None:
        fill_missing(audit)  # first time only: take and save (cache) the website screenshots for this audit
        captures = site_images(audit)
    context = build_pdf_context(snapshot, version_label, report_date, captures=captures)
    logger.info("   report: building PDF for %s%s", context["client"], f" ({version_label})" if version_label else "")
    pdf = build_pdf(context)
    filename = f"{slugify(context['client']) or 'client'}-audit-report{('-' + version_label.lower().replace('.', '-')) if version_label else ''}.pdf"
    logger.info("   report: PDF ready in %.0f ms (%d KB)", (time.perf_counter() - started) * 1000, len(pdf) // 1024)
    return FileResponse(BytesIO(pdf), as_attachment=True, filename=filename, content_type="application/pdf")


def build_audit_report(audit):
    """Report for the audit as it is right now (the working copy)."""
    return render_report_pdf(snapshot_audit(audit), version_label="", audit=audit)


def build_legacy_audit_report(audit):
    buffer = BytesIO()
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(
        name="FieldnotesTitle", parent=styles["Title"], fontName="Helvetica-Bold",
        fontSize=25, leading=30, textColor=colors.HexColor("#172236"), alignment=TA_CENTER,
        spaceAfter=8,
    ))
    styles.add(ParagraphStyle(
        name="FieldnotesSection", parent=styles["Heading2"], fontName="Helvetica-Bold",
        fontSize=14, leading=18, textColor=colors.HexColor("#172236"), spaceBefore=18, spaceAfter=8,
    ))
    styles.add(ParagraphStyle(
        name="FieldnotesBody", parent=styles["BodyText"], fontName="Helvetica",
        fontSize=9, leading=14, textColor=colors.HexColor("#475467"),
    ))
    styles.add(ParagraphStyle(
        name="FieldnotesMeta", parent=styles["BodyText"], fontName="Helvetica",
        fontSize=8, leading=12, textColor=colors.HexColor("#667085"),
    ))
    doc = SimpleDocTemplate(
        buffer, pagesize=A4, rightMargin=20 * mm, leftMargin=20 * mm,
        topMargin=22 * mm, bottomMargin=20 * mm, title=f"{audit.client} - AuditPulse report",
        author="AuditPulse",
    )
    story = [
        Table([[Paragraph("<b>AUDITPULSE</b>", styles["FieldnotesBody"]), Paragraph("CONFIDENTIAL CLIENT REPORT", styles["FieldnotesMeta"])]], colWidths=[85 * mm, 80 * mm], style=TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F5F7FA")),
            ("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#DDE4EE")),
            ("ALIGN", (1, 0), (1, 0), "RIGHT"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 10),
            ("RIGHTPADDING", (0, 0), (-1, -1), 10),
            ("TOPPADDING", (0, 0), (-1, -1), 8),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ])),
        Spacer(1, 18),
        Paragraph("APPROVED DIGITAL AUDIT", styles["FieldnotesMeta"]),
        Spacer(1, 5),
        Paragraph(escape(audit.client), styles["FieldnotesTitle"]),
        Paragraph(escape(audit.audit_type), styles["FieldnotesBody"]),
        Spacer(1, 10),
        HRFlowable(width="100%", thickness=1.2, color=colors.HexColor("#2563EB")),
    ]
    summary = [
        [
            Paragraph("<b>STATUS</b>", styles["FieldnotesMeta"]),
            Paragraph("<b>OWNER</b>", styles["FieldnotesMeta"]),
            Paragraph("<b>REVIEWER</b>", styles["FieldnotesMeta"]),
            Paragraph("<b>APPROVED</b>", styles["FieldnotesMeta"]),
        ],
        [
            Paragraph("Quality approved", styles["FieldnotesBody"]),
            Paragraph(escape(audit.owner.get_full_name() or audit.owner.email or audit.owner.get_username()), styles["FieldnotesBody"]),
            Paragraph(escape(audit.approved_by.get_full_name() or audit.approved_by.email or audit.approved_by.get_username()) if audit.approved_by else "Reviewer", styles["FieldnotesBody"]),
            Paragraph(timezone.localtime(audit.approved_at or audit.updated_at).strftime("%b %d, %Y"), styles["FieldnotesBody"]),
        ],
    ]
    summary_table = Table(summary, colWidths=[38 * mm, 45 * mm, 45 * mm, 42 * mm])
    summary_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#172236")),
        ("BACKGROUND", (0, 1), (-1, -1), colors.HexColor("#F8FAFC")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#DDE4EE")),
        ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#DDE4EE")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 9),
        ("RIGHTPADDING", (0, 0), (-1, -1), 9),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    story.extend([Spacer(1, 10), summary_table])
    if audit.goal:
        story.extend([
            Paragraph("Audit objectives", styles["FieldnotesSection"]),
            Paragraph(escape(audit.goal).replace("\n", "<br/>"), styles["FieldnotesBody"]),
        ])
    modules = list(audit.modules.all())
    scored_modules = [module for module in modules if module.assessment_score is not None]
    evidence_count = sum(module.evidence.count() for module in modules)
    priority_order = {
        Finding.Priority.CRITICAL: 0,
        Finding.Priority.HIGH: 1,
        Finding.Priority.MEDIUM: 2,
        Finding.Priority.LOW: 3,
    }
    findings = sorted(
        audit.findings.select_related("module").all(),
        key=lambda finding: (priority_order[finding.priority], finding.created_at),
    )
    if scored_modules or findings:
        average_score = round(sum(module.assessment_score for module in scored_modules) / len(scored_modules)) if scored_modules else None
        story.append(Paragraph("Executive diagnostic summary", styles["FieldnotesSection"]))
        summary_parts = []
        if average_score is not None:
            summary_parts.append(f"Average health across {len(scored_modules)} scored modules: <b>{average_score}/100</b>.")
        summary_parts.append(f"The audit contains <b>{len(findings)} finding(s)</b> supported by <b>{evidence_count} evidence item(s)</b>.")
        story.append(Paragraph(" ".join(summary_parts), styles["FieldnotesBody"]))
        metric_rows = [[
            Paragraph("<b>HEALTH SCORE</b><br/>" + (f"<font size='16'>{average_score}/100</font>" if average_score is not None else "Not scored"), styles["FieldnotesBody"]),
            Paragraph(f"<b>KEY FINDINGS</b><br/><font size='16'>{len(findings)}</font>", styles["FieldnotesBody"]),
            Paragraph(f"<b>EVIDENCE ITEMS</b><br/><font size='16'>{evidence_count}</font>", styles["FieldnotesBody"]),
        ]]
        metric_table = Table(metric_rows, colWidths=[55 * mm, 55 * mm, 55 * mm])
        metric_table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#EFF6FF")),
            ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#BFDBFE")),
            ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#BFDBFE")),
            ("LEFTPADDING", (0, 0), (-1, -1), 10),
            ("RIGHTPADDING", (0, 0), (-1, -1), 10),
            ("TOPPADDING", (0, 0), (-1, -1), 9),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
        ]))
        story.extend([Spacer(1, 10), metric_table])
        for finding in findings[:3]:
            story.extend([
                Spacer(1, 5),
                Paragraph(
                    f"<b>{escape(finding.get_priority_display())} · {escape(finding.title)}:</b> "
                    f"{escape(finding.problem or finding.why_it_matters or finding.recommendation)}",
                    styles["FieldnotesBody"],
                ),
            ])
    if audit.contact_email or audit.website_url or audit.industry:
        profile = [
            f"<b>Website:</b> {escape(audit.website_url)}" if audit.website_url else "",
            f"<b>Primary contact:</b> {escape(audit.contact_email)}" if audit.contact_email else "",
            f"<b>Industry:</b> {escape(audit.industry)}" if audit.industry else "",
            f"<b>Audit category:</b> {escape(audit.audit_category)}" if audit.audit_category else "",
        ]
        story.extend([
            Paragraph("Client profile", styles["FieldnotesSection"]),
            Paragraph("<br/>".join(value for value in profile if value), styles["FieldnotesBody"]),
        ])
    story.append(Paragraph("Audit coverage", styles["FieldnotesSection"]))
    module_rows = [[
        Paragraph("<b>MODULE</b>", styles["FieldnotesMeta"]),
        Paragraph("<b>STATUS</b>", styles["FieldnotesMeta"]),
        Paragraph("<b>EVIDENCE</b>", styles["FieldnotesMeta"]),
    ]]
    for module in modules:
        evidence = list(module.evidence.all())
        module_rows.append([
            Paragraph(escape(module.title), styles["FieldnotesBody"]),
            Paragraph(escape(module.get_status_display()), styles["FieldnotesBody"]),
            Paragraph(str(len(evidence)), styles["FieldnotesBody"]),
        ])
    module_table = Table(module_rows, colWidths=[92 * mm, 40 * mm, 33 * mm], repeatRows=1)
    module_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EAF1FB")),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#DDE4EE")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    story.append(module_table)
    if any(module.assessment_score is not None or module.assessment_notes or module.benchmark_notes for module in modules):
        story.append(Paragraph("Assessment & benchmarks", styles["FieldnotesSection"]))
        for module in modules:
            if module.assessment_score is None and not module.assessment_notes and not module.benchmark_notes:
                continue
            assessment = f"<b>{escape(module.title)}</b>"
            if module.assessment_score is not None:
                assessment += f" · Score: {module.assessment_score}/100"
            if module.assessment_notes:
                assessment += f"<br/>{escape(module.assessment_notes).replace(chr(10), '<br/>')}"
            if module.benchmark_notes:
                assessment += f"<br/><b>Benchmark:</b> {escape(module.benchmark_notes).replace(chr(10), '<br/>')}"
            story.extend([Paragraph(assessment, styles["FieldnotesBody"]), Spacer(1, 6)])
    evidence_items = [item for module in modules for item in module.evidence.all()]
    if evidence_items:
        story.append(Paragraph("Evidence register", styles["FieldnotesSection"]))
        for item in evidence_items:
            evidence_text = f"<b>{escape(item.label)}</b> — {escape(item.module.title)}"
            if item.notes:
                evidence_text += f"<br/>{escape(item.notes).replace(chr(10), '<br/>')}"
            if item.source_url:
                evidence_text += f"<br/><font color='#71805d'>{escape(item.source_url)}</font>"
            if item.attachment:
                evidence_text += f"<br/><font color='#71805d'>File: {escape(item.attachment.name.rsplit('/', 1)[-1])}</font>"
            story.extend([Paragraph(evidence_text, styles["FieldnotesBody"]), Spacer(1, 7)])
    story.append(Paragraph("Findings and recommendations", styles["FieldnotesSection"]))
    if not findings:
        story.append(Paragraph("No findings were recorded for this audit.", styles["FieldnotesBody"]))
    for index, finding in enumerate(findings, start=1):
        story.extend([
            Paragraph(f"{index:02d}  {escape(finding.title)}", styles["Heading3"]),
            Paragraph(
                f"<b>{escape(finding.module.title)} · {escape(finding.get_priority_display())} priority</b>",
                styles["FieldnotesMeta"],
            ),
            Spacer(1, 4),
            *(
                [Paragraph(f"<b>Problem:</b> {escape(finding.problem).replace(chr(10), '<br/>')}", styles["FieldnotesBody"]), Spacer(1, 4)]
                if finding.problem else []
            ),
            *(
                [Paragraph(f"<b>Why it matters:</b> {escape(finding.why_it_matters).replace(chr(10), '<br/>')}", styles["FieldnotesBody"]), Spacer(1, 4)]
                if finding.why_it_matters else []
            ),
            Paragraph(f"<b>Evidence:</b> {escape(finding.evidence).replace(chr(10), '<br/>')}", styles["FieldnotesBody"]),
            Spacer(1, 4),
            Paragraph(f"<b>Impact:</b> {escape(finding.impact).replace(chr(10), '<br/>')}", styles["FieldnotesBody"]),
            Spacer(1, 4),
            Paragraph(f"<b>Recommended action:</b> {escape(finding.recommendation).replace(chr(10), '<br/>')}", styles["FieldnotesBody"]),
            *(
                [Paragraph(f"<b>Strategic opportunity:</b> {escape(finding.strategic_opportunity).replace(chr(10), '<br/>')}", styles["FieldnotesBody"])]
                if finding.strategic_opportunity else []
            ),
            Paragraph(
                f"Priority: {escape(finding.get_priority_display())}"
                + (f" · Owner: {escape(finding.owner_name)}" if finding.owner_name else "")
                + (f" · Target: {finding.due_date:%b %d, %Y}" if finding.due_date else ""),
                styles["FieldnotesMeta"],
            ),
            Spacer(1, 12),
        ])

    roadmap = audit.roadmap_data or {}
    kpis = roadmap.get("kpis", [])
    roadmap_items = roadmap.get("items", [])
    if kpis or roadmap_items:
        story.append(Paragraph("Implementation roadmap", styles["FieldnotesSection"]))
        for kpi in kpis:
            story.append(Paragraph(
                f"<b>{escape(str(kpi.get('name', 'KPI')))}</b>: "
                f"{escape(str(kpi.get('baseline', '—')))} → {escape(str(kpi.get('target', '—')))} "
                f"{escape(str(kpi.get('unit', '')))}",
                styles["FieldnotesBody"],
            ))
        for item in roadmap_items:
            story.append(Paragraph(
                f"<b>{escape(str(item.get('phase', '')))} · {escape(str(item.get('title', 'Roadmap action')))}</b>"
                + (f"<br/>{escape(str(item.get('description', '')))}" if item.get("description") else "")
                + (f"<br/><font color='#83867b'>Owner: {escape(str(item.get('owner', 'Unassigned')))}</font>" if item.get("owner") else ""),
                styles["FieldnotesBody"],
            ))
            story.append(Spacer(1, 5))

    def add_page_number(canvas, document):
        canvas.saveState()
        canvas.setStrokeColor(colors.HexColor("#DDE4EE"))
        canvas.line(20 * mm, 15 * mm, A4[0] - 20 * mm, 15 * mm)
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor("#667085"))
        canvas.drawString(20 * mm, 10 * mm, f"VE Studio · {audit.client}")
        canvas.drawRightString(A4[0] - 20 * mm, 10 * mm, f"Page {document.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=add_page_number, onLaterPages=add_page_number)
    buffer.seek(0)
    filename = f"{slugify(audit.client) or 'client'}-audit-report.pdf"
    return FileResponse(buffer, as_attachment=True, filename=filename, content_type="application/pdf")


@api_view(["GET"])
@permission_classes([permissions.AllowAny])
def health_check(request):
    return Response({"status": "ok", "time": timezone.now()})


# ---------------------------------------------------------------------------
# Public client report (share link). Styled like the VE SEO audit reference and
# generated from the audit's latest saved version (or the current audit if no
# version has been saved yet). Sections, cards and image carousels repeat or hide
# themselves to fit whatever each audit contains.
# ---------------------------------------------------------------------------

PRIORITY_PILL = {"critical": "critical", "high": "high", "medium": "med", "low": "low"}
PHASE_ORDER = ["Days 1–30", "Days 31–60", "Days 61–90"]
PHASE_TITLES = {
    "Days 1–30": ("First 30 Days", "Fix the Foundation"),
    "Days 31–60": ("30–60 Days", "Build on the Fixes"),
    "Days 61–90": ("60–90 Days", "Grow and Optimise"),
}


def mshots_url(website, width, height, viewport_width=None, viewport_height=None):
    """Free, keyless website screenshot from WordPress.com mShots (rendered on their servers)."""
    from urllib.parse import quote, urlencode

    params = {"w": width, "h": height}
    if viewport_width:
        params.update({"vpw": viewport_width, "vph": viewport_height})
    return f"https://s.wordpress.com/mshots/v1/{quote(website, safe='')}?{urlencode(params)}"


def nice_title(text):
    words = str(text or "").replace("_", " ").split()
    return " ".join(word if word.isupper() else word[:1].upper() + word[1:] for word in words)


def score_pill(score):
    if score is None:
        return None
    if score >= 70:  # two bands since v3.5: Good, or Needs work
        return {"cls": "good", "text": "Good"}
    return {"cls": "med", "text": "Needs work"}


def unique_texts(values, limit):
    seen, result = set(), []
    for value in values:
        text = str(value or "").strip()
        if text and text.lower() not in seen:
            seen.add(text.lower())
            result.append(text)
        if len(result) >= limit:
            break
    return result


def build_report_summary(client, audit_type, modules, findings, average_score):
    if not modules:
        return ""
    counts = {key: sum(1 for finding in findings if finding.priority == key) for key in PRIORITY_ORDER}
    urgent = counts["critical"] + counts["high"]
    weakest = [module["title"] for module in sorted(
        (module for module in modules if module.get("finding_count")),
        key=lambda module: (module["best_rank"], -module["finding_count"]),
    )[:3]]
    parts = [
        f"This {audit_type} for {client} reviewed {len(modules)} area{'s' if len(modules) != 1 else ''} "
        f"and recorded {len(findings)} finding{'s' if len(findings) != 1 else ''}"
        + (f", {urgent} of them critical or high priority." if urgent else ".")
    ]
    if weakest:
        joined = weakest[0] if len(weakest) == 1 else ", ".join(weakest[:-1]) + " and " + weakest[-1]
        parts.append(f"The biggest gaps are in {joined}.")
    if average_score is not None:
        parts.append(f"The overall assessment score is {average_score}/100.")
    parts.append("Fixing the highest-priority items first will have the most impact, then the roadmap below builds on those fixes.")
    return " ".join(parts)


def build_public_report_context(audit, request):
    """The HTML client report. Same data as the PDF (build_pdf_context), shown as a web page.

    Only the pictures are handled here: the web page links to them instead of embedding them.
    """
    from .pdf_report import CONTACT_EMAIL, CONTACT_PHONES, CRAWL_STATS, SCORE_BANDS, SCORING_METHOD

    latest = audit.versions.order_by("-major", "-minor").first()
    snapshot = latest.snapshot if latest else snapshot_audit(audit)
    version_label = latest.label if latest else ""
    report = build_pdf_context(snapshot, version_label, latest.created_at if latest else None, load_images=False)
    client, audit_type = report["client"], report["audit_type"]

    # ---- Pictures (links to the shared-report image endpoint) ----
    live_images, captured = {}, []
    for item in audit.evidence.select_related("module").all():
        if is_captured_evidence(item):
            captured.append(item)  # website capture: always the latest images, shown in the website area
        elif is_image_attachment(item.attachment):
            live_images.setdefault(item.module.key, []).append(item)
    live_ids = {item.id for items in live_images.values() for item in items}
    live_by_id = {item.id: item for items in live_images.values() for item in items}
    for key in live_images:  # finding images are shown under their finding, not with the area's pictures
        live_images[key] = [item for item in live_images[key] if item.finding_id is None]

    def is_portrait(evidence_id):
        """Tall images (phone screenshots, product cards) sit beside their finding instead of under it."""
        item = live_by_id.get(evidence_id)
        if item is None:
            return False
        try:
            from PIL import Image as PILImage

            with item.attachment.open("rb") as handle, PILImage.open(handle) as picture:
                width, height = picture.size
        except (OSError, ValueError):
            return False
        return height >= width * PORTRAIT_RATIO

    def evidence_url(evidence_id):
        return request.build_absolute_uri(
            reverse("public_report_evidence", kwargs={"token": audit.share_token, "evidence_id": evidence_id})
        )

    module_images = {}
    for module in snapshot.get("modules", []):
        stored = module.get("evidence", [])
        if any("id" in item for item in stored):
            module_images[module.get("key")] = [
                {"url": evidence_url(item["id"]), "caption": item.get("label", "")}
                for item in stored if item.get("is_image") and item.get("id") in live_ids and not item.get("finding_id")
            ]
        else:  # versions saved before images were tracked
            module_images[module.get("key")] = [{"url": evidence_url(item.id), "caption": item.label} for item in live_images.get(module.get("key"), [])]

    website, domain = report["website"], report["domain"]
    # Saved screenshots (uploaded or cached) first. An empty desktop/mobile slot shows a live screenshot this time,
    # and is fetched and saved in the background so the next view (and the PDF) use the saved image.
    captured = site_images(audit)
    taken = {slot_of(item) for item in captured}
    auto_images = [{"url": evidence_url(item.id), "caption": item.label, "captured": True} for item in captured]
    if website:
        live = []
        if "home-desktop" not in taken:
            live.append({"url": mshots_url(website, 1280, 960), "caption": f"{domain} · desktop", "auto": True})
        if "home-mobile" not in taken:
            live.append({"url": mshots_url(website, 390, 844, 390, 844), "caption": f"{domain} · mobile", "auto": True})
        if live:
            fill_missing_in_background(audit.pk)
            auto_images = (live[:1] if "home-desktop" not in taken else []) + auto_images + [image for image in live if "mobile" in image["caption"]]

    # ---- Areas: the same covered areas, order and numbers as the PDF ----
    labels = {"problem": "Problem", "evidence": "Evidence", "impact": "Business impact", "why": "Why it matters", "action": "Recommended action"}
    sections = []
    for number, area in enumerate(report["areas"], start=1):
        images = list(module_images.get(area["key"], []))
        if area["key"] == "website":
            images += auto_images
        sections.append({
            "key": area["key"],
            "anchor": f"area-{area['key']}",
            "number": f"{number:02d}",
            "alt": number % 2 == 0,
            "title": area["title"],
            "score": area["score"],
            "score_pill": score_pill(area["score"]),
            "notes": area["notes"],
            "benchmark": area["benchmark"],
            "checks": [{**check, "cls": {"pass": "good", "partly": "med", "fail": "high"}.get(check["result"], "low")} for check in area["checks"]],
            "score_capped": area["score_capped"],
            "score_base": area["score_base"],
            "score_source": area["score_source"],
            "findings": [
                {
                    "number": index,
                    "title": finding["title"],
                    "images": [{"url": evidence_url(image["id"]), "caption": image["label"]} for image in finding["images"] if image["id"] in live_ids],
                    "portrait": bool(finding["images"]) and finding["images"][0]["id"] in live_ids and is_portrait(finding["images"][0]["id"]),
                    "pill": PRIORITY_PILL.get(finding["priority"], "med"),
                    "label": f"{PRIORITY_LABELS.get(finding['priority'], 'Medium')} Priority",
                    "parts": [{"label": labels[key], "text": finding[key]} for key in ("problem", "evidence", "impact", "why", "action") if finding[key]],
                }
                for index, finding in enumerate(area["findings"], start=1)
            ],
            "images": images,
            "competitors": report["competitors"] if area["key"] == "competitors" else [],
        })
    website_shown = any(section["key"] == "website" for section in sections)
    overview_images = [] if website_shown else auto_images

    # ---- Top opportunities ----
    opportunities = []
    for index, item in enumerate(report["opportunities"], start=1):
        urgent = item["priority"] in {"critical", "high"}
        opportunities.append({
            "number": f"{index:02d}",
            "title": item["title"],
            "anchor": f"area-{item['key']}",
            "desc": item["desc"],
            "tone": "danger" if urgent else "warning" if item["priority"] == "medium" else "",
            "color": "#b81414" if urgent else "#6e4200" if item["priority"] == "medium" else "#1a2027",
            "pill": PRIORITY_PILL.get(item["priority"], "med"),
            "pill_text": f"{item['count']} issue{'s' if item['count'] != 1 else ''}: {item['mix']}",
        })

    # ---- Stats (same numbers and notes as the PDF) ----
    stats = []
    for label, value, _pill, note in report["stats"]:
        pill = None
        if label == "Overall score" and value.isdigit():
            pill = score_pill(int(value))
        elif label == "Critical & high" and value != "0":
            pill = {"cls": "high", "text": "Act first"}
        if label == "Evidence items":
            shown = sum(len(section["images"]) + sum(len(finding["images"]) for finding in section["findings"]) for section in sections) + len(overview_images)
            note = f"{shown} picture{'s' if shown != 1 else ''} shown in this report"
        stats.append({"label": label, "value": value, "pill": pill, "note": note})

    # ---- Scorecard (not-covered areas show their reason) ----
    scorecard = []
    for row in report["scorecard"]:
        top = row.get("top_priority")
        scorecard.append({
            **row,
            "rating": score_pill(row["score"]),
            "top": {"pill": PRIORITY_PILL[top], "label": f"{PRIORITY_LABELS.get(top, '')} Priority"} if top else None,
        })

    # ---- Search data ----
    research = report["research"]
    crawl = research.get("crawl") or {}
    backlinks = research.get("backlinks") or {}
    search = None
    if research:
        authority_label = "Authority score" + (f" ({backlinks['authority_source']})" if backlinks.get("authority_source") else "")
        search = {
            "crawl": [{"label": label, "value": crawl[key]} for key, label in CRAWL_STATS if crawl.get(key)],
            "structured_data": crawl.get("structured_data", ""),
            "crawl_notes": crawl.get("notes", ""),
            "backlinks": [{"label": label, "value": backlinks[key]} for key, label in (
                ("referring_domains", "Referring domains"), ("total_backlinks", "Total backlinks"), ("authority_score", authority_label)) if backlinks.get(key)],
            "unnatural_links": backlinks.get("unnatural_links", ""),
            "backlink_notes": backlinks.get("notes", ""),
            "keywords": research.get("keywords"),
        }

    # ---- Roadmap: always the three phases, like the PDF ----
    roadmap_groups = []
    for group in report["roadmap"]:
        owners = unique_texts((item["owner"] for item in group["items"]), 3)
        roadmap_groups.append({**group, "subtitle": ", ".join(owners)})

    cover_image = next((image for image in module_images.get("website", []) if not image.get("auto")), None) if website_shown else None
    cover_image = cover_image or (auto_images[0] if auto_images else None)
    if cover_image is None:
        cover_image = next((section["images"][0] for section in sections if section["images"]), None)

    return {
        **report,
        "cover_image": cover_image,
        "overview_images": overview_images,
        "opportunities": opportunities,
        "stats": stats,
        "sections": sections,
        "scorecard": scorecard,
        "search": search,
        "standalone_competitors": report["competitors"] if not any(section["key"] == "competitors" for section in sections) else [],
        "roadmap_groups": roadmap_groups,
        "score_bands": [{"band": band, "label": label, "meaning": meaning, "cls": {"Good": "good", "Needs work": "med"}[label]}
                        for band, label, meaning in SCORE_BANDS],
        "scoring_method": SCORING_METHOD,
        "score_cap": SCORE_CAP,
        "contact_email": CONTACT_EMAIL,
        "contact_phones": [{"country": country, "shown": shown, "dial": dial} for country, shown, dial in CONTACT_PHONES],
        "download_name": f"{slugify(client) or 'client'}-{slugify(audit_type) or 'audit'}-report.html",
        "pdf_url": reverse("report_pdf_by_code", kwargs={"code": audit.share_code}) if audit.share_code else "",
    }


@require_GET
def public_report(request, token):
    audit = Audit.objects.filter(share_token=token).first()
    if audit is None:
        return HttpResponse(
            "<!DOCTYPE html><title>Report not available</title><p style='font-family:sans-serif;padding:40px'>"
            "This report link is invalid or no longer active.</p>",
            status=404,
        )
    context = build_public_report_context(audit, request)
    logger.info("   public report: %s (%s)", audit.client, context["version_label"] or "working copy")
    response = HttpResponse(render_to_string("audits/public_report.html", context))
    response["X-Robots-Tag"] = "noindex, nofollow"
    return response


def shared_audit_by_code(code):
    code = (code or "").upper()
    return Audit.objects.filter(share_code=code, share_token__isnull=False).first() if code else None


def report_not_available():
    return HttpResponse(
        "<!DOCTYPE html><title>Report not available</title><p style='font-family:sans-serif;padding:40px'>"
        "This report link is invalid or no longer active.</p>",
        status=404,
    )


@require_GET
def report_by_code(request, code):
    """Short report link: /audit/<8-character code>/ shows the HTML report."""
    audit = shared_audit_by_code(code)
    if audit is None:
        return report_not_available()
    return public_report(request, audit.share_token)


@require_GET
def report_pdf_by_code(request, code):
    """PDF of the same report (latest saved version, or the working copy if none is saved)."""
    audit = shared_audit_by_code(code)
    if audit is None:
        return report_not_available()
    latest = audit.versions.order_by("-major", "-minor").first()
    if latest:
        return render_report_pdf(latest.snapshot, version_label=latest.label, report_date=latest.created_at, audit=audit)
    return render_report_pdf(snapshot_audit(audit), version_label="", audit=audit)


@require_GET
def public_report_evidence(request, token, evidence_id):
    """Serve an evidence image that belongs to a shared audit. Only images, only for active links."""
    evidence = Evidence.objects.filter(pk=evidence_id, audit__share_token=token).first()
    if evidence is None or not is_image_attachment(evidence.attachment):
        raise Http404("Image not found.")
    try:
        handle = evidence.attachment.open("rb")
    except FileNotFoundError as error:
        raise Http404("Image not found.") from error
    response = FileResponse(handle)
    response["Cache-Control"] = "private, max-age=3600"
    response["X-Robots-Tag"] = "noindex, nofollow"
    return response

