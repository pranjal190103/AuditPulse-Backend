"""Terminal logging for AuditPulse.

Every API request prints one line when it starts and one when it finishes,
with the status code, how long it took and how many database queries it ran:

    [16:05:12] INFO  -> POST /api/auth/token/
    [16:05:13] INFO  <- 200 POST /api/auth/token/  842 ms  (3 queries, 4 ms in DB)  user=anonymous

Requests slower than AUDITPULSE_SLOW_REQUEST_MS (default 1000 ms) are marked SLOW.
Set AUDITPULSE_LOG_LEVEL=WARNING in the environment to hide these lines.
"""

import logging
import os
import time

from django.db import connection

logger = logging.getLogger("auditpulse")

SLOW_REQUEST_MS = int(os.environ.get("AUDITPULSE_SLOW_REQUEST_MS", "1000"))
SKIPPED_PREFIXES = ("/static/", "/media/", "/favicon")


def mask_email(email):
    """Show enough of an email to recognise it in logs without printing it in full."""
    email = (email or "").strip()
    if "@" not in email:
        return "(no email)" if not email else email[:2] + "***"
    name, domain = email.split("@", 1)
    return f"{name[:2]}***@{domain}"


class _QueryCounter:
    def __init__(self):
        self.count = 0
        self.seconds = 0.0

    def __call__(self, execute, sql, params, many, context):
        started = time.perf_counter()
        try:
            return execute(sql, params, many, context)
        finally:
            self.count += 1
            self.seconds += time.perf_counter() - started


class RequestTimingMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path.startswith(SKIPPED_PREFIXES):
            return self.get_response(request)

        label = f"{request.method} {request.path}"
        logger.info("-> %s", label)
        counter = _QueryCounter()
        started = time.perf_counter()
        try:
            with connection.execute_wrapper(counter):
                response = self.get_response(request)
        except Exception:
            elapsed_ms = (time.perf_counter() - started) * 1000
            logger.exception("!! %s crashed after %.0f ms", label, elapsed_ms)
            raise

        elapsed_ms = (time.perf_counter() - started) * 1000
        user = getattr(request, "user", None)
        user_label = mask_email(getattr(user, "email", "")) if getattr(user, "is_authenticated", False) else "anonymous"
        message = "<- %s %s  %.0f ms  (%d queries, %.0f ms in DB)  user=%s"
        args = (response.status_code, label, elapsed_ms, counter.count, counter.seconds * 1000, user_label)
        if elapsed_ms >= SLOW_REQUEST_MS:
            logger.warning("SLOW " + message, *args)
        elif response.status_code >= 500:
            logger.error(message, *args)
        elif response.status_code >= 400:
            logger.warning(message, *args)
        else:
            logger.info(message, *args)
        return response
