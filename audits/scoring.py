"""Area scoring agreed with the marketing team (Sanchita Kumari, Dec 2026; updated for v3.5).

Each area has a list of score checks. Every area starts with the 5 checks below, and the auditor can edit,
remove or add checks. Each check is Pass, Partly or Fail.
Suggested score = average of the checks (Pass 100, Partly 50, Fail 0), shown once every check is ticked.
The auditor can type a different score; the typed score is then used.
One rule on top of both: an area with an open High or Critical finding can't score above 69, so it can't show as "Good".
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

CHECK_POINTS = {"pass": 100, "partly": 50, "fail": 0}  # per check, averaged over the area's checks
CHECK_LABELS = {"pass": "Pass", "partly": "Partly", "fail": "Fail"}
SCORE_CAP = 69
CAP_PRIORITIES = {"critical", "high"}
OPEN_STATUSES = {"open", "planned"}  # "done" findings no longer count
MAX_CHECKS = 15
URGENCY_CHOICES = {"", "none", "critical", "high", "medium", "low"}  # "" = automatic, "none" = show a dash


def labels_for(key):
    return list(AREA_CHECKS.get(key, ()))


def default_checks(key):
    """The starting checks of an area, none ticked yet."""
    return [{"label": label, "result": ""} for label in labels_for(key)]


def as_list(key, checks):
    """Checks as a list of {label, result}. Old audits stored {"1": "pass", ...} against the fixed labels."""
    if isinstance(checks, dict):
        return [{"label": label, "result": checks.get(str(index), "")} for index, label in enumerate(labels_for(key), start=1)] if checks else []
    return [item for item in checks or [] if isinstance(item, dict)]


def clean_checks(key, value):
    """A list of {label, result}. Raises ValueError on bad input."""
    if value in (None, ""):
        return []
    if isinstance(value, dict):
        value = as_list(key, value)
    if not isinstance(value, list):
        raise ValueError("Checks must be a list.")
    if len(value) > MAX_CHECKS:
        raise ValueError(f"An area can have up to {MAX_CHECKS} checks.")
    clean = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("Each check needs a label and a result.")
        label = str(item.get("label") or "").strip()
        result = item.get("result") or ""
        if not label:
            raise ValueError("Each check needs a label.")
        if len(label) > 160:
            raise ValueError("Check labels can be up to 160 characters.")
        if result not in CHECK_POINTS and result != "":
            raise ValueError("Each check must be Pass, Partly or Fail.")
        clean.append({"label": label, "result": result})
    return clean


def suggested_score(key, checks):
    """Score from the checks, or None until every check is ticked."""
    checks = as_list(key, checks)
    if not checks or any(item.get("result") not in CHECK_POINTS for item in checks):
        return None
    return round(sum(CHECK_POINTS[item["result"]] for item in checks) / len(checks))


def check_points(key, checks):
    """Points each check adds to the suggested score (100 / number of checks for a Pass)."""
    checks = as_list(key, checks)
    share = 100 / len(checks) if checks else 0
    return [None if item.get("result") not in CHECK_POINTS else round(CHECK_POINTS[item["result"]] * share / 100, 1) for item in checks]


def has_cap_finding(findings):
    """findings: objects or dicts with priority and status."""
    for finding in findings:
        priority = finding.get("priority") if isinstance(finding, dict) else finding.priority
        status = (finding.get("status") if isinstance(finding, dict) else finding.status) or "open"
        if priority in CAP_PRIORITIES and status in OPEN_STATUSES:
            return True
    return False


def effective_score(key, typed_score, checks, findings, not_covered=False, manual=False):
    """The score the app and the reports show, and how it was worked out.

    source: "typed" (the auditor's number) or "checks" (the suggested score). The 69 cap applies to both.
    """
    if not_covered:
        return {"score": None, "base": None, "source": None, "capped": False, "cap_finding": False, "suggested": None}
    cap_finding = has_cap_finding(findings)
    suggested = suggested_score(key, checks)
    if (manual or suggested is None) and typed_score is not None:
        base, source = typed_score, "typed"
    else:
        base, source = suggested, ("checks" if suggested is not None else None)
    capped = base is not None and base > SCORE_CAP and cap_finding
    return {"score": SCORE_CAP if capped else base, "base": base, "source": source, "capped": capped,
            "cap_finding": cap_finding, "suggested": suggested}
