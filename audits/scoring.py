"""Area scoring agreed with the marketing team (Sanchita Kumari, Dec 2026).

Each area has 5 checks. Each check is Pass (20), Partly (10) or Fail (0), so the 5 checks add up to a score out of 100.
There is no extra deduction for findings (a finding usually comes from a failed check, so it has already lost its points).
One rule on top: an area with an open High or Critical finding can't score above 69, so it can't show as "Good".

Audits scored before this existed keep their typed-in score until all 5 checks are ticked.
"""

AREA_CHECKS = {
    "business": (
        "Goal is written and measurable",
        "Target markets are named",
        "Each main service has its own page",
        "Pricing or a price range is shown",
        "Named proof is shown (case studies, client names, reviews)",
    ),
    "website": (
        "Core Web Vitals pass on mobile (real-user data)",
        "Core Web Vitals pass on desktop",
        "Server response under 0.8s on both devices",
        "No broken pages or links on key pages",
        "Enquiry or booking path works on mobile",
    ),
    "seo": (
        "Key pages are indexed",
        "robots.txt and sitemap are correct",
        "Organic traffic stable or growing over 6 months",
        "Clear URL and folder structure",
        "Unique titles and meta descriptions on key pages",
    ),
    "paid": (
        "Campaigns running in target markets",
        "Conversion tracking works",
        "Ads lead to matching landing pages",
        "Cost per lead is tracked",
        "Search terms reviewed regularly",
    ),
    "content": (
        "Content answers buying questions (cost, how to hire or choose)",
        "FAQs on service pages",
        "Key content updated in the last 12 months",
        "Guides link to the matching service page",
        "Proof and brand message consistent across pages",
    ),
    "social": (
        "Active on the channels the audience uses (posts in last 30 days)",
        "Posts link to service pages or guides",
        "Replies to comments and questions",
        "Client stories or proof used",
        "Profiles complete and match the website",
    ),
    "measurement": (
        "GA4 and Search Console set up and verified",
        "Enquiry conversions tracked",
        "Leads traced to landing page and channel",
        "Regular report links SEO work to results",
        "Target-market segment set up",
    ),
    "competitors": (
        "2 to 3 named competitors reviewed",
        "Clear difference stated on the site",
        "Pricing and proof compared",
        "Competitor content gaps identified",
        "Ranking position checked on main buyer searches",
    ),
}

CHECK_POINTS = {"pass": 20, "partly": 10, "fail": 0}
CHECK_LABELS = {"pass": "Pass", "partly": "Partly", "fail": "Fail"}
SCORE_CAP = 69
CAP_PRIORITIES = {"critical", "high"}
OPEN_STATUSES = {"open", "planned"}  # "done" findings no longer count


def labels_for(key):
    return list(AREA_CHECKS.get(key, ()))


def clean_checks(key, value):
    """{"1": "pass", ...} with only valid check numbers and results. Raises ValueError on bad input."""
    if value in (None, ""):
        return {}
    if not isinstance(value, dict):
        raise ValueError("Checks must be an object.")
    count = len(AREA_CHECKS.get(key, ()))
    clean = {}
    for number, result in value.items():
        if result in (None, ""):
            continue
        if str(number) not in {str(index) for index in range(1, count + 1)}:
            raise ValueError(f"This area has {count} checks.")
        if result not in CHECK_POINTS:
            raise ValueError("Each check must be Pass, Partly or Fail.")
        clean[str(number)] = result
    return clean


def checks_total(key, checks):
    """Score from the checks, or None until every check of the area is ticked."""
    count = len(AREA_CHECKS.get(key, ()))
    checks = checks or {}
    if not count or any(str(index) not in checks for index in range(1, count + 1)):
        return None
    return sum(CHECK_POINTS[checks[str(index)]] for index in range(1, count + 1))


def has_cap_finding(findings):
    """findings: objects or dicts with priority and status."""
    for finding in findings:
        priority = finding.get("priority") if isinstance(finding, dict) else finding.priority
        status = (finding.get("status") if isinstance(finding, dict) else finding.status) or "open"
        if priority in CAP_PRIORITIES and status in OPEN_STATUSES:
            return True
    return False


def effective_score(key, typed_score, checks, findings, not_covered=False):
    """The score the app and the reports show, and how it was worked out."""
    if not_covered:
        return {"score": None, "base": None, "source": None, "capped": False, "cap_finding": False}
    cap_finding = has_cap_finding(findings)  # lets the app show the cap while checks are being ticked
    base = checks_total(key, checks)
    if base is None:
        # typed-in score (audits from before the checks) -- shown as entered
        return {"score": typed_score, "base": typed_score, "source": "typed" if typed_score is not None else None, "capped": False, "cap_finding": cap_finding}
    capped = base > SCORE_CAP and cap_finding
    return {"score": SCORE_CAP if capped else base, "base": base, "source": "checks", "capped": capped, "cap_finding": cap_finding}
