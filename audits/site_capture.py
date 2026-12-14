"""Capture images of a client's website for the report (no browser needed on our server).

* Reads the homepage with a plain HTTP request to find its preview image (og:image)
  and a couple of important inner pages (About, Services, Contact...).
* Screenshots come from the free WordPress.com mShots service, which renders the page
  on WordPress's servers. The first request usually returns a "generating" placeholder,
  so we retry for a while.
* Only PNG/JPEG images are kept, because those are the evidence types the report shows.

Settings (all optional):
  SITE_CAPTURE_MSHOTS_BASE   default https://s.wordpress.com/mshots/v1/
  SITE_CAPTURE_DEADLINE      seconds for the whole capture, default 90 (gunicorn timeout is 120)
  SITE_CAPTURE_ALLOW_PRIVATE allow local/private addresses, default False (tests only)
"""

from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
import ipaddress
import logging
import os
import re
import socket
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urljoin, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from django.conf import settings

logger = logging.getLogger("auditpulse")

CAPTURE_PREFIX = "site-capture-"
CAPTURE_NOTE = "Captured automatically from the website."
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36 AuditPulse/1.0"
)
MAX_HTML_BYTES = 3 * 1024 * 1024
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_INNER_PAGES = 2
MSHOTS_WAITS = [0, 5, 8, 12, 15]  # seconds between attempts while WordPress renders the page

# Inner pages worth showing, in order of preference.
PAGE_KEYWORDS = [
    "service", "product", "solution", "about", "pricing", "price", "contact",
    "location", "shop", "portfolio", "work", "case", "team", "care", "menu",
]
SKIP_LINK = re.compile(
    r"(login|signin|sign-in|register|cart|checkout|account|privacy|cookie|terms|wp-admin|feed|\.pdf$|\.jpg$|\.png$|\.zip$)",
    re.I,
)


class CaptureError(ValueError):
    """The website address cannot be captured (shown to the user)."""


def is_captured_evidence(evidence):
    """True for evidence created by the website capture (recognised by its file name)."""
    attachment = getattr(evidence, "attachment", None)
    return bool(attachment) and os.path.basename(attachment.name).startswith(CAPTURE_PREFIX)


def _setting(name, default):
    return getattr(settings, name, default)


def normalise_url(url):
    url = (url or "").strip()
    if not url:
        raise CaptureError("The target website is missing. Add it in Client profile first.")
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    parsed = urlparse(url)
    if not parsed.hostname or "." not in parsed.hostname:
        raise CaptureError(f"'{url}' is not a valid website address. Fix it in Client profile.")
    return url


def _check_public_host(url):
    """Refuse addresses on our own network (e.g. 127.0.0.1, 10.x, cloud metadata)."""
    if _setting("SITE_CAPTURE_ALLOW_PRIVATE", False):
        return
    host = urlparse(url).hostname or ""
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(host, None)}
    except socket.gaierror as error:
        raise URLError(f"cannot find {host}") from error
    for address in addresses:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
        if not ip.is_global:
            raise CaptureError(f"{host} points to a private address and cannot be captured.")


