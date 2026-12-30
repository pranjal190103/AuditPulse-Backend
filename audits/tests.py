import os
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework.test import APITestCase

from .models import Audit, AuditModule, AuditVersion, Evidence, Finding


@override_settings(SITE_CAPTURE_AUTO=False)  # no automatic screenshots from the internet during tests
class AuditWorkflowTests(APITestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(
            username="ariana",
            email="ariana@example.com",
            password="Secure-Test-Password-27!",
            first_name="Ariana",
            last_name="James",
        )
        self.other_user = get_user_model().objects.create_user(
            username="marcus",
            email="marcus@example.com",
            password="Secure-Test-Password-83!",
        )

    def sign_in(self):
        response = self.client.post(
            "/api/auth/token/",
            {"email": "ARIANA@example.com", "password": "Secure-Test-Password-27!"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("access", response.data)
        self.assertNotIn("refresh", response.data)
        cookie = response.cookies["fieldnotes_refresh"]
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Lax")
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access']}")
        return response.data["access"]

    def test_email_login_and_owner_scoped_audit_list(self):
        Audit.objects.create(client="Private client", owner=self.other_user)
        login = self.client.post(
            "/api/auth/token/",
            {"email": "ARIANA@example.com", "password": "Secure-Test-Password-27!"},
            format="json",
        )
        self.assertEqual(login.status_code, 200)
        self.assertEqual(login.data["name"], "Ariana James")
        self.assertFalse(login.data["is_staff"])
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {login.data['access']}")
        response = self.client.get("/api/audits/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 0)

    def test_registration_creates_account_and_returns_login_tokens(self):
        response = self.client.post(
            "/api/auth/register/",
            {
                "first_name": "Taylor",
                "last_name": "Morgan",
                "email": "Taylor@Example.com",
                "password": "Strong-Registration-Password-27!",
                "password_confirm": "Strong-Registration-Password-27!",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["email"], "taylor@example.com")
        self.assertTrue(response.data["access"])
        self.assertNotIn("refresh", response.data)
        self.assertTrue(response.cookies["fieldnotes_refresh"]["httponly"])
        account = get_user_model().objects.get(email="taylor@example.com")
        self.assertEqual(account.get_full_name(), "Taylor Morgan")
        self.assertFalse(account.is_staff)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access']}")
        self.assertEqual(self.client.get("/api/audits/").data["count"], 0)

    def test_refresh_rotates_http_only_cookie_and_rejects_reuse(self):
        self.sign_in()
        old_refresh = self.client.cookies["fieldnotes_refresh"].value
        response = self.client.post("/api/auth/token/refresh/", {}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["access"])
        self.assertNotIn("refresh", response.data)
        rotated_refresh = response.cookies["fieldnotes_refresh"].value
        self.assertNotEqual(old_refresh, rotated_refresh)

        self.client.cookies["fieldnotes_refresh"] = old_refresh
        replay = self.client.post("/api/auth/token/refresh/", {}, format="json")
        self.assertEqual(replay.status_code, 401)

    def test_logout_blacklists_refresh_cookie(self):
        self.sign_in()
        logout = self.client.post("/api/auth/logout/", {}, format="json")
        self.assertEqual(logout.status_code, 204)
        refresh = self.client.post("/api/auth/token/refresh/", {}, format="json")
        self.assertEqual(refresh.status_code, 401)

    def test_registration_rejects_duplicate_email_and_mismatched_passwords(self):
        payload = {
            "first_name": "Ariana",
            "last_name": "James",
            "email": "ARiAna@example.com",
            "password": "Strong-Registration-Password-27!",
            "password_confirm": "Strong-Registration-Password-27!",
        }
        duplicate = self.client.post("/api/auth/register/", payload, format="json")
        self.assertEqual(duplicate.status_code, 400)
        self.assertIn("email", duplicate.data)

        payload["email"] = "new@example.com"
        payload["password_confirm"] = "Different-Password-27!"
        mismatch = self.client.post("/api/auth/register/", payload, format="json")
        self.assertEqual(mismatch.status_code, 400)
        self.assertIn("password_confirm", mismatch.data)

    def test_registration_enforces_django_password_validators(self):
        response = self.client.post(
            "/api/auth/register/",
            {
                "first_name": "Taylor",
                "last_name": "Morgan",
                "email": "taylor@example.com",
                "password": "password",
                "password_confirm": "password",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("password", response.data)

    def test_create_audit_includes_required_modules(self):
        self.sign_in()
        response = self.client.post(
            "/api/audits/",
            {
                "client": "Northstar Living",
                "type": "Digital growth audit",
                "goal": "Improve qualified demand.",
                "selected_modules": ["business", "website", "seo", "measurement"],
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        audit = Audit.objects.get(pk=response.data["id"])
        self.assertEqual(audit.modules.count(), 4)
        self.assertEqual(audit.audit_category, "")
        self.assertEqual(response.data["module_keys"], ["business", "website", "seo", "measurement"])

    def test_cannot_complete_module_without_evidence_or_skip_required_checks(self):
        self.sign_in()
        audit = Audit.objects.create(client="Northstar Living", owner=self.owner)
        module = AuditModule.objects.create(
            audit=audit, key="business", title="Business & goals", required=True, category="FOUNDATION",
        )
        AuditModule.objects.create(
            audit=audit, key="website", title="Website & experience", required=True, category="OWNED CHANNELS",
        )
        AuditModule.objects.create(
            audit=audit, key="seo", title="SEO & discoverability", required=True, category="OWNED CHANNELS",
        )
        AuditModule.objects.create(
            audit=audit, key="measurement", title="Measurement & data", required=True, category="FOUNDATION",
        )
        update = self.client.patch(f"/api/modules/{module.id}/", {"status": "complete"}, format="json")
        self.assertEqual(update.status_code, 400)

        Evidence.objects.create(
            audit=audit, module=module, label="Client brief", notes="Goals confirmed.", added_by=self.owner,
        )
        update = self.client.patch(f"/api/modules/{module.id}/", {"status": "complete"}, format="json")
        self.assertEqual(update.status_code, 200)
        modules = self.client.get(f"/api/modules/?audit={audit.id}")
        business_module = next(record for record in modules.data["results"] if record["key"] == "business")
        self.assertEqual(business_module["evidence_count"], 1)
        submit = self.client.post(f"/api/audits/{audit.id}/submit_for_review/", {}, format="json")
        self.assertEqual(submit.status_code, 400)
        self.assertIn("missing_modules", submit.data)

    def test_submitted_audit_appears_in_quality_review_queue(self):
        self.sign_in()
        audit = Audit.objects.create(client="Review-ready client", owner=self.owner)
        for key, title, category in [
            ("business", "Business & goals", "FOUNDATION"),
            ("website", "Website & experience", "OWNED CHANNELS"),
            ("seo", "SEO & discoverability", "OWNED CHANNELS"),
            ("measurement", "Measurement & data", "FOUNDATION"),
        ]:
            module = AuditModule.objects.create(
                audit=audit, key=key, title=title, required=True, category=category,
                status=AuditModule.Status.COMPLETE,
            )
            Evidence.objects.create(
                audit=audit, module=module, label=f"{title} evidence",
                notes="Reviewed and attached.", added_by=self.owner,
            )

        submitted = self.client.post(f"/api/audits/{audit.id}/submit_for_review/", {}, format="json")
        self.assertEqual(submitted.status_code, 200)
        self.assertEqual(submitted.data["status"], "In review")
        queue = self.client.get("/api/audits/review_queue/")
        self.assertEqual(queue.status_code, 200)
        self.assertEqual([item["id"] for item in queue.data], [audit.id])

    def test_review_queue_only_contains_submitted_audits_visible_to_user(self):
        submitted = Audit.objects.create(
            client="Submitted client", owner=self.owner, status=Audit.Status.IN_REVIEW,
        )
        Audit.objects.create(client="Draft client", owner=self.owner)
        Audit.objects.create(
            client="Another owner's client", owner=self.other_user, status=Audit.Status.IN_REVIEW,
        )
        self.sign_in()
        queue = self.client.get("/api/audits/review_queue/")
        self.assertEqual(queue.status_code, 200)
        self.assertEqual([audit["id"] for audit in queue.data], [submitted.id])

        self.client.force_authenticate(user=get_user_model().objects.create_superuser(
            username="reviewer", email="reviewer@example.com", password="Strong-Reviewer-Password-27!",
        ))
        reviewer_queue = self.client.get("/api/audits/review_queue/")
        self.assertEqual(reviewer_queue.status_code, 200)
        self.assertEqual(len(reviewer_queue.data), 2)

    def test_staff_can_return_audit_for_changes_and_owner_can_resubmit(self):
        audit = Audit.objects.create(
            client="Needs edits", owner=self.owner, status=Audit.Status.IN_REVIEW,
        )
        self.sign_in()
        forbidden = self.client.post(
            f"/api/audits/{audit.id}/request_changes/",
            {"feedback": "Add stronger conversion evidence."},
            format="json",
        )
        self.assertEqual(forbidden.status_code, 403)

        reviewer = get_user_model().objects.create_superuser(
            username="reviewer", email="reviewer@example.com", password="Reviewer-Test-Password-27!",
        )
        self.client.force_authenticate(user=reviewer)
        missing_feedback = self.client.post(
            f"/api/audits/{audit.id}/request_changes/", {"feedback": " "}, format="json",
        )
        self.assertEqual(missing_feedback.status_code, 400)
        returned = self.client.post(
            f"/api/audits/{audit.id}/request_changes/",
            {"feedback": "Add conversion evidence and clarify the recommendation owner."},
            format="json",
        )
        self.assertEqual(returned.status_code, 200)
        self.assertEqual(returned.data["status"], "Needs changes")
        self.assertEqual(
            returned.data["review_feedback"],
            "Add conversion evidence and clarify the recommendation owner.",
        )

        self.client.force_authenticate(user=self.owner)
        resubmitted = self.client.post(f"/api/audits/{audit.id}/submit_for_review/", {}, format="json")
        self.assertEqual(resubmitted.status_code, 200)
        self.assertEqual(resubmitted.data["status"], "In review")
        self.assertEqual(resubmitted.data["review_feedback"], "")

    def test_only_staff_can_approve_and_approved_audits_can_be_shared_and_revoked(self):
        audit = Audit.objects.create(
            client="Approved client", owner=self.owner, status=Audit.Status.IN_REVIEW,
        )
        module = AuditModule.objects.create(
            audit=audit, key="seo", title="SEO & discoverability", category="OWNED CHANNELS",
        )
        Finding.objects.create(
            audit=audit,
            module=module,
            title="Improve organic landing page conversion",
            evidence="Search traffic exits before contacting the business.",
            impact="Fewer qualified enquiries are generated.",
            recommendation="Test stronger proof and a clearer enquiry path.",
            priority=Finding.Priority.HIGH,
        )
        self.sign_in()
        denied = self.client.post(f"/api/audits/{audit.id}/approve/", {}, format="json")
        self.assertEqual(denied.status_code, 403)

        reviewer = get_user_model().objects.create_superuser(
            username="reviewer", email="reviewer@example.com", password="Reviewer-Test-Password-27!",
        )
        self.client.force_authenticate(user=reviewer)
        missing_quality_checks = self.client.post(f"/api/audits/{audit.id}/approve/", {}, format="json")
        self.assertEqual(missing_quality_checks.status_code, 400)
        checks = {
            "completeness": True,
            "technical_accuracy": True,
            "client_relevance": True,
            "clarity": True,
            "design": True,
            "methodology": True,
        }
        saved_checks = self.client.post(
            f"/api/audits/{audit.id}/quality_checks/",
            {"checks": checks, "notes": "Reviewed source material."},
            format="json",
        )
        self.assertEqual(saved_checks.status_code, 200)
        self.assertEqual(saved_checks.data["quality_checks"]["reviewer_notes"], "Reviewed source material.")
        self.assertEqual(saved_checks.data["quality_checks"]["checked_by"], "reviewer@example.com")
        approved = self.client.post(f"/api/audits/{audit.id}/approve/", {}, format="json")
        self.assertEqual(approved.status_code, 200)
        self.assertEqual(approved.data["status"], "Approved")
        self.assertEqual(approved.data["approved_by_name"], "reviewer@example.com")
        self.assertIsNotNone(approved.data["approved_at"])

        self.client.force_authenticate(user=self.owner)
        shared = self.client.post(f"/api/audits/{audit.id}/share/", {}, format="json")
        self.assertEqual(shared.status_code, 200)
        token = shared.data["token"]
        public_view = self.client.get(f"/api/shared-audits/{token}/")
        self.assertEqual(public_view.status_code, 200)
        self.assertEqual(public_view.data["client"], "Approved client")
        self.assertEqual(len(public_view.data["findings"]), 1)
        self.assertNotIn("evidence_count", public_view.data)

        revoked = self.client.post(f"/api/audits/{audit.id}/revoke_share/", {}, format="json")
        self.assertEqual(revoked.status_code, 204)
        self.assertEqual(self.client.get(f"/api/shared-audits/{token}/").status_code, 404)

    def test_audits_stay_editable_in_every_status(self):
        """The approval workflow is switched off, so no status locks an audit."""
        audit = Audit.objects.create(
            client="Editable client", owner=self.owner, status=Audit.Status.IN_REVIEW,
        )
        module = AuditModule.objects.create(
            audit=audit, key="seo", title="SEO & discoverability", category="OWNED CHANNELS",
        )
        self.sign_in()
        audit_update = self.client.patch(
            f"/api/audits/{audit.id}/", {"goal": "Updated after manager feedback."}, format="json",
        )
        self.assertEqual(audit_update.status_code, 200)
        module_update = self.client.patch(
            f"/api/modules/{module.id}/", {"assessment_score": 64, "assessment_notes": "Saved first time."}, format="json",
        )
        self.assertEqual(module_update.status_code, 200)
        module.refresh_from_db()
        self.assertEqual(module.assessment_score, 64)
        evidence_create = self.client.post(
            "/api/evidence/",
            {"audit": audit.id, "module": module.id, "label": "Crawl export", "notes": "Allowed now."},
            format="json",
        )
        self.assertEqual(evidence_create.status_code, 201)

        audit.status = Audit.Status.APPROVED
        audit.save(update_fields=["status"])
        finding_create = self.client.post(
            "/api/findings/",
            {
                "audit": audit.id,
                "module": module.id,
                "title": "New finding",
                "problem": "Problem",
                "why_it_matters": "Why it matters",
                "evidence": "Evidence",
                "impact": "Impact",
                "recommendation": "Recommendation",
                "strategic_opportunity": "Opportunity",
            },
            format="json",
        )
        self.assertEqual(finding_create.status_code, 201)

    def test_audit_type_modules_do_not_require_the_old_core_modules(self):
        self.sign_in()
        response = self.client.post(
            "/api/audits/",
            {"client": "Paid client", "type": "Paid media audit", "selected_modules": ["paid", "measurement"]},
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["module_keys"], ["paid", "measurement"])
        self.assertIn("created_at", response.data)
        self.assertIn("updated_at", response.data)
        self.assertEqual(response.data["version_label"], "")

    def test_assessment_score_and_notes_survive_reload(self):
        audit = Audit.objects.create(client="Persistence client", owner=self.owner)
        module = AuditModule.objects.create(
            audit=audit, key="content", title="Content & brand", category="OWNED CHANNELS",
        )
        Evidence.objects.create(audit=audit, module=module, label="Content inventory", notes="Reviewed.", added_by=self.owner)
        self.sign_in()
        saved = self.client.patch(
            f"/api/modules/{module.id}/",
            {"assessment_score": 71, "assessment_notes": "Strong tone.", "benchmark_notes": "Ahead of peers.", "status": "complete"},
            format="json",
        )
        self.assertEqual(saved.status_code, 200)
        reloaded = self.client.get(f"/api/modules/?audit={audit.id}")
        record = reloaded.data[0] if isinstance(reloaded.data, list) else reloaded.data["results"][0]
        self.assertEqual(record["assessment_score"], 71)
        self.assertEqual(record["assessment_notes"], "Strong tone.")
        self.assertEqual(record["benchmark_notes"], "Ahead of peers.")
        self.assertEqual(record["status"], "complete")

    def test_findings_are_scoped_and_include_client_ready_fields(self):
        self.sign_in()
        audit = Audit.objects.create(client="Northstar Living", owner=self.owner)
        module = AuditModule.objects.create(
            audit=audit, key="seo", title="SEO & discoverability", required=True, category="OWNED CHANNELS",
        )
        response = self.client.post(
            "/api/findings/",
            {
                "audit": audit.id,
                "module": module.id,
                "title": "Organic landing pages have weak conversion",
                "problem": "High-intent organic visitors leave without enquiring.",
                "why_it_matters": "The client is not capturing existing demand.",
                "evidence": "Search Console and analytics data show high-intent traffic leaving key pages.",
                "impact": "Qualified organic visits are not converting into enquiries.",
                "recommendation": "Test clearer proof points and a more direct enquiry path.",
                "strategic_opportunity": "Build an organic channel that supports efficient acquisition.",
                "priority": "critical",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["priority"], "critical")
        self.assertEqual(response.data["module_title"], "SEO & discoverability")
        self.assertEqual(self.client.get(f"/api/findings/?audit={audit.id}").data["count"], 1)

    def test_workflow_data_assessments_and_deal_follow_up_are_persisted(self):
        self.sign_in()
        audit = Audit.objects.create(client="Northstar Living", owner=self.owner)
        module = AuditModule.objects.create(
            audit=audit, key="seo", title="SEO & discoverability", required=True, category="OWNED CHANNELS",
        )
        profile = self.client.patch(
            f"/api/audits/{audit.id}/",
            {
                "contact_email": "marketing@example.com",
                "website_url": "https://example.com",
                "industry": "Retail",
                "audit_category": "Full digital growth audit",
                "team_assignments": {"lead_name": "A. Auditor", "smes": [{"name": "B. Specialist", "expertise": "SEO"}]},
                "client_assets": [{"id": "site", "category": "Website & sitemap", "label": "Main site", "url": "https://example.com", "status": "verified"}],
                "roadmap_data": {"kpis": [{"name": "Conversion rate", "baseline": "2%", "target": "3%", "unit": "%"}], "items": [{"title": "Improve landing page", "phase": "Days 1–30"}]},
                "delivery_data": {"presenter": "A. Auditor", "agenda": "Review priorities."},
                "commercial_data": {"package_id": "foundation-sprint", "package_name": "Foundation Fix Sprint", "price": 4500, "cadence": "14-day pilot", "status": "proposal_selected"},
            },
            format="json",
        )
        self.assertEqual(profile.status_code, 200, profile.data)
        self.assertEqual(profile.data["client_assets"][0]["status"], "verified")
        self.assertEqual(profile.data["roadmap_data"]["kpis"][0]["target"], "3%")

        updated_module = self.client.patch(
            f"/api/modules/{module.id}/",
            {"assessment_score": 72, "assessment_notes": "Technical review complete.", "benchmark_notes": "Compared with named competitors."},
            format="json",
        )
        self.assertEqual(updated_module.status_code, 200, updated_module.data)
        self.assertEqual(updated_module.data["assessment_score"], 72)

        incomplete_finding = self.client.post(
            "/api/findings/",
            {"audit": audit.id, "module": module.id, "title": "Incomplete finding", "evidence": "Source checked.", "impact": "Impact"},
            format="json",
        )
        self.assertEqual(incomplete_finding.status_code, 400)

        audit.status = Audit.Status.APPROVED
        audit.save(update_fields=["status"])
        delivery = self.client.patch(
            f"/api/audits/{audit.id}/",
            {"delivery_data": {"presenter": "A. Auditor", "agenda": "Review final priorities."}},
            format="json",
        )
        self.assertEqual(delivery.status_code, 200, delivery.data)
        forged_won_status = self.client.patch(
            f"/api/audits/{audit.id}/",
            {"commercial_data": {"package_id": "foundation-sprint", "status": "won"}},
            format="json",
        )
        self.assertEqual(forged_won_status.status_code, 400)
        won = self.client.post(f"/api/audits/{audit.id}/close_deal/", {}, format="json")
        self.assertEqual(won.status_code, 200)
        self.assertEqual(won.data["commercial_data"]["status"], "won")

    def test_users_cannot_read_or_change_another_owners_audit(self):
        audit = Audit.objects.create(client="Private client", owner=self.other_user)
        self.sign_in()
        self.assertEqual(self.client.get(f"/api/audits/{audit.id}/").status_code, 404)
        self.assertEqual(self.client.delete(f"/api/audits/{audit.id}/").status_code, 404)

    def test_owner_can_delete_editable_audit_and_its_uploaded_evidence(self):
        audit = Audit.objects.create(client="Delete me", owner=self.owner)
        module = AuditModule.objects.create(
            audit=audit, key="business", title="Business & goals", required=True, category="FOUNDATION",
        )
        self.sign_in()
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            upload = SimpleUploadedFile("brief.txt", b"Private client data.", content_type="text/plain")
            evidence = self.client.post(
                "/api/evidence/",
                {"audit": audit.id, "module": module.id, "label": "Client brief", "attachment": upload},
                format="multipart",
            )
            self.assertEqual(evidence.status_code, 201)
            attachment_path = Evidence.objects.get(pk=evidence.data["id"]).attachment.path
            self.assertTrue(os.path.exists(attachment_path))
            with self.captureOnCommitCallbacks(execute=True):
                deleted = self.client.delete(f"/api/audits/{audit.id}/")
            self.assertEqual(deleted.status_code, 204)
            self.assertFalse(Audit.objects.filter(pk=audit.id).exists())
            self.assertFalse(Evidence.objects.filter(pk=evidence.data["id"]).exists())
            self.assertFalse(os.path.exists(attachment_path))

    def test_audit_can_be_deleted_in_any_status(self):
        self.sign_in()
        for audit_status in (Audit.Status.IN_REVIEW, Audit.Status.APPROVED):
            audit = Audit.objects.create(client=f"Old {audit_status}", owner=self.owner, status=audit_status)
            response = self.client.delete(f"/api/audits/{audit.id}/")
            self.assertEqual(response.status_code, 204)
            self.assertFalse(Audit.objects.filter(pk=audit.id).exists())

    def test_evidence_file_upload_is_private_and_downloadable_by_owner(self):
        audit = Audit.objects.create(client="File evidence client", owner=self.owner)
        module = AuditModule.objects.create(
            audit=audit, key="business", title="Business & goals", required=True, category="FOUNDATION",
        )
        self.sign_in()
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            upload = SimpleUploadedFile("client-brief.txt", b"Business goals and audience.", content_type="text/plain")
            response = self.client.post(
                "/api/evidence/",
                {"audit": audit.id, "module": module.id, "label": "Client brief", "attachment": upload},
                format="multipart",
            )
            self.assertEqual(response.status_code, 201, response.data)
            self.assertTrue(response.data["has_attachment"])
            self.assertEqual(response.data["attachment_name"], "client-brief.txt")
            self.assertGreater(response.data["attachment_size"], 0)
            self.assertNotIn("attachment", response.data)

            download = self.client.get(f"/api/evidence/{response.data['id']}/download/")
            self.assertEqual(download.status_code, 200)
            self.assertEqual(b"".join(download.streaming_content), b"Business goals and audience.")
            self.assertIn("attachment", download["Content-Disposition"])

            other_client = self.client
            other_client.force_authenticate(user=self.other_user)
            forbidden = other_client.get(f"/api/evidence/{response.data['id']}/download/")
            self.assertEqual(forbidden.status_code, 404)

    def test_evidence_file_rejects_unsupported_extensions_and_oversized_files(self):
        audit = Audit.objects.create(client="File validation client", owner=self.owner)
        module = AuditModule.objects.create(
            audit=audit, key="business", title="Business & goals", required=True, category="FOUNDATION",
        )
        self.sign_in()
        unsupported = SimpleUploadedFile("payload.exe", b"not allowed")
        response = self.client.post(
            "/api/evidence/",
            {"audit": audit.id, "module": module.id, "label": "Unsupported", "attachment": unsupported},
            format="multipart",
        )
        self.assertEqual(response.status_code, 400)

        oversized = SimpleUploadedFile("oversized.txt", b"x" * (10 * 1024 * 1024 + 1))
        response = self.client.post(
            "/api/evidence/",
            {"audit": audit.id, "module": module.id, "label": "Too large", "attachment": oversized},
            format="multipart",
        )
        self.assertEqual(response.status_code, 400)

    def make_reportable_audit(self):
        audit = Audit.objects.create(
            client="Quarterly report client", owner=self.owner,
            team_assignments={"creator_name": "Ariana James", "reporting_manager": "Sam Manager"},
        )
        module = AuditModule.objects.create(
            audit=audit, key="seo", title="SEO & discoverability", category="OWNED CHANNELS",
            status=AuditModule.Status.COMPLETE, assessment_score=58,
        )
        for title, priority in (("Low item", "low"), ("Critical item", "critical"), ("Medium item", "medium"), ("High item", "high")):
            Finding.objects.create(
                audit=audit, module=module, title=title, evidence="Evidence.", impact="Impact.",
                recommendation="Recommendation.", priority=priority,
            )
        return audit

    def test_pdf_report_downloads_without_approval(self):
        audit = self.make_reportable_audit()
        self.sign_in()
        report = self.client.get(f"/api/audits/{audit.id}/report/")
        self.assertEqual(report.status_code, 200)
        self.assertEqual(report["Content-Type"], "application/pdf")
        self.assertTrue(b"".join(report.streaming_content).startswith(b"%PDF-"))

    def test_report_findings_are_ordered_by_priority(self):
        from .views import build_pdf_context, snapshot_audit

        audit = self.make_reportable_audit()
        context = build_pdf_context(snapshot_audit(audit))
        self.assertEqual([finding.title for finding in context["findings"]], ["Critical item", "High item", "Medium item", "Low item"])
        self.assertEqual([finding["title"] for finding in context["areas"][0]["findings"]], ["Critical item", "High item", "Medium item", "Low item"])
        self.assertEqual(context["reporting_manager"], "Sam Manager")
        self.assertEqual(context["owner_name"], "Ariana James")

    def test_pdf_report_has_links_pictures_and_survives_long_text(self):
        import base64
        import io
        import fitz
        from PIL import Image as PILImage
        from .views import render_report_pdf, snapshot_audit

        buffer = io.BytesIO()
        PILImage.new("RGB", (2400, 1600), (30, 120, 130)).save(buffer, "JPEG")
        jpg = buffer.getvalue()
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            audit = self.make_reportable_audit()
            audit.website_url = "https://www.example.com"
            audit.delivery_data = {"include_summary": True}
            audit.roadmap_data = {"items": [{"title": f"Action {n}", "phase": "Days 1–30", "priority": "high"} for n in range(12)],
                                  "kpis": [{"name": "Leads", "baseline": "10", "target": "20", "unit": ""}]}
            audit.save()
            module = audit.modules.get(key="seo")
            Evidence.objects.create(audit=audit, module=module, label="Homepage", added_by=self.owner,
                                    attachment=SimpleUploadedFile("site-capture-home-desktop.jpg", jpg, content_type="image/jpeg"))
            for n in range(9):
                Finding.objects.create(audit=audit, module=module, title=f"Long <finding> & {n}", evidence="e", impact="i",
                                       problem="Very long text " * 400, why_it_matters="w " * 200, recommendation=f"Do <b>thing</b> {n}", priority="high")
            response = render_report_pdf(snapshot_audit(audit), version_label="V1.0")
            document = fitz.open(stream=b"".join(response.streaming_content), filetype="pdf")
            text = "".join(page.get_text() for page in document)
            links = {link.get("uri") for page in document for link in page.get_links()}
            self.assertIn("https://www.virtualemployee.com/", links)
            self.assertIn("https://auditpulse.vestaging.in/", links)
            self.assertIn("https://www.example.com", links)
            self.assertIn("Long <finding> & 0", text)
            self.assertIn("What Does This Mean?", text)
            self.assertIn("Action 11", text)  # every roadmap action is listed
            self.assertIn("Area 01", text)
            self.assertNotIn("Finding 01", text)
            self.assertTrue(document[0].get_images(), "cover shows the captured homepage and the logo")
            self.assertLess(len(document.tobytes()), 3_000_000)
            document.close()

    def test_pdf_context_counts_kpis_competitors_and_cover(self):
        import io
        from PIL import Image as PILImage
        from .views import build_pdf_context, snapshot_audit

        buffer = io.BytesIO()
        PILImage.new("RGB", (800, 500), (200, 200, 200)).save(buffer, "PNG")
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            audit = self.make_reportable_audit()
            audit.client_assets = [{"category": "Competitor", "label": "Rival Co", "url": "https://rival.example", "notes": "Shows prices"},
                                   {"category": "Website & sitemap", "label": "Sitemap", "url": "https://example.com/sitemap.xml"}]
            audit.roadmap_data = {"kpis": [{"name": "Clicks", "baseline": "2390", "target": "3000", "unit": "Monthly clicks, 90 days"}], "items": []}
            audit.save()
            module = audit.modules.get(key="seo")
            module.assessment_score = 55
            module.save()
            Evidence.objects.create(audit=audit, module=module, label="PageSpeed", notes="TTFB 1.9s", added_by=self.owner,
                                    attachment=SimpleUploadedFile("pagespeed.png", buffer.getvalue(), content_type="image/png"))
            context = build_pdf_context(snapshot_audit(audit))
        self.assertEqual(context["opportunities"][0]["mix"], "1 Critical · 1 High · 1 Medium · 1 Low")
        self.assertEqual(context["kpis"], [{"name": "Clicks", "baseline": "2390", "target": "3000", "unit": "Monthly clicks, 90 days"}])
        self.assertEqual(context["competitors"], [{"name": "Rival Co", "url": "https://rival.example", "notes": "Shows prices"}])
        self.assertIsNone(context["cover_image"], "only a captured homepage goes on the cover")
        stats = {label: (value, note) for label, value, _pill, note in context["stats"]}
        self.assertEqual(stats["Overall score"], ("55", "Average of the 1 scored area"))
        self.assertEqual(stats["Evidence items"][1], "1 screenshot shown in this report")
        area = context["areas"][0]
        self.assertEqual(area["images"][0]["notes"], "TTFB 1.9s")
        self.assertTrue(all(key in area["findings"][0] for key in ("problem", "evidence", "impact", "why", "action")))

    def test_scope_research_and_not_covered_are_saved_and_reported(self):
        from .views import build_pdf_context, snapshot_audit

        audit = self.make_reportable_audit()
        self.sign_in()
        url = f"/api/audits/{audit.id}/"
        incomplete = self.client.patch(url, {"scope_data": {"target_markets": "USA", "tools_used": []}}, format="json")
        self.assertEqual(incomplete.status_code, 400)
        self.assertIn("tools used, date range", str(incomplete.data))
        backwards = self.client.patch(url, {"scope_data": {"target_markets": "USA", "tools_used": ["GA4"], "date_from": "2026-12-01", "date_to": "2026-11-01"}}, format="json")
        self.assertEqual(backwards.status_code, 400)
        saved = self.client.patch(url, {"scope_data": {"target_markets": " USA, UK ", "tools_used": ["Google Search Console", ""], "tools_other": "Screaming Frog",
                                                       "date_from": "2026-09-01", "date_to": "2026-11-30"},
                                        "research_data": {"crawl": {"indexed": "1,240", "broken_links": "18", "junk": "x"},
                                                          "backlinks": {}, "keywords": {"movers": [{"item": "hire php developer", "before": "10", "after": "4", "metric": "Position"}, {"item": ""}]}}},
                                  format="json")
        self.assertEqual(saved.status_code, 200, saved.data)
        self.assertEqual(saved.data["scope_data"]["target_markets"], "USA, UK")
        self.assertEqual(saved.data["scope_data"]["tools_used"], ["Google Search Console"])
        self.assertNotIn("junk", saved.data["research_data"]["crawl"])
        self.assertEqual(len(saved.data["research_data"]["keywords"]["movers"]), 1)

        paid = AuditModule.objects.create(audit=audit, key="paid", title="Paid media", category="PAID CHANNELS", assessment_score=90)
        no_reason = self.client.patch(f"/api/modules/{paid.id}/", {"not_covered": True}, format="json")
        self.assertEqual(no_reason.status_code, 400)
        marked = self.client.patch(f"/api/modules/{paid.id}/", {"not_covered": True, "not_covered_reason": "No paid campaigns running"}, format="json")
        self.assertEqual(marked.status_code, 200)
        paid.refresh_from_db()
        self.assertIsNone(paid.assessment_score)

        audit.refresh_from_db()
        context = build_pdf_context(snapshot_audit(audit))
        self.assertNotIn("Paid media", context["cover_sub"])
        self.assertNotIn("Paid media", [area["title"] for area in context["areas"]])
        self.assertEqual(context["scope"]["not_covered"], [{"title": "Paid media", "reason": "No paid campaigns running"}])
        row = next(row for row in context["scorecard"] if row["title"] == "Paid media")
        self.assertTrue(row["not_covered"])
        stats = {label: value for label, value, _pill, _note in context["stats"]}
        self.assertEqual(stats["Areas reviewed"], str(len(context["areas"])))
        self.assertEqual(context["scope"]["tools"], ["Google Search Console", "Screaming Frog"])
        self.assertEqual(context["scope"]["date_range"], "01 Sep 2026 – 30 Nov 2026")
        self.assertEqual(context["research"]["crawl"], {"indexed": "1,240", "broken_links": "18"})
        self.assertNotIn("backlinks", context["research"])

        # The HTML client report shows the same scope, coverage, data and contact details as the PDF
        from uuid import uuid4
        audit.share_token = uuid4()
        audit.save(update_fields=["share_token"])
        self.client.force_authenticate(user=None)
        html = self.client.get(f"/api/shared-audits/{audit.share_token}/report/").content.decode()
        for text in ("USA, UK", "Google Search Console, Screaming Frog", "01 Sep 2026 – 30 Nov 2026", "Not covered in this audit",
                     "No paid campaigns running", "How Areas Are Scored", "Overall score is the average of the scored areas.",
                     "Technical Crawl Summary", "hire php developer", "sales@virtualemployee.com", "+44 1691 887766", "Area 01"):
            self.assertIn(text, html)
        self.assertNotIn("Backlinks &amp; Authority", html)
        self.assertNotIn("Finding 01", html)
        cover = html.split('class="cover-sub">', 1)[1].split("</div>", 1)[0]
        self.assertNotIn("Paid media", cover)

    def test_area_score_suggested_from_editable_checks_with_cap(self):
        from .views import build_pdf_context, snapshot_audit

        audit = self.make_reportable_audit()  # seo area: typed score 58, open Critical and High findings
        module = audit.modules.get(key="seo")
        module.status = AuditModule.Status.IN_PROGRESS  # "complete" needs evidence, which this test doesn't add
        module.assessment_score = None
        module.save(update_fields=["status", "assessment_score"])
        self.sign_in()
        url = f"/api/modules/{module.id}/"
        start = self.client.get(url).data
        self.assertEqual(len(start["checks"]), 5)  # the 5 default checks, not ticked yet
        self.assertEqual(start["checks"][0], {"label": "Key pages are indexed", "result": ""})
        self.assertIsNone(start["score"]["score"])
        self.assertEqual(self.client.patch(url, {"checks": [{"label": "A", "result": "great"}]}, format="json").status_code, 400)
        self.assertEqual(self.client.patch(url, {"checks": [{"label": " ", "result": "pass"}]}, format="json").status_code, 400)
        self.assertEqual(self.client.patch(url, {"checks": [{"label": "A", "result": "pass"}] * 16}, format="json").status_code, 400)
        # 6 checks: one edited, one added
        checks = [dict(item, result=result) for item, result in zip(start["checks"], ["pass", "pass", "fail", "pass", "partly"])]
        checks[0]["label"] = "Key pages indexed in Google"
        checks.append({"label": "Hreflang set up", "result": "pass"})
        full = self.client.patch(url, {"checks": checks}, format="json").data
        self.assertEqual(len(full["checks"]), 6)
        self.assertEqual(full["score"]["suggested"], 75)  # (4 x 100 + 50 + 0) / 6
        self.assertEqual((full["score"]["score"], full["score"]["capped"], full["score"]["source"]), (69, True, "checks"))
        # the auditor types a score: it is used, and still capped
        typed = self.client.patch(url, {"assessment_score": 90}, format="json").data
        self.assertTrue(typed["score_manual"])
        self.assertEqual((typed["score"]["score"], typed["score"]["base"], typed["score"]["source"]), (69, 90, "typed"))
        audit.findings.filter(priority__in=["critical", "high"]).update(status="done")
        self.assertEqual(self.client.get(url).data["score"]["score"], 90)  # no open High/Critical: no cap
        # clearing the typed score goes back to the suggested score
        back = self.client.patch(url, {"assessment_score": None}, format="json").data
        self.assertFalse(back["score_manual"])
        self.assertEqual(back["score"]["score"], 75)
        # a deleted check changes the suggestion
        fewer = self.client.patch(url, {"checks": checks[:2]}, format="json").data
        self.assertEqual(fewer["score"]["score"], 100)
        audit.findings.filter(priority="critical").update(status="open")
        area = build_pdf_context(snapshot_audit(audit))["areas"][0]
        self.assertEqual((area["score"], area["score_capped"]), (69, True))
        self.assertEqual([check["label"] for check in area["checks"]], ["Key pages indexed in Google", start["checks"][1]["label"]])
        cleared = self.client.patch(url, {"not_covered": True, "not_covered_reason": "Out of scope"}, format="json").data
        self.assertEqual(cleared["checks"], [])
        self.assertIsNone(cleared["score"]["score"])

    def test_old_checks_and_typed_scores_are_converted(self):
        import importlib

        from django.apps import apps as django_apps

        migration = importlib.import_module("audits.migrations.0013_report_title_checks_urgency")
        audit = self.make_reportable_audit()
        module = audit.modules.get(key="seo")
        module.checks = {"1": "pass", "2": "fail"}
        module.save(update_fields=["checks"])
        migration.checks_to_list(django_apps, None)
        module.refresh_from_db()
        self.assertEqual(module.checks[1], {"label": "robots.txt and sitemap are correct", "result": "fail"})
        self.assertEqual(module.checks[4]["result"], "")
        self.assertTrue(module.score_manual)  # typed 58 is kept

    def test_report_title_most_urgent_bands_and_finding_images(self):
        import base64
        from uuid import uuid4

        from .pdf_report import SCORE_BANDS
        from .views import build_pdf_context, render_report_pdf, snapshot_audit

        png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=")
        self.assertEqual([label for _, label, _ in SCORE_BANDS], ["Good", "Needs work"])
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            audit = self.make_reportable_audit()
            self.sign_in()
            saved = self.client.patch(f"/api/audits/{audit.id}/", {"report_title": "Q1 Search Review", "report_description": "Where search leads are lost."}, format="json")
            self.assertEqual(saved.status_code, 200, saved.data)
            module = audit.modules.get(key="seo")
            module.status = AuditModule.Status.IN_PROGRESS  # "complete" needs evidence
            module.save(update_fields=["status"])
            self.assertEqual(self.client.patch(f"/api/modules/{module.id}/", {"urgency": "urgent"}, format="json").status_code, 400)
            self.assertEqual(self.client.patch(f"/api/modules/{module.id}/", {"urgency": "medium"}, format="json").data["urgency"], "medium")
            finding = audit.findings.get(title="High item")
            other = Audit.objects.create(client="Other", owner=self.owner)
            other_module = AuditModule.objects.create(audit=other, key="seo", title="SEO", category="OWNED CHANNELS")
            bad = self.client.post("/api/evidence/", {"audit": other.id, "module": other_module.id, "finding": finding.id, "label": "x",
                                                     "attachment": SimpleUploadedFile("a.png", png, content_type="image/png")}, format="multipart")
            self.assertEqual(bad.status_code, 400)
            not_image = self.client.post("/api/evidence/", {"audit": audit.id, "module": module.id, "finding": finding.id, "label": "x",
                                                           "attachment": SimpleUploadedFile("a.txt", b"t", content_type="text/plain")}, format="multipart")
            self.assertEqual(not_image.status_code, 400)
            ok = self.client.post("/api/evidence/", {"audit": audit.id, "module": module.id, "finding": finding.id, "label": "Index report",
                                                    "attachment": SimpleUploadedFile("index.png", png, content_type="image/png")}, format="multipart")
            self.assertEqual(ok.status_code, 201, ok.data)
            audit.refresh_from_db()
            context = build_pdf_context(snapshot_audit(audit))
            self.assertEqual((context["audit_type"], context["description"]), ("Q1 Search Review", "Where search leads are lost."))
            self.assertEqual(context["scorecard"][0]["top_priority"], "medium")  # the auditor's choice, not the Critical finding
            area = context["areas"][0]
            self.assertEqual(area["images"], [])  # not with the area's screenshots
            high = next(item for item in area["findings"] if item["title"] == "High item")
            self.assertEqual(len(high["images"]), 1)
            self.assertIsNotNone(high["images"][0]["reader"])
            module.urgency = "none"
            module.save(update_fields=["urgency"])
            self.assertIsNone(build_pdf_context(snapshot_audit(audit))["scorecard"][0]["top_priority"])
            self.assertTrue(b"".join(render_report_pdf(snapshot_audit(audit)).streaming_content).startswith(b"%PDF-"))
            audit.share_token = uuid4()
            audit.save()
            html = self.client.get(f"/api/shared-audits/{audit.share_token}/report/").content.decode()
            self.assertIn("Q1 Search Review", html)
            self.assertIn("Where search leads are lost.", html)
            self.assertIn("2. High item", html)
            self.assertIn(f"/evidence/{ok.data['id']}/", html)
            finding.delete()  # deleting a finding removes its images too
            self.assertFalse(Evidence.objects.filter(pk=ok.data["id"]).exists())

    def test_audit_with_findings_can_be_deleted(self):
        audit = self.make_reportable_audit()  # has modules and findings
        self.assertTrue(audit.findings.exists())
        self.sign_in()
        response = self.client.delete(f"/api/audits/{audit.id}/")
        self.assertEqual(response.status_code, 204)
        self.assertFalse(Audit.objects.filter(pk=audit.id).exists())
        self.assertFalse(Finding.objects.filter(audit_id=audit.id).exists())

    def test_report_warnings(self):
        audit = self.make_reportable_audit()
        AuditModule.objects.create(audit=audit, key="social", title="Social & community", category="EARNED CHANNELS", assessment_score=55)
        AuditModule.objects.create(audit=audit, key="paid", title="Paid media", category="PAID CHANNELS")
        unscored = AuditModule.objects.create(audit=audit, key="content", title="Content & brand", category="OWNED CHANNELS")
        Finding.objects.create(audit=audit, module=unscored, title="No guides", evidence="e", impact="i", recommendation="r")
        self.sign_in()
        saved = self.client.patch(f"/api/audits/{audit.id}/", {"roadmap_data": {
            "kpis": [{"name": "Organic clicks", "baseline": "2,390", "target": "1,710", "unit": "Clicks per month"},
                     {"name": "Server response", "baseline": "1.9s", "target": "Under 0.8s", "direction": "lower", "timeframe": "30"},
                     {"name": "Bad", "baseline": "1", "target": "2", "direction": "sideways", "timeframe": "45"}],
            "items": [{"title": "Fix server response", "phase": "Days 61\u201390", "owner": "Dev", "description": "TTFB under 0.8s", "kpi": "Server response"},
                      {"title": "Write guides", "phase": "Days 1\u201330", "kpi": "Nope"}]}}, format="json")
        self.assertEqual(saved.status_code, 200, saved.data)
        kpis = saved.data["roadmap_data"]["kpis"]
        self.assertEqual((kpis[2]["direction"], kpis[2]["timeframe"]), ("higher", ""))
        self.assertEqual(saved.data["roadmap_data"]["items"][1]["kpi"], "")
        texts = " | ".join(item["text"] for item in self.client.get(f"/api/audits/{audit.id}/warnings/").data["warnings"])
        self.assertIn("Scope & Method is missing the target markets, tools used, date range", texts)  # 4
        self.assertIn("Organic clicks", texts)  # 1: target below baseline
        self.assertNotIn('"Server response": the target', texts)  # lower is better: 0.8 < 1.9 is fine
        self.assertIn("Content & brand: has 1 finding but no score", texts)  # 2
        self.assertIn("Social & community: scored 55/100 but has no findings", texts)  # 3
        self.assertIn('Action "Write guides": no owner or expected outcome', texts)  # 5
        self.assertIn('is planned for days 61\u201390, but its target "Server response" is due in 30 days', texts)  # 6
        self.assertIn("Paid media: shows as not covered, but has no reason", texts)  # 7

    def test_pdf_report_for_an_empty_audit(self):
        from .views import render_report_pdf, snapshot_audit

        audit = Audit.objects.create(client="Empty Co", owner=self.owner)
        response = render_report_pdf(snapshot_audit(audit))
        self.assertTrue(b"".join(response.streaming_content).startswith(b"%PDF-"))

    def test_versions_are_numbered_frozen_and_downloadable(self):
        audit = self.make_reportable_audit()
        self.sign_in()
        first = self.client.post(f"/api/audits/{audit.id}/versions/", {"note": "Initial completed audit"}, format="json")
        self.assertEqual(first.status_code, 201)
        self.assertEqual(first.data["label"], "V1.0")
        minor = self.client.post(f"/api/audits/{audit.id}/versions/", {"kind": "minor", "note": "Manager feedback"}, format="json")
        self.assertEqual(minor.data["label"], "V1.1")
        major = self.client.post(f"/api/audits/{audit.id}/versions/", {"kind": "major"}, format="json")
        self.assertEqual(major.data["label"], "V2.0")
        after_major = self.client.post(f"/api/audits/{audit.id}/versions/", {"kind": "minor"}, format="json")
        self.assertEqual(after_major.data["label"], "V2.1")
        bad_kind = self.client.post(f"/api/audits/{audit.id}/versions/", {"kind": "huge"}, format="json")
        self.assertEqual(bad_kind.status_code, 400)

        history = self.client.get(f"/api/audits/{audit.id}/versions/")
        self.assertEqual([item["label"] for item in history.data], ["V2.1", "V2.0", "V1.1", "V1.0"])
        self.assertEqual(history.data[-1]["note"], "Initial completed audit")
        self.assertEqual(history.data[-1]["reporting_manager"], "Sam Manager")
        detail = self.client.get(f"/api/audits/{audit.id}/")
        self.assertEqual(detail.data["version_label"], "V2.1")

        # Editing the audit later must not change an earlier version.
        self.client.patch(f"/api/audits/{audit.id}/", {"client": "Renamed client"}, format="json")
        v1 = AuditVersion.objects.get(audit=audit, major=1, minor=0)
        self.assertEqual(v1.snapshot["client"], "Quarterly report client")
        self.assertEqual(len(v1.snapshot["findings"]), 4)

        report = self.client.get(f"/api/audits/{audit.id}/versions/{v1.id}/report/")
        self.assertEqual(report.status_code, 200)
        self.assertEqual(report["Content-Type"], "application/pdf")
        self.assertIn("v1-0", report["Content-Disposition"])
        self.assertTrue(b"".join(report.streaming_content).startswith(b"%PDF-"))
        missing = self.client.get(f"/api/audits/{audit.id}/versions/999999/report/")
        self.assertEqual(missing.status_code, 404)

    def test_other_users_cannot_see_or_create_versions(self):
        audit = self.make_reportable_audit()
        self.client.force_authenticate(user=self.other_user)
        self.assertEqual(self.client.get(f"/api/audits/{audit.id}/versions/").status_code, 404)
        self.assertEqual(self.client.post(f"/api/audits/{audit.id}/versions/", {}, format="json").status_code, 404)

    def test_share_link_works_without_approval_and_sorts_findings(self):
        audit = self.make_reportable_audit()
        self.sign_in()
        shared = self.client.post(f"/api/audits/{audit.id}/share/", {}, format="json")
        self.assertEqual(shared.status_code, 200)
        public_view = self.client.get(f"/api/shared-audits/{shared.data['token']}/")
        self.assertEqual(public_view.status_code, 200)
        self.assertEqual([item["priority"] for item in public_view.data["findings"]], ["critical", "high", "medium", "low"])

    def test_public_report_page_renders_any_audit_and_serves_only_its_images(self):
        import base64
        from uuid import uuid4

        png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
        )
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            audit = self.make_reportable_audit()
            audit.audit_type = "SEO audit"
            audit.website_url = "https://www.example.com"
            audit.share_token = uuid4()
            audit.save()
            module = audit.modules.get(key="seo")
            module.assessment_notes = "Search engines struggle to crawl key pages."
            module.save()
            image = Evidence.objects.create(
                audit=audit, module=module, label="Missing sitemap", added_by=self.owner,
                attachment=SimpleUploadedFile("sitemap.png", png, content_type="image/png"),
            )
            text_file = Evidence.objects.create(
                audit=audit, module=module, label="Crawl notes", added_by=self.owner,
                attachment=SimpleUploadedFile("notes.txt", b"private", content_type="text/plain"),
            )

            page = self.client.get(f"/api/shared-audits/{audit.share_token}/report/")
            self.assertEqual(page.status_code, 200)
            html = page.content.decode()
            self.assertIn("Quarterly report client", html)
            self.assertIn("Seo Audit".replace("Seo", "SEO"), html)
            self.assertIn("Search engines struggle to crawl key pages.", html)
            positions = [html.index(title) for title in ("Critical item", "High item", "Medium item", "Low item")]
            self.assertEqual(positions, sorted(positions))
            self.assertIn(f"/api/shared-audits/{audit.share_token}/evidence/{image.id}/", html)
            self.assertNotIn(f"/evidence/{text_file.id}/", html)
            self.assertNotIn("What Does This Mean?", html)
            self.assertIn("s.wordpress.com/mshots/v1/https%3A%2F%2Fwww.example.com", html)

            audit.delivery_data = {"include_summary": True}
            audit.save(update_fields=["delivery_data"])
            with_summary = self.client.get(f"/api/shared-audits/{audit.share_token}/report/").content.decode()
            self.assertIn("What Does This Mean?", with_summary)

            served = self.client.get(f"/api/shared-audits/{audit.share_token}/evidence/{image.id}/")
            self.assertEqual(served.status_code, 200)
            self.assertEqual(b"".join(served.streaming_content), png)
            served.close()
            self.assertEqual(self.client.get(f"/api/shared-audits/{audit.share_token}/evidence/{text_file.id}/").status_code, 404)
            self.assertEqual(self.client.get(f"/api/shared-audits/{uuid4()}/evidence/{image.id}/").status_code, 404)

            old_token = audit.share_token
            audit.share_token = None
            audit.save(update_fields=["share_token"])
            self.assertEqual(self.client.get(f"/api/shared-audits/{old_token}/report/").status_code, 404)
            self.assertEqual(self.client.get(f"/api/shared-audits/{old_token}/evidence/{image.id}/").status_code, 404)

    def test_public_report_uses_the_latest_saved_version(self):
        from uuid import uuid4

        audit = self.make_reportable_audit()
        audit.share_token = uuid4()
        audit.save(update_fields=["share_token"])
        self.sign_in()
        saved = self.client.post(f"/api/audits/{audit.id}/versions/", {"note": "Initial"}, format="json")
        self.assertEqual(saved.data["label"], "V1.0")
        Finding.objects.create(
            audit=audit, module=audit.modules.first(), title="Added after V1.0", evidence="e",
            impact="i", recommendation="r", priority="critical",
        )
        self.client.force_authenticate(user=None)
        html = self.client.get(f"/api/shared-audits/{audit.share_token}/report/").content.decode()
        self.assertIn("V1.0", html)
        self.assertNotIn("Added after V1.0", html)

    def test_public_report_handles_an_empty_audit(self):
        from uuid import uuid4

        audit = Audit.objects.create(client="Empty Co", owner=self.owner, share_token=uuid4())
        page = self.client.get(f"/api/shared-audits/{audit.share_token}/report/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Empty Co", page.content.decode())

    # ---- Website image capture -------------------------------------------------------------

    def fake_capture(self, label="v1"):
        jpg = b"\xff\xd8\xff\xe0" + label.encode() * 10
        return {
            "site": {"url": "https://www.example.com/", "reachable": True},
            "images": [
                {"slot": "home-desktop", "caption": "example.com · Homepage (desktop)", "source_url": "https://www.example.com/", "body": jpg, "ext": "jpg"},
                {"slot": "home-mobile", "caption": "example.com · Homepage (mobile)", "source_url": "https://www.example.com/", "body": jpg, "ext": "jpg"},
            ],
            "missed": ["example.com · About page"],
        }

    def test_capture_images_saves_evidence_replaces_old_and_feeds_public_report(self):
        from unittest.mock import patch
        from uuid import uuid4

        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            audit = self.make_reportable_audit()
            audit.website_url = "https://www.example.com"
            audit.share_token = uuid4()
            audit.save()
            website = AuditModule.objects.create(audit=audit, key="website", title="Website experience", category="OWNED CHANNELS")
            self.sign_in()
            saved = self.client.post(f"/api/audits/{audit.id}/versions/", {"note": "Before capture"}, format="json")
            self.assertEqual(saved.status_code, 201)

            with patch("audits.views.capture_site", return_value=self.fake_capture("v1")):
                first = self.client.post(f"/api/audits/{audit.id}/capture-images/", {}, format="json")
            self.assertEqual(first.status_code, 201)
            self.assertEqual(first.data["captured"], 2)
            self.assertIn("About page", first.data["message"])
            self.assertEqual(first.data["evidence_counts"], {"website": 2})
            first_items = list(Evidence.objects.filter(audit=audit))
            self.assertTrue(all(item.module_id == website.id for item in first_items))
            self.assertTrue(all(os.path.basename(item.attachment.name).startswith("site-capture-") for item in first_items))
            first_paths = [item.attachment.path for item in first_items]

            with self.captureOnCommitCallbacks(execute=True):
                with patch("audits.views.capture_site", return_value=self.fake_capture("v2")):
                    second = self.client.post(f"/api/audits/{audit.id}/capture-images/", {}, format="json")
            self.assertEqual(second.status_code, 201)
            self.assertEqual(Evidence.objects.filter(audit=audit).count(), 2)
            self.assertTrue(all(not os.path.exists(path) for path in first_paths))
            new_ids = sorted(Evidence.objects.filter(audit=audit).values_list("id", flat=True))

            self.client.force_authenticate(user=None)
            self.client.credentials()
            html = self.client.get(f"/api/shared-audits/{audit.share_token}/report/").content.decode()
            self.assertIn("V1.0", html)  # the version was saved before the capture, images still show
            for evidence_id in new_ids:
                self.assertIn(f"/api/shared-audits/{audit.share_token}/evidence/{evidence_id}/", html)
            self.assertNotIn("s.wordpress.com/mshots", html)
            served = self.client.get(f"/api/shared-audits/{audit.share_token}/evidence/{new_ids[0]}/")
            self.assertEqual(served.status_code, 200)
            self.assertTrue(b"".join(served.streaming_content).startswith(b"\xff\xd8\xff"))
            served.close()

    def test_website_screenshots_upload_and_automatic_cache(self):
        import io
        from unittest.mock import patch
        from PIL import Image as PILImage
        from .views import build_pdf_context, snapshot_audit
        from .site_images import site_images, slot_of

        def picture(fmt, size):
            buffer = io.BytesIO()
            PILImage.new("RGB", size, (20, 120, 90)).save(buffer, format=fmt)
            return buffer.getvalue()

        png, jpg = picture("PNG", (1280, 800)), picture("JPEG", (390, 844))
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            audit = self.make_reportable_audit()
            audit.website_url = "https://www.example.com"
            audit.save()
            AuditModule.objects.create(audit=audit, key="website", title="Website experience", category="OWNED CHANNELS")
            self.sign_in()
            url = f"/api/audits/{audit.id}/website-images/"
            self.assertEqual(self.client.post(url, {"slot": "banner", "attachment": SimpleUploadedFile("a.png", png)}, format="multipart").status_code, 400)
            self.assertEqual(self.client.post(url, {"slot": "home-desktop", "attachment": SimpleUploadedFile("a.png", b"not an image")}, format="multipart").status_code, 400)
            first = self.client.post(url, {"slot": "home-desktop", "attachment": SimpleUploadedFile("home.png", png)}, format="multipart")
            self.assertEqual(first.status_code, 201, first.data)
            again = self.client.post(url, {"slot": "home-desktop", "attachment": SimpleUploadedFile("home2.png", png)}, format="multipart")
            self.assertEqual(again.status_code, 201)
            self.assertEqual([slot_of(item) for item in site_images(audit)], ["home-desktop"])  # replaced, not added

            # The PDF fills the empty mobile slot once and saves it; the uploaded desktop image is kept
            with override_settings(SITE_CAPTURE_AUTO=True), patch("audits.site_images.capture_screenshot", return_value=jpg) as shot:
                self.assertEqual(self.client.get(f"/api/audits/{audit.id}/report/").status_code, 200)
                self.assertEqual(shot.call_count, 1)
                self.assertEqual(self.client.get(f"/api/audits/{audit.id}/report/").status_code, 200)
                self.assertEqual(shot.call_count, 1)  # cached: not fetched again
            items = site_images(audit)
            self.assertEqual([slot_of(item) for item in items], ["home-desktop", "home-mobile"])
            self.assertEqual(items[0].notes, "Uploaded by the audit team.")
            context = build_pdf_context(snapshot_audit(audit), captures=items)
            website = next(area for area in context["areas"] if area["key"] == "website")
            self.assertEqual(len(website["images"]), 2)
            self.assertIsNotNone(context["cover_image"])

            # "Capture again" replaces only the automatic images
            with patch("audits.views.capture_site", return_value=self.fake_capture("v3")):
                self.assertEqual(self.client.post(f"/api/audits/{audit.id}/capture-images/", {}, format="json").status_code, 201)
            items = site_images(audit)
            self.assertEqual([slot_of(item) for item in items], ["home-desktop", "home-mobile"])
            self.assertEqual(items[0].id, again.data["id"])

    def test_capture_images_without_website_module_goes_to_overview(self):
        from unittest.mock import patch
        from uuid import uuid4

        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            audit = self.make_reportable_audit()
            audit.website_url = "https://www.example.com"
            audit.share_token = uuid4()
            audit.save()
            self.sign_in()
            with patch("audits.views.capture_site", return_value=self.fake_capture()):
                response = self.client.post(f"/api/audits/{audit.id}/capture-images/", {}, format="json")
            self.assertEqual(response.status_code, 201)
            self.assertEqual(response.data["evidence_counts"], {"seo": 2})
            html = self.client.get(f"/api/shared-audits/{audit.share_token}/report/").content.decode()
            first_id = Evidence.objects.filter(audit=audit).order_by("id").first().id
            self.assertIn(f"/evidence/{first_id}/", html)
            self.assertNotIn("s.wordpress.com/mshots", html)
            self.assertIn("Homepage (desktop)", html)

    def test_capture_images_errors_keep_existing_images(self):
        from unittest.mock import patch

        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            audit = self.make_reportable_audit()
            self.sign_in()
            missing = self.client.post(f"/api/audits/{audit.id}/capture-images/", {}, format="json")
            self.assertEqual(missing.status_code, 400)
            self.assertIn("website is missing", missing.data["detail"])

            audit.website_url = "https://www.example.com"
            audit.save()
            with patch("audits.views.capture_site", return_value=self.fake_capture()):
                self.client.post(f"/api/audits/{audit.id}/capture-images/", {}, format="json")
            empty = {"site": {"url": "https://www.example.com/", "reachable": False}, "images": [], "missed": []}
            with patch("audits.views.capture_site", return_value=empty):
                failed = self.client.post(f"/api/audits/{audit.id}/capture-images/", {}, format="json")
            self.assertEqual(failed.status_code, 400)
            self.assertIn("could not be opened", failed.data["detail"])
            self.assertEqual(Evidence.objects.filter(audit=audit).count(), 2)

            other = Audit.objects.create(client="Not mine", owner=self.other_user, website_url="https://example.org")
            AuditModule.objects.create(audit=other, key="website", title="Website", category="OWNED CHANNELS")
            self.assertEqual(self.client.post(f"/api/audits/{other.id}/capture-images/", {}, format="json").status_code, 404)

    def test_site_capture_refuses_private_addresses(self):
        from .site_capture import CaptureError, capture_site

        for address in ("http://127.0.0.1/", "http://10.0.0.5/", "http://169.254.169.254/latest", "", "not a site"):
            with self.subTest(address=address):
                with self.assertRaises(CaptureError):
                    capture_site(address)

    def test_site_capture_reads_pages_and_retries_screenshots(self):
        import base64
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading
        from unittest.mock import patch

        from . import site_capture

        png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
        ) + b"\0" * 5000
        calls = {}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send(self, body, content_type, code=200):
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                port = self.server.server_address[1]
                if self.path == "/":
                    html = (
                        f"<html><head><title>Acme | Home</title><meta property='og:image' content='/og.webp'></head><body>"
                        f"<a href='/services'>Services</a><a href='/login'>Login</a><a href='/about-us'>About</a>"
                        f"<a href='https://other.example/x'>x</a></body></html>"
                    )
                    self.send(html.encode(), "text/html; charset=utf-8")
                elif self.path == "/og.webp":
                    self.send(b"RIFF....WEBP", "image/webp")
                elif self.path.startswith("/mshots/"):
                    calls[self.path] = calls.get(self.path, 0) + 1
                    if calls[self.path] == 1:
                        self.send_response(307)
                        self.send_header("Location", f"http://127.0.0.1:{port}/default")
                        self.end_headers()
                    else:
                        self.send(png, "image/png")
                elif self.path == "/default":
                    self.send(b"GIF89a", "image/gif")
                else:
                    self.send(b"not found", "text/plain", 404)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            with override_settings(
                SITE_CAPTURE_ALLOW_PRIVATE=True, SITE_CAPTURE_MSHOTS_BASE=f"{base}/mshots/", SITE_CAPTURE_DEADLINE=30,
            ), patch.object(site_capture, "MSHOTS_WAITS", [0, 0, 0]):
                result = site_capture.capture_site(base + "/")
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(result["site"]["pages"], [f"{base}/services", f"{base}/about-us"])
        self.assertEqual([image["slot"] for image in result["images"]], ["home-desktop", "home-mobile", "page-1", "page-2"])
        self.assertTrue(all(image["ext"] == "png" for image in result["images"]))
        self.assertEqual(result["missed"], [])
        self.assertIn("Services page", result["images"][2]["caption"])

    # ---- Short report links: /audit/<code>/ -------------------------------------------------

    def test_share_creates_short_report_link_with_html_and_pdf(self):
        import fitz

        audit = self.make_reportable_audit()
        self.sign_in()
        shared = self.client.post(f"/api/audits/{audit.id}/share/", {}, format="json")
        self.assertEqual(shared.status_code, 200)
        code = shared.data["code"]
        self.assertRegex(code, r"^[A-HJ-NP-Z2-9]{8}$")
        self.assertTrue(shared.data["report_url"].endswith(f"/audit/{code}/"))
        again = self.client.post(f"/api/audits/{audit.id}/share/", {}, format="json")
        self.assertEqual(again.data["code"], code)  # same link every time
        detail = self.client.get(f"/api/audits/{audit.id}/")
        self.assertEqual(detail.data["share_code"], code)
        self.assertTrue(detail.data["report_url"].endswith(f"/audit/{code}/"))

        self.client.credentials()
        page = self.client.get(f"/audit/{code}/")
        self.assertEqual(page.status_code, 200)
        html = page.content.decode()
        self.assertIn("Quarterly report client", html)
        self.assertIn(f"/audit/{code}/pdf/", html)
        self.assertIn("product of Virtual Employee", html)
        self.assertEqual(self.client.get(f"/audit/{code.lower()}/").status_code, 200)
        self.assertEqual(self.client.get(f"/audit/{code}").status_code, 301)

        pdf = self.client.get(f"/audit/{code}/pdf/")
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        document = fitz.open(stream=b"".join(pdf.streaming_content), filetype="pdf")
        text = "".join(page.get_text() for page in document)
        self.assertIn("Virtual Employee", text)
        self.assertTrue(document[0].get_images(), "the cover should carry the Virtual Employee logo")
        document.close()

        self.sign_in()
        self.client.post(f"/api/audits/{audit.id}/revoke_share/", {}, format="json")
        self.client.credentials()
        self.assertEqual(self.client.get(f"/audit/{code}/").status_code, 404)
        self.assertEqual(self.client.get(f"/audit/{code}/pdf/").status_code, 404)
        self.assertEqual(self.client.get("/audit/ZZZZZZZZ/").status_code, 404)
        audit.refresh_from_db()
        self.assertIsNone(audit.share_code)
