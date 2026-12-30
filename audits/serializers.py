from datetime import date
import os

from django.contrib.auth import get_user_model, password_validation
from django.contrib.auth.models import update_last_login
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator, URLValidator
from django.urls import reverse
from rest_framework import serializers
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from rest_framework_simplejwt.tokens import RefreshToken

from .scoring import URGENCY_CHOICES, as_list, clean_checks, default_checks, effective_score, labels_for, suggested_score
from .catalog import ENGAGEMENT_PACKAGES, MODULE_CATALOG, RESEARCH_FIELDS
from .models import ALLOWED_EVIDENCE_EXTENSIONS, Audit, AuditModule, AuditVersion, Evidence, Finding


FINDING_PRIORITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def sort_findings_by_priority(findings):
    """Critical -> High -> Medium -> Low; oldest first within the same priority."""
    return sorted(findings, key=lambda finding: (FINDING_PRIORITY_ORDER.get(finding.priority, 2), finding.created_at))


class EmailTokenObtainPairSerializer(TokenObtainPairSerializer):
    username_field = "email"

    def validate(self, attrs):
        email = self.initial_data.get("email", "").strip()
        password = self.initial_data.get("password", "")
        if not email or not password:
            raise serializers.ValidationError({"detail": "Email and password are required."})
        from django.contrib.auth import authenticate

        user = authenticate(request=self.context.get("request"), username=email, password=password)
        if user is None:
            raise serializers.ValidationError({"detail": "Email or password is incorrect."})
        self.user = user
        refresh = self.get_token(user)
        return {
            "refresh": str(refresh),
            "access": str(refresh.access_token),
            "name": user.get_full_name() or user.email or user.get_username(),
            "is_staff": user.is_staff,
        }


class RegisterSerializer(serializers.Serializer):
    first_name = serializers.CharField(max_length=150, trim_whitespace=True)
    last_name = serializers.CharField(max_length=150, trim_whitespace=True)
    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(write_only=True, trim_whitespace=False, min_length=8)
    password_confirm = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate_email(self, value):
        email = value.strip().lower()
        user_model = get_user_model()
        if user_model.objects.filter(email__iexact=email).exists():
            raise serializers.ValidationError("An account with this email already exists. Sign in instead.")
        if user_model.objects.filter(username__iexact=email).exists():
            raise serializers.ValidationError("This email cannot be used for a new account.")
        return email

    def validate(self, attrs):
        if attrs["password"] != attrs["password_confirm"]:
            raise serializers.ValidationError({"password_confirm": "Passwords do not match."})
        user = get_user_model()(
            username=attrs["email"],
            email=attrs["email"],
            first_name=attrs["first_name"],
            last_name=attrs["last_name"],
        )
        try:
            password_validation.validate_password(attrs["password"], user)
        except ValidationError as error:
            raise serializers.ValidationError({"password": list(error.messages)}) from error
        return attrs

    def create(self, validated_data):
        validated_data.pop("password_confirm")
        password = validated_data.pop("password")
        user = get_user_model().objects.create_user(
            username=validated_data["email"],
            password=password,
            **validated_data,
        )
        refresh = RefreshToken.for_user(user)
        update_last_login(None, user)
        return {
            "access": str(refresh.access_token),
            "refresh": str(refresh),
            "name": user.get_full_name(),
            "email": user.email,
            "is_staff": user.is_staff,
        }


