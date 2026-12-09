"""Version markers for source-bound view projection."""

VERSION_KEY = "source_bound_view_sections_version"
LEGACY_VERSION = "source-bound-view-sections-v1"
FIELD_VERSION = "source-bound-view-sections-v2"
METHOD_NOTE_VERSION = "source-bound-view-sections-v3"
BASIS_VERSION = "source-bound-view-sections-v4"
SPREAD_VERSION = "source-bound-view-sections-v5"
MARKET_SIDE_VERSION = "source-bound-view-sections-v6"
PHYSICAL_DRIVER_VERSION = "source-bound-view-sections-v7"
PRODUCT_SENTIMENT_VERSION = "source-bound-view-sections-v8"
CONTRACT_OUTLOOK_VERSION = "source-bound-view-sections-v9"
PAIRED_RISK_VERSION = "source-bound-view-sections-v10"
MORNING_OUTLOOK_VERSION = "source-bound-view-sections-v11"
CAPTION_BODY_VERSION = "source-bound-view-sections-v12"
LIMITED_PRICE_VERSION = "source-bound-view-sections-v13"
REPORTED_PHYSICAL_VERSION = "source-bound-view-sections-v14"
EMOTION_LOGIC_VERSION = "source-bound-view-sections-v15"
EMOTION_SUPPLEMENT_VERSION = "source-bound-view-sections-v16"
CONDITIONAL_SUPPLY_VERSION = "source-bound-view-sections-v17"
SCANNED_DAILY_COMMENT_VERSION = "source-bound-view-sections-v18"
VERSION = SCANNED_DAILY_COMMENT_VERSION
CONDITIONAL_SUPPLY_VERSIONS = (CONDITIONAL_SUPPLY_VERSION, SCANNED_DAILY_COMMENT_VERSION)
EMOTION_SUPPLEMENT_VERSIONS = (EMOTION_SUPPLEMENT_VERSION, *CONDITIONAL_SUPPLY_VERSIONS)
EMOTION_LOGIC_VERSIONS = (EMOTION_LOGIC_VERSION, *EMOTION_SUPPLEMENT_VERSIONS)
REPORTED_PHYSICAL_VERSIONS = (REPORTED_PHYSICAL_VERSION, *EMOTION_LOGIC_VERSIONS)
LIMITED_PRICE_VERSIONS = (LIMITED_PRICE_VERSION, *REPORTED_PHYSICAL_VERSIONS)
CAPTION_BODY_VERSIONS = (CAPTION_BODY_VERSION, *LIMITED_PRICE_VERSIONS)
MORNING_OUTLOOK_VERSIONS = (MORNING_OUTLOOK_VERSION, *CAPTION_BODY_VERSIONS)
PAIRED_RISK_VERSIONS = (PAIRED_RISK_VERSION, *MORNING_OUTLOOK_VERSIONS)
CONTRACT_OUTLOOK_VERSIONS = (CONTRACT_OUTLOOK_VERSION, *PAIRED_RISK_VERSIONS)
PRODUCT_SENTIMENT_VERSIONS = (PRODUCT_SENTIMENT_VERSION, *CONTRACT_OUTLOOK_VERSIONS)
PHYSICAL_DRIVER_VERSIONS = (PHYSICAL_DRIVER_VERSION, *PRODUCT_SENTIMENT_VERSIONS)
MARKET_SIDE_VERSIONS = (MARKET_SIDE_VERSION, *PHYSICAL_DRIVER_VERSIONS)
SPREAD_VERSIONS = (SPREAD_VERSION, *MARKET_SIDE_VERSIONS)
BASIS_VERSIONS = (BASIS_VERSION, *SPREAD_VERSIONS)
METHOD_NOTE_VERSIONS = (METHOD_NOTE_VERSION, *BASIS_VERSIONS)
PINNED_VERSIONS = (FIELD_VERSION, *METHOD_NOTE_VERSIONS)
VERSIONS = (LEGACY_VERSION, *PINNED_VERSIONS)
SECTION_SUFFIX = "+" + VERSION
REQUEST_COPIES_KEY = "request_page_duplicate_version"
REQUEST_COPIES = "request-page-copies-v1"
VERSION_SUFFIX = SECTION_SUFFIX + "+" + REQUEST_COPIES


def pinned_products(policy, requested):
    products = policy.get("projection_report_products")
    if not isinstance(products, list) or not all(isinstance(s, str) for s in products):
        raise ValueError("Source-bound view policy requires frozen report products")
    if requested is not None and list(requested) != products:
        raise ValueError("Requested report products differ from the frozen extraction context")
    return products
