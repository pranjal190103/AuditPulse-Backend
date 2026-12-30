"""Website screenshots for the report: uploaded by the audit team, or taken automatically.

Slots (file names start with CAPTURE_PREFIX so the report knows them):
  home-desktop   homepage on a computer (also used on the report cover)
  home-mobile    homepage on a phone
  page-1         another key page (service, product, booking...)

CACHING: automatic screenshots are saved as evidence on the audit the first time they are fetched
(when the report or the PDF is opened, or the client profile is saved). After that, every HTML view and
PDF download uses the saved images, so repeated downloads don't hit the screenshot service again and the
report opens quickly. If the client's website changes a lot, use "Capture again" in Final report
(or upload new images in Client profile) to replace them.

Screenshots the team uploads are never replaced automatically; only empty slots are filled.

Settings (optional):
  SITE_CAPTURE_AUTO           fill empty slots automatically, default True (tests turn it off)
  SITE_CAPTURE_AUTO_DEADLINE  seconds to wait for automatic screenshots before a PDF, default 25
"""

import logging
import os
import threading
import time
from urllib.parse import urlparse

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import close_old_connections

from .site_capture import CAPTURE_NOTE, CAPTURE_PREFIX, CaptureError, capture_screenshot, image_extension, is_captured_evidence, normalise_url

logger = logging.getLogger("auditpulse")

UPLOAD_NOTE = "Uploaded by the audit team."
SLOTS = {  # slot: (caption, screenshot size for the automatic version, or None = upload only)
    "home-desktop": ("Homepage (desktop)", (1280, 960, None, None)),
    "home-mobile": ("Homepage (mobile)", (390, 844, 390, 844)),
    "page-1": ("Key page", None),
}
SLOT_ORDER = ["home-desktop", "home-mobile", "page-1", "page-2", "social-preview"]
AUTO_SLOTS = [slot for slot, (_, size) in SLOTS.items() if size]

_running = set()  # audits being filled right now, so two requests don't fetch the same images
_running_lock = threading.Lock()


def slot_of(evidence):
    """'home-desktop', 'page-1'... from a captured evidence item, or ''."""
    if not is_captured_evidence(evidence):
        return ""
    name = os.path.basename(evidence.attachment.name)[len(CAPTURE_PREFIX):]
    return name.rsplit(".", 1)[0].split("_", 1)[0]  # storage may add "_abc12" to keep names unique


def slot_rank(evidence):
    slot = slot_of(evidence)
    return (SLOT_ORDER.index(slot) if slot in SLOT_ORDER else len(SLOT_ORDER), evidence.id)


def is_uploaded(evidence):
    return evidence.notes == UPLOAD_NOTE


def site_images(audit):
    """The audit's website screenshots (uploaded or automatic), in report order."""
    items = [item for item in audit.evidence.select_related("module").exclude(attachment="") if is_captured_evidence(item)]
    return sorted(items, key=slot_rank)


def domain_of(audit):
    return (urlparse(audit.website_url or "").hostname or "").removeprefix("www.")


def website_module(audit):
    return audit.modules.filter(key="website").first() or audit.modules.order_by("id").first()


def save_slot(audit, slot, body, ext, user, uploaded):
    """Save one screenshot into a slot, replacing what was there."""
    module = website_module(audit)
    if module is None:
        return None
    for item in site_images(audit):
        if slot_of(item) == slot:
            name, storage = item.attachment.name, item.attachment.storage
            item.delete()
            storage.delete(name)
    caption, _ = SLOTS.get(slot, (slot.replace("-", " ").title(), None))
    domain = domain_of(audit)
    from .models import Evidence

    evidence = Evidence(
        audit=audit, module=module, added_by=user or audit.owner,
        label=(f"{domain} · {caption}" if domain else caption)[:180],
        source_url=(audit.website_url or "")[:1000],
        notes=UPLOAD_NOTE if uploaded else CAPTURE_NOTE,
    )
    evidence.attachment.save(f"{CAPTURE_PREFIX}{slot}.{ext}", ContentFile(body), save=False)
    evidence.save()
    return evidence


def missing_auto_slots(audit):
    taken = {slot_of(item) for item in site_images(audit)}
    return [slot for slot in AUTO_SLOTS if slot not in taken]


def fill_missing(audit, deadline_seconds=None):
    """Take automatic screenshots for empty slots and save them (the cache). Returns how many were saved.

    Never raises: the report still works without them.
    """
    if not getattr(settings, "SITE_CAPTURE_AUTO", True) or not (audit.website_url or "").strip() or audit.modules.count() == 0:
        return 0
    slots = missing_auto_slots(audit)
    if not slots:
        return 0
    with _running_lock:
        if audit.pk in _running:
            return 0
        _running.add(audit.pk)
    saved = 0
    try:
        url = normalise_url(audit.website_url)
        deadline = time.monotonic() + float(deadline_seconds or getattr(settings, "SITE_CAPTURE_AUTO_DEADLINE", 25))
        for slot in slots:
            body = capture_screenshot(url, *SLOTS[slot][1], deadline=deadline)
            ext = image_extension(body) if body else None
            if ext and slot in missing_auto_slots(audit):  # the team may have uploaded one meanwhile
                save_slot(audit, slot, body, ext, None, uploaded=False)
                saved += 1
        if saved:
            logger.info("   site images: cached %s automatic screenshot(s) for %s", saved, audit.client)
    except CaptureError as error:
        logger.info("   site images: skipped for %s: %s", audit.client, error)
    except Exception:  # never break a report because of a screenshot
        logger.exception("   site images: automatic screenshots failed for %s", audit.client)
    finally:
        with _running_lock:
            _running.discard(audit.pk)
    return saved


def fill_missing_in_background(audit_id, deadline_seconds=90):
    """Same as fill_missing, without making the person wait (used for the web report and after saving)."""
    if not getattr(settings, "SITE_CAPTURE_AUTO", True):
        return

    def run():
        close_old_connections()
        try:
            from .models import Audit

            audit = Audit.objects.filter(pk=audit_id).first()
            if audit is not None:
                fill_missing(audit, deadline_seconds)
        finally:
            close_old_connections()

    threading.Thread(target=run, name=f"site-images-{audit_id}", daemon=True).start()