class _SafeRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_public_host(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = build_opener(_SafeRedirects)


def fetch(url, max_bytes, timeout=20):
    """Return (body_bytes, content_type, final_url). Raises OSError/HTTPError/CaptureError."""
    if urlparse(url).scheme not in {"http", "https"}:
        raise URLError(f"unsupported address {url}")
    _check_public_host(url)
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    with _opener.open(request, timeout=timeout) as response:
        body = response.read(max_bytes + 1)
        if len(body) > max_bytes:
            raise OSError(f"{url} is larger than {max_bytes // (1024 * 1024)} MB.")
        return body, response.headers.get("Content-Type", ""), response.geturl()


class _PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self._in_title = False
        self.meta = {}
        self.links = []

    def handle_starttag(self, tag, attrs):
        attrs = {key.lower(): (value or "") for key, value in attrs}
        if tag == "title":
            self._in_title = True
        elif tag == "meta":
            key = (attrs.get("property") or attrs.get("name") or "").lower()
            if key and attrs.get("content"):
                self.meta.setdefault(key, attrs["content"].strip())
        elif tag == "a" and attrs.get("href"):
            self.links.append(attrs["href"])

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title and len(self.title) < 200:
            self.title += data


def _same_site(url, base):
    return urlparse(url).netloc.lower().removeprefix("www.") == urlparse(base).netloc.lower().removeprefix("www.")


def _pick_inner_pages(links, base, limit):
    seen, candidates = set(), []
    home_path = urlparse(base).path.rstrip("/")
    for href in links:
        absolute = urljoin(base, href.split("#", 1)[0]).rstrip("/")
        parsed = urlparse(absolute)
        if parsed.scheme not in {"http", "https"} or not _same_site(absolute, base):
            continue
        if parsed.path.rstrip("/") in {"", home_path} or SKIP_LINK.search(absolute) or parsed.query:
            continue
        key = parsed.path.lower()
        if key in seen:
            continue
        seen.add(key)
        rank = next((index for index, word in enumerate(PAGE_KEYWORDS) if word in key), len(PAGE_KEYWORDS))
        candidates.append((rank, key.count("/"), absolute))
    candidates.sort()
    return [url for _, _, url in candidates[:limit]]


def _sitemap_pages(base, limit):
    try:
        body, _, _ = fetch(urljoin(base, "/sitemap.xml"), MAX_HTML_BYTES, timeout=10)
    except (HTTPError, URLError, OSError, ValueError):
        return []
    urls = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", body.decode("utf-8", "replace"))
    pages = [url for url in urls if not url.endswith(".xml") and _same_site(url, base)]
    return _pick_inner_pages(pages, base, limit)


def inspect_site(url, max_pages=MAX_INNER_PAGES):
    """What we can learn from the homepage. Never raises for network problems."""
    info = {"url": url, "name": "", "preview_image": "", "pages": [], "reachable": False}
    try:
        body, content_type, final_url = fetch(url, MAX_HTML_BYTES, timeout=15)
    except CaptureError:
        raise
    except (HTTPError, URLError, OSError, ValueError) as error:
        logger.warning("   capture: could not open %s: %s", url, error)
        return info
    info["reachable"] = True
    info["url"] = final_url
    charset = re.search(r"charset=([\w-]+)", content_type or "")
    try:
        html = body.decode(charset.group(1) if charset else "utf-8", "replace")
    except LookupError:
        html = body.decode("utf-8", "replace")
    parser = _PageParser()
    try:
        parser.feed(html)
    except Exception as error:  # malformed HTML should never stop the capture
        logger.warning("   capture: could not fully read %s: %s", url, error)
    meta = parser.meta
    info["name"] = (meta.get("og:site_name") or parser.title.split("|")[0].split(" - ")[0]).strip()
    preview = meta.get("og:image") or meta.get("og:image:url") or meta.get("twitter:image")
    if preview:
        info["preview_image"] = urljoin(final_url, preview)
    pages = _pick_inner_pages(parser.links, final_url, max_pages)
    if len(pages) < max_pages:
        extra = [page for page in _sitemap_pages(final_url, max_pages) if page not in pages]
        pages += extra[: max_pages - len(pages)]
    info["pages"] = pages
    return info


def image_extension(body):
    """'png' or 'jpg' from the file's first bytes, otherwise None (webp, gif, svg... are skipped)."""
    if body.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if body.startswith(b"\xff\xd8\xff"):
        return "jpg"
    return None


def mshots_url(page_url, width, height, viewport_width=None, viewport_height=None):
    params = {"w": width, "h": height}
    if viewport_width:
        params.update({"vpw": viewport_width, "vph": viewport_height})
    base = _setting("SITE_CAPTURE_MSHOTS_BASE", "https://s.wordpress.com/mshots/v1/")
    return f"{base}{quote(page_url, safe='')}?{urlencode(params)}"


def capture_screenshot(page_url, width, height, viewport_width=None, viewport_height=None, deadline=None):
    """Screenshot bytes from mShots, or None if WordPress did not finish before the deadline."""
    url = mshots_url(page_url, width, height, viewport_width, viewport_height)
    for attempt, wait in enumerate(MSHOTS_WAITS, start=1):
        remaining = (deadline - time.monotonic()) if deadline else 60
        if wait:
            if remaining <= wait + 3:
                break
            time.sleep(wait)
            remaining -= wait
        try:
            body, content_type, final_url = fetch(url, MAX_IMAGE_BYTES, timeout=max(3, min(25, remaining)))
        except (HTTPError, URLError, OSError, ValueError) as error:
            logger.info("   capture: screenshot attempt %s for %s failed: %s", attempt, page_url, error)
            continue
        if "/default" in final_url or "gif" in content_type or len(body) <= 4000:
            continue  # still the "generating" placeholder
        if image_extension(body):
            return body
    logger.warning("   capture: no screenshot for %s (WordPress did not finish in time)", page_url)
    return None


def download_image(url, deadline=None):
    remaining = (deadline - time.monotonic()) if deadline else 20
    if remaining < 3:
        return None
    try:
        body, _, _ = fetch(url, MAX_IMAGE_BYTES, timeout=min(20, remaining))
    except (HTTPError, URLError, OSError, ValueError) as error:
        logger.info("   capture: could not download %s: %s", url, error)
        return None
    return body if image_extension(body) else None


def page_label(page_url):
    path = urlparse(page_url).path.strip("/").split("/")[-1]
    words = path.replace("-", " ").replace("_", " ").strip()
    return (words[:1].upper() + words[1:]) if words else "Page"


def capture_site(website):
    """Return {'site': info, 'images': [{'slot', 'caption', 'source_url', 'body', 'ext'}], 'missed': [...]}.

    Images come back in report order: desktop, mobile, inner pages, social preview.
    Raises CaptureError when the address itself is not usable.
    """
    started = time.monotonic()
    deadline = started + float(_setting("SITE_CAPTURE_DEADLINE", 90))
    url = normalise_url(website)
    site = inspect_site(url)
    home = site["url"]
    domain = (urlparse(home).hostname or "").removeprefix("www.")

    jobs = [
        ("home-desktop", f"{domain} · Homepage (desktop)", home, (1280, 960, None, None)),
        ("home-mobile", f"{domain} · Homepage (mobile)", home, (390, 844, 390, 844)),
    ]
    for index, page in enumerate(site["pages"], start=1):
        jobs.append((f"page-{index}", f"{domain} · {page_label(page)} page", page, (1280, 960, None, None)))

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [
            (slot, caption, page, pool.submit(capture_screenshot, page, *size, deadline=deadline))
            for slot, caption, page, size in jobs
        ]
        preview_future = pool.submit(download_image, site["preview_image"], deadline) if site["preview_image"] else None
        results = [(slot, caption, page, future.result()) for slot, caption, page, future in futures]
        preview = preview_future.result() if preview_future else None

    images, missed = [], []
    for slot, caption, page, body in results:
        if body:
            images.append({"slot": slot, "caption": caption, "source_url": page, "body": body, "ext": image_extension(body)})
        else:
            missed.append(caption)
    if preview:
        images.append({
            "slot": "social-preview", "caption": f"{domain} · Social preview image",
            "source_url": site["preview_image"], "body": preview, "ext": image_extension(preview),
        })
    logger.info(
        "   capture: %s -> %s image(s), %s missed, %.1fs",
        domain, len(images), len(missed), time.monotonic() - started,
    )
    return {"site": site, "images": images, "missed": missed}