class AuditModuleSerializer(serializers.ModelSerializer):
    evidence_count = serializers.IntegerField(source="evidence.count", read_only=True)
    checks = serializers.JSONField(required=False)
    check_labels = serializers.SerializerMethodField()
    score = serializers.SerializerMethodField()

    class Meta:
        model = AuditModule
        fields = [
            "id", "key", "title", "category", "required", "status", "evidence_note",
            "assessment_score", "assessment_notes", "benchmark_notes", "not_covered", "not_covered_reason",
            "checks", "check_labels", "score", "score_manual", "urgency", "evidence_count", "position",
        ]
        read_only_fields = ["id", "key", "title", "category", "required", "position"]

    def get_check_labels(self, obj):
        return labels_for(obj.key)  # the starting checks, for "Reset to default checks"

    def get_score(self, obj):
        """The score shown everywhere: suggested from the checks or typed in, capped at 69 with an open High/Critical finding."""
        return effective_score(obj.key, obj.assessment_score, obj.checks, obj.findings.all(), obj.not_covered, obj.score_manual)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        # always a list; an area nobody has scored yet starts with its 5 default checks
        data["checks"] = as_list(instance.key, instance.checks) or ([] if instance.not_covered else default_checks(instance.key))
        return data

    def validate_urgency(self, value):
        value = (value or "").strip().lower()
        if value not in URGENCY_CHOICES:
            raise serializers.ValidationError("Most urgent must be Critical, High, Medium, Low or None.")
        return value

    def validate_assessment_score(self, value):
        if value is not None and not 0 <= value <= 100:
            raise serializers.ValidationError("Assessment scores must be between 0 and 100.")
        return value

    def validate(self, attrs):
        key = getattr(self.instance, "key", "")
        if "checks" in attrs:
            try:
                attrs["checks"] = clean_checks(key, attrs["checks"])
            except ValueError as error:
                raise serializers.ValidationError({"checks": str(error)}) from error
        # A typed score is kept as the auditor's own number; clearing it goes back to the suggested score.
        if "assessment_score" in attrs and "score_manual" not in attrs:
            attrs["score_manual"] = attrs["assessment_score"] is not None
        manual = attrs.get("score_manual", getattr(self.instance, "score_manual", False))
        if not manual and ("checks" in attrs or "score_manual" in attrs):
            # not typed: the stored score is the one suggested by the checks (None until every check is ticked)
            attrs["assessment_score"] = suggested_score(key, attrs.get("checks", getattr(self.instance, "checks", None)))
        not_covered = attrs.get("not_covered", getattr(self.instance, "not_covered", False))
        if not_covered:
            reason = str(attrs.get("not_covered_reason", getattr(self.instance, "not_covered_reason", "")) or "").strip()
            if not reason:
                raise serializers.ValidationError({"not_covered_reason": "Add a one-line reason why this area was not covered."})
            attrs["not_covered_reason"] = reason
            attrs["assessment_score"] = None  # an area that wasn't covered has no score
            attrs["score_manual"] = False
            attrs["checks"] = []
        status = attrs.get("status", getattr(self.instance, "status", None))
        if status == AuditModule.Status.COMPLETE:
            evidence = self.instance.evidence if self.instance is not None else None
            if evidence is None or not evidence.exists():
                raise serializers.ValidationError({"status": "Add at least one evidence item before completing this module."})
        return attrs


