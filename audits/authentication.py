import logging
import time

from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend

from .request_logging import mask_email

logger = logging.getLogger("auditpulse")


class EmailBackend(ModelBackend):
    def authenticate(self, request, username=None, password=None, **kwargs):
        email = (kwargs.get("email") or username or "").strip()
        if not email or not password:
            return None
        user_model = get_user_model()
        started = time.perf_counter()
        try:
            user = user_model.objects.get(email__iexact=email)
        except user_model.DoesNotExist:
            # Hash anyway so a missing account takes as long as a wrong password.
            user_model().set_password(password)
            logger.info("   login: no account for %s (%.0f ms)", mask_email(email), (time.perf_counter() - started) * 1000)
            return None
        lookup_ms = (time.perf_counter() - started) * 1000
        check_started = time.perf_counter()
        password_ok = user.check_password(password)
        check_ms = (time.perf_counter() - check_started) * 1000
        logger.info("   login: user lookup %.0f ms, password check %.0f ms -> %s", lookup_ms, check_ms, "ok" if password_ok else "wrong password")
        if password_ok and self.user_can_authenticate(user):
            return user
        if password_ok:
            logger.info("   login: account %s is inactive", mask_email(email))
        return None
