import secrets

from django.conf import settings
from django.db import models
from django.core.validators import FileExtensionValidator


ALLOWED_EVIDENCE_EXTENSIONS = ["pdf", "png", "jpg", "jpeg", "csv", "xlsx", "docx", "txt"]

# Short report links look like /audit/K7MX2QPA/. No 0/O, 1/I/L so codes are easy to read out.
SHARE_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
SHARE_CODE_LENGTH = 8


def new_share_code():
    return "".join(secrets.choice(SHARE_CODE_ALPHABET) for _ in range(SHARE_CODE_LENGTH))


class Audit(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        IN_PROGRESS = "in_progress", "In progress"
        IN_REVIEW = "in_review", "In review"
        NEEDS_CHANGES = "needs_changes", "Needs changes"
        APPROVED = "approved", "Approved"

    client = models.CharField(max_length=180)
    audit_type = models.CharField(max_length=80, default="Digital growth audit")
    # Main heading of the report and an optional line under it. Empty title = use the audit type.
    report_title = models.CharField(max_length=160, blank=True)
    report_description = models.CharField(max_length=300, blank=True)
    goal = models.TextField(blank=True)
    contact_email = models.EmailField(blank=True, default="")
    website_url = models.URLField(max_length=1000, blank=True, default="")
    industry = models.CharField(max_length=120, blank=True, default="")
    audit_category = models.CharField(max_length=80, blank=True, default="")
    team_assignments = models.JSONField(default=dict, blank=True)
    client_assets = models.JSONField(default=list, blank=True)
    roadmap_data = models.JSONField(default=dict, blank=True)
    # Scope & Method: target markets, tools used, date range (required in the Client profile step)
    scope_data = models.JSONField(default=dict, blank=True)
    # Optional report sections, shown only when filled: technical crawl, backlinks, keywords
    research_data = models.JSONField(default=dict, blank=True)
    quality_checks = models.JSONField(default=dict, blank=True)
    delivery_data = models.JSONField(default=dict, blank=True)
    commercial_data = models.JSONField(default=dict, blank=True)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="audits")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.IN_PROGRESS)
    review_feedback = models.TextField(blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_audits",
    )
    share_token = models.UUIDField(null=True, blank=True, unique=True, editable=False)
    share_code = models.CharField(max_length=SHARE_CODE_LENGTH, null=True, blank=True, unique=True, editable=False)
    shared_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return f"{self.client} — {self.audit_type}"

    def assign_share_code(self):
        """Give the audit a unique 8-character report code (kept until the link is revoked)."""
        while not self.share_code:
            code = new_share_code()
            if not Audit.objects.filter(share_code=code).exists():
                self.share_code = code
        return self.share_code


class AuditModule(models.Model):
    class Status(models.TextChoices):
        NOT_STARTED = "not_started", "Not started"
        IN_PROGRESS = "in_progress", "In progress"
        COMPLETE = "complete", "Complete"

    audit = models.ForeignKey(Audit, on_delete=models.CASCADE, related_name="modules")
    key = models.CharField(max_length=40)
    title = models.CharField(max_length=120)
    category = models.CharField(max_length=50)
    required = models.BooleanField(default=False)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.NOT_STARTED)
    evidence_note = models.TextField(blank=True)
    assessment_score = models.PositiveSmallIntegerField(null=True, blank=True)
    assessment_notes = models.TextField(blank=True)
    benchmark_notes = models.TextField(blank=True)
    # An area left out of this audit: shown only in the scorecard as "Not covered in this audit"
    not_covered = models.BooleanField(default=False)
    not_covered_reason = models.CharField(max_length=240, blank=True)
    # Pass / Partly / Fail for each of the area's 5 checks: {"1": "pass", "2": "partly", ...} (see scoring.py)
    checks = models.JSONField(default=dict, blank=True)
    # True when the auditor typed the score; False = the score follows the checks (see scoring.py)
    score_manual = models.BooleanField(default=False)
    # "Most urgent" in the scorecard: "" = worked out from the findings, "none" = show a dash, or a priority
    urgency = models.CharField(max_length=10, blank=True)
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "id"]
        constraints = [
            models.UniqueConstraint(fields=["audit", "key"], name="unique_audit_module_key"),
        ]

    def __str__(self):
        return f"{self.audit.client}: {self.title}"


class Evidence(models.Model):
    audit = models.ForeignKey(Audit, on_delete=models.CASCADE, related_name="evidence")
    module = models.ForeignKey(AuditModule, on_delete=models.CASCADE, related_name="evidence")
    # Set when the image belongs to one finding: it is shown right under that finding in the report
    finding = models.ForeignKey("Finding", null=True, blank=True, on_delete=models.CASCADE, related_name="images")
    label = models.CharField(max_length=180)
    source_url = models.URLField(max_length=1000, blank=True)
    notes = models.TextField(blank=True)
    attachment = models.FileField(
        upload_to="audit_evidence/%Y/%m/",
        blank=True,
        validators=[FileExtensionValidator(ALLOWED_EVIDENCE_EXTENSIONS)],
    )
    added_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="audit_evidence")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class Finding(models.Model):
    class Priority(models.TextChoices):
        CRITICAL = "critical", "Critical"
        HIGH = "high", "High"
        MEDIUM = "medium", "Medium"
        LOW = "low", "Low"

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        PLANNED = "planned", "Planned"
        DONE = "done", "Done"

    audit = models.ForeignKey(Audit, on_delete=models.CASCADE, related_name="findings")
    module = models.ForeignKey(AuditModule, on_delete=models.PROTECT, related_name="findings")
    title = models.CharField(max_length=220)
    problem = models.TextField(blank=True)
    why_it_matters = models.TextField(blank=True)
    evidence = models.TextField()
    impact = models.TextField()
    recommendation = models.TextField()
    strategic_opportunity = models.TextField(blank=True)
    priority = models.CharField(max_length=10, choices=Priority.choices, default=Priority.MEDIUM)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    owner_name = models.CharField(max_length=120, blank=True)
    due_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.title


class AuditVersion(models.Model):
    """A frozen copy of an audit, saved when the user clicks "Save as new version".

    Earlier versions are never overwritten, so each one stays viewable and its
    report stays downloadable exactly as it was when the version was saved.
    """

    audit = models.ForeignKey(Audit, on_delete=models.CASCADE, related_name="versions")
    major = models.PositiveSmallIntegerField()
    minor = models.PositiveSmallIntegerField()
    note = models.CharField(max_length=500, blank=True)
    snapshot = models.JSONField(default=dict)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audit_versions",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-major", "-minor"]
        constraints = [
            models.UniqueConstraint(fields=["audit", "major", "minor"], name="unique_audit_version_number"),
        ]

    @property
    def label(self):
        return f"V{self.major}.{self.minor}"

    def __str__(self):
        return f"{self.audit.client} {self.label}"