class EvidenceSerializer(serializers.ModelSerializer):
    added_by = serializers.CharField(source="added_by.get_full_name", read_only=True)
    attachment = serializers.FileField(
        required=False,
        write_only=True,
        validators=[FileExtensionValidator(ALLOWED_EVIDENCE_EXTENSIONS)],
    )
    attachment_name = serializers.SerializerMethodField()
    attachment_size = serializers.SerializerMethodField()
    has_attachment = serializers.SerializerMethodField()

    class Meta:
        model = Evidence
        fields = [
            "id", "audit", "module", "finding", "label", "source_url", "notes", "added_by", "created_at",
            "attachment", "attachment_name", "attachment_size", "has_attachment",
        ]
        read_only_fields = ["id", "added_by", "created_at", "attachment_name", "attachment_size", "has_attachment"]

    def get_attachment_name(self, obj):
        return os.path.basename(obj.attachment.name) if obj.attachment else ""

    def get_attachment_size(self, obj):
        return obj.attachment.size if obj.attachment else 0

    def get_has_attachment(self, obj):
        return bool(obj.attachment)

    def validate_attachment(self, value):
        if value and value.size > 10 * 1024 * 1024:
            raise serializers.ValidationError("Evidence files must be 10 MB or smaller.")
        return value

    def validate(self, attrs):
        audit = attrs.get("audit", getattr(self.instance, "audit", None))
        module = attrs.get("module", getattr(self.instance, "module", None))
        request = self.context.get("request")
        if request and audit and not request.user.is_staff and audit.owner_id != request.user.id:
            raise serializers.ValidationError({"audit": "You do not have access to this audit."})
        if module and audit and module.audit_id != audit.id:
            raise serializers.ValidationError({"module": "Evidence and module must belong to the same audit."})
        finding = attrs.get("finding", getattr(self.instance, "finding", None))
        if finding is not None:
            # an image for one finding: shown right under that finding in the report
            if finding.audit_id != getattr(audit, "id", None) or (module and finding.module_id != module.id):
                raise serializers.ValidationError({"finding": "The finding must belong to the same audit and area."})
            image = attrs.get("attachment", getattr(self.instance, "attachment", None))
            if not image or os.path.splitext(image.name)[1].lower() not in (".png", ".jpg", ".jpeg"):
                raise serializers.ValidationError({"attachment": "Add a PNG or JPG image for this finding."})
        label = attrs.get("label", getattr(self.instance, "label", ""))
        source_url = attrs.get("source_url", getattr(self.instance, "source_url", ""))
        notes = attrs.get("notes", getattr(self.instance, "notes", ""))
        attachment = attrs.get("attachment", getattr(self.instance, "attachment", None))
        if not label.strip():
            raise serializers.ValidationError({"label": "Add a name for this evidence item."})
        if not source_url and not notes.strip() and not attachment:
            raise serializers.ValidationError({"attachment": "Add a source link, context note, or file."})
        return attrs


class FindingSerializer(serializers.ModelSerializer):
    module_title = serializers.CharField(source="module.title", read_only=True)

    class Meta:
        model = Finding
        fields = [
            "id", "audit", "module", "module_title", "title", "problem", "why_it_matters", "evidence", "impact",
            "recommendation", "strategic_opportunity", "priority", "status", "owner_name", "due_date",
            "created_at",
        ]
        read_only_fields = ["id", "created_at"]

    def validate(self, attrs):
        audit = attrs.get("audit", getattr(self.instance, "audit", None))
        module = attrs.get("module", getattr(self.instance, "module", None))
        if module and audit and module.audit_id != audit.id:
            raise serializers.ValidationError({"module": "Finding and module must belong to the same audit."})
        required_fields = ("title", "problem", "why_it_matters", "evidence", "impact", "recommendation", "strategic_opportunity")
        missing = [
            field for field in required_fields
            if not str(attrs.get(field, getattr(self.instance, field, ""))).strip()
        ]
        if missing:
            raise serializers.ValidationError({field: "Complete this part of the structured finding." for field in missing})
        return attrs


