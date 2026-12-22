MODULE_CATALOG = {
    "business": ("Business & goals", True, "FOUNDATION"),
    "website": ("Website & experience", True, "OWNED CHANNELS"),
    "seo": ("SEO & discoverability", True, "OWNED CHANNELS"),
    "paid": ("Paid media", False, "PAID CHANNELS"),
    "content": ("Content & brand", False, "OWNED CHANNELS"),
    "social": ("Social & community", False, "EARNED CHANNELS"),
    "measurement": ("Measurement & data", True, "FOUNDATION"),
    "competitors": ("Market & competitors", False, "FOUNDATION"),
}

ENGAGEMENT_PACKAGES = {
    "foundation-sprint": {
        "package_name": "Foundation Fix Sprint",
        "price": 4500,
        "cadence": "14-day pilot",
    },
    "omnichannel-scale": {
        "package_name": "Omnichannel Scale Retainer",
        "price": 8500,
        "cadence": "per month",
    },
    "category-dominance": {
        "package_name": "Category Dominance Squad",
        "price": 14500,
        "cadence": "per month",
    },
}


# Optional report sections ("show in the report only when filled"). Keywords also has two row lists.
RESEARCH_FIELDS = {
    "crawl": ("indexed", "excluded", "broken_links", "redirect_chains", "duplicate_titles", "duplicate_meta", "structured_data", "notes"),
    "backlinks": ("referring_domains", "total_backlinks", "authority_score", "authority_source", "unnatural_links", "notes"),
}