class AuditSerializer(serializers.ModelSerializer):
    type = serializers.CharField(source="audit_type", required=False)
    status = serializers.SerializerMethodField()
    owner = serializers.SerializerMethodField()
    date = serializers.DateTimeField(source="created_at", format="%b %d, %Y", read_only=True)
    progress = serializers.SerializerMethodField()
    modules = serializers.SerializerMethodField()
    initials = serializers.SerializerMethodField()
    color = serializers.SerializerMethodField()
    module_keys = serializers.SerializerMethodField()
    shared = serializers.SerializerMethodField()
    report_url = serializers.SerializerMethodField()
    shared_at = serializers.DateTimeField(format="%b %d, %Y, %I:%M %p", read_only=True)
    approved_by_name = serializers.SerializerMethodField()
    created_at = serializers.DateTimeField(read_only=True)
    updated_at = serializers.DateTimeField(read_only=True)
    version_label = serializers.SerializerMethodField()
    selected_modules = serializers.ListField(
        child=serializers.CharField(max_length=40), write_only=True, required=False,
    )
    team_assignments = serializers.JSONField(required=False)
    client_assets = serializers.JSONField(required=False)
    roadmap_data = serializers.JSONField(required=False)
    scope_data = serializers.JSONField(required=False)
    research_data = serializers.JSONField(required=False)
    quality_checks = serializers.JSONField(required=False, read_only=True)
    delivery_data = serializers.JSONField(required=False)
    commercial_data = serializers.JSONField(required=False)

    class Meta:
        model = Audit
        fields = [
            "id", "client", "type", "report_title", "report_description", "goal", "contact_email", "website_url", "industry",
            "audit_category", "team_assignments", "client_assets", "roadmap_data", "scope_data", "research_data",
            "quality_checks", "delivery_data", "commercial_data", "status", "owner", "date",
            "approved_at", "approved_by_name",
            "progress", "modules", "initials", "color", "selected_modules", "module_keys",
            "review_feedback", "shared", "shared_at", "share_code", "report_url",
            "created_at", "updated_at", "version_label",
        ]
        read_only_fields = [
            "id", "status", "owner", "date", "progress", "modules", "initials", "color",
            "module_keys", "review_feedback", "shared", "shared_at", "share_code", "report_url",
            "approved_at", "approved_by_name",
            "created_at", "updated_at", "version_label",
        ]

    def get_status(self, obj):
        return obj.get_status_display()

    def get_owner(self, obj):
        return obj.owner.get_full_name() or obj.owner.email or obj.owner.get_username()

    def get_progress(self, obj):
        total = obj.modules.count()
        if not total:
            return 0
        completed = obj.modules.filter(status=AuditModule.Status.COMPLETE).count()
        return round(completed / total * 100)

    def get_modules(self, obj):
        total = obj.modules.count()
        completed = obj.modules.filter(status=AuditModule.Status.COMPLETE).count()
        return f"{completed} of {total} modules"

    def get_initials(self, obj):
        return "".join(part[0] for part in obj.client.split()[:2]).upper()

    def get_color(self, obj):
        return ["peach", "mint", "lavender", "blue"][obj.pk % 4]

    def get_module_keys(self, obj):
        return list(obj.modules.values_list("key", flat=True))

    def get_shared(self, obj):
        return obj.share_token is not None

    def get_report_url(self, obj):
        if not obj.share_token or not obj.share_code:
            return ""
        path = reverse("report_by_code", kwargs={"code": obj.share_code})
        request = self.context.get("request")
        return request.build_absolute_uri(path) if request else path

    def get_approved_by_name(self, obj):
        if obj.approved_by is None:
            return ""
        return obj.approved_by.get_full_name() or obj.approved_by.email or obj.approved_by.get_username()

    def get_version_label(self, obj):
        latest = obj.versions.order_by("-major", "-minor").first()
        return latest.label if latest else ""

    def validate_client(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Enter the client organization name.")
        return value

    def validate_website_url(self, value):
        value = value.strip()
        if value:
            try:
                URLValidator(schemes=["http", "https"])(value)
            except ValidationError as error:
                raise serializers.ValidationError("Enter a valid HTTP or HTTPS website URL.") from error
        return value

    def validate_selected_modules(self, value):
        if not value:
            raise serializers.ValidationError("Select at least one audit module.")
        unknown = set(value) - MODULE_CATALOG.keys()
        if unknown:
            raise serializers.ValidationError(f"Unknown module key(s): {', '.join(sorted(unknown))}.")
        # Modules now follow the audit type (SEO, Paid Media, Social, Complete),
        # so no module is forced into every audit.
        return list(dict.fromkeys(value))

    def validate_team_assignments(self, value):
        if not isinstance(value, dict) or not isinstance(value.get("smes", []), list):
            raise serializers.ValidationError("Team assignments must include an SME list.")
        for specialist in value.get("smes", []):
            if not isinstance(specialist, dict) or not str(specialist.get("name", "")).strip():
                raise serializers.ValidationError("Each subject matter expert needs a name.")
        return value

    def validate_client_assets(self, value):
        if not isinstance(value, list):
            raise serializers.ValidationError("Client assets must be a list.")
        for asset in value:
            if not isinstance(asset, dict) or not str(asset.get("label", "")).strip():
                raise serializers.ValidationError("Each client asset needs a name.")
            if asset.get("url"):
                try:
                    URLValidator(schemes=["http", "https"])(str(asset["url"]).strip())
                except ValidationError as error:
                    raise serializers.ValidationError("Client asset URLs must use HTTP or HTTPS.") from error
        return value

    def validate_scope_data(self, value):
        """Scope & Method. All three parts are required whenever the scope is saved."""
        if not isinstance(value, dict):
            raise serializers.ValidationError("Scope & Method must be an object.")
        markets = str(value.get("target_markets") or "").strip()[:300]
        tools = value.get("tools_used") or []
        if not isinstance(tools, list):
            raise serializers.ValidationError("Tools used must be a list.")
        tools = [str(tool).strip()[:60] for tool in tools if str(tool).strip()][:15]
        other = str(value.get("tools_other") or "").strip()[:200]
        dates = {}
        for key in ("date_from", "date_to"):
            raw = str(value.get(key) or "").strip()
            try:
                dates[key] = date.fromisoformat(raw) if raw else None
            except ValueError as error:
                raise serializers.ValidationError("Dates must look like 2026-12-01.") from error
        missing = [label for label, ok in (("target markets", markets), ("tools used", tools or other),
                                           ("date range", dates["date_from"] and dates["date_to"])) if not ok]
        if missing:
            raise serializers.ValidationError(f"Scope & Method: add the {', '.join(missing)}.")
        if dates["date_from"] > dates["date_to"]:
            raise serializers.ValidationError("Scope & Method: the start date must be before the end date.")
        return {"target_markets": markets, "tools_used": tools, "tools_other": other,
                "date_from": dates["date_from"].isoformat(), "date_to": dates["date_to"].isoformat()}

    def validate_research_data(self, value):
        """Optional crawl, backlink and keyword figures. Everything is text so '1,240' or 'n/a' are fine."""
        if not isinstance(value, dict):
            raise serializers.ValidationError("Optional data must be an object.")

        def text(raw, limit=300):
            return str(raw or "").strip()[:limit]

        clean = {}
        for section, keys in RESEARCH_FIELDS.items():
            data = value.get(section) or {}
            if not isinstance(data, dict):
                raise serializers.ValidationError(f"{section.title()} must be an object.")
            clean[section] = {key: text(data.get(key), 600 if key == "notes" else 300) for key in keys}
        keywords = value.get("keywords") or {}
        if not isinstance(keywords, dict):
            raise serializers.ValidationError("Keywords must be an object.")
        rows = {}
        for name, keys in (("movers", ("item", "before", "after", "metric")), ("rankings", ("keyword", "position", "page"))):
            items = keywords.get(name) or []
            if not isinstance(items, list):
                raise serializers.ValidationError(f"Keyword {name} must be a list.")
            rows[name] = [{key: text(item.get(key), 200) for key in keys} for item in items[:25]
                          if isinstance(item, dict) and text(item.get(keys[0]))]
        clean["keywords"] = {**rows, "notes": text(keywords.get("notes"), 600)}
        return clean

    def validate_roadmap_data(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("Roadmap data must be an object.")
        for key in ("items", "kpis"):
            if key in value and not isinstance(value[key], list):
                raise serializers.ValidationError(f"Roadmap {key} must be a list.")
        for item in value.get("items", []):
            if not isinstance(item, dict) or not str(item.get("title", "")).strip():
                raise serializers.ValidationError("Each roadmap action needs a title.")
        for kpi in value.get("kpis", []):
            if not isinstance(kpi, dict) or not str(kpi.get("name", "")).strip():
                raise serializers.ValidationError("Each roadmap KPI needs a name.")
            # "lower" is for targets like server response time; timeframe is the deadline in days
            kpi["direction"] = "lower" if kpi.get("direction") == "lower" else "higher"
            kpi["timeframe"] = str(kpi.get("timeframe") or "") if str(kpi.get("timeframe") or "") in {"30", "60", "90"} else ""
        kpi_names = {str(kpi.get("name", "")).strip() for kpi in value.get("kpis", [])}
        for item in value.get("items", []):
            linked = str(item.get("kpi") or "").strip()
            item["kpi"] = linked if linked in kpi_names else ""  # optional link to the target this action works towards
        return value

    def validate_delivery_data(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("Delivery details must be an object.")
        return value

    def validate_commercial_data(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("Commercial details must be an object.")
        if value.get("status") == "won":
            raise serializers.ValidationError("Use the close-deal workflow action to record a won engagement.")
        package_id = value.get("package_id", "")
        if package_id:
            package = ENGAGEMENT_PACKAGES.get(package_id)
            if package is None:
                raise serializers.ValidationError("Select one of the available implementation packages.")
            value = {**value, **package}
        if len(str(value.get("notes", ""))) > 4000:
            raise serializers.ValidationError({"notes": "Proposal notes must be 4,000 characters or fewer."})
        return value

    def create(self, validated_data):
        selected_modules = validated_data.pop("selected_modules", None)
        for field in ("contact_email", "website_url", "industry", "audit_category"):
            validated_data.setdefault(field, "")
        audit = Audit.objects.create(owner=self.context["request"].user, **validated_data)
        keys = selected_modules or [key for key, (_, required, _) in MODULE_CATALOG.items() if required]
        AuditModule.objects.bulk_create([
            AuditModule(
                audit=audit,
                key=key,
                title=MODULE_CATALOG[key][0],
                required=MODULE_CATALOG[key][1],
                category=MODULE_CATALOG[key][2],
                position=index,
            )
            for index, key in enumerate(keys)
        ])
        return audit


class SharedFindingSerializer(serializers.ModelSerializer):
    module_title = serializers.CharField(source="module.title", read_only=True)

    class Meta:
        model = Finding
        fields = [
            "module_title", "title", "problem", "why_it_matters", "evidence", "impact", "recommendation",
            "strategic_opportunity", "priority", "owner_name", "due_date",
        ]


class SharedAuditSerializer(serializers.ModelSerializer):
    type = serializers.CharField(source="audit_type", read_only=True)
    findings = serializers.SerializerMethodField()

    def get_findings(self, obj):
        return SharedFindingSerializer(sort_findings_by_priority(obj.findings.all()), many=True).data

    class Meta:
        model = Audit
        fields = [
            "client", "type", "goal", "website_url", "industry", "audit_category",
            "roadmap_data", "findings",
        ]


class AuditVersionSerializer(serializers.ModelSerializer):
    label = serializers.CharField(read_only=True)
    created_by_name = serializers.SerializerMethodField()
    client = serializers.SerializerMethodField()
    reporting_manager = serializers.SerializerMethodField()

    class Meta:
        model = AuditVersion
        fields = ["id", "label", "major", "minor", "note", "client", "reporting_manager", "created_by_name", "created_at"]
        read_only_fields = fields

    def get_created_by_name(self, obj):
        if obj.created_by is None:
            return ""
        return obj.created_by.get_full_name() or obj.created_by.email or obj.created_by.get_username()

    def get_client(self, obj):
        return obj.snapshot.get("client", "")

    def get_reporting_manager(self, obj):
        return (obj.snapshot.get("team_assignments") or {}).get("reporting_manager", "")

