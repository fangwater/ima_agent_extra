"""Version markers for source-bound view projection."""

VERSION_KEY = "source_bound_view_sections_version"
LEGACY_VERSION = "source-bound-view-sections-v1"
FIELD_VERSION = "source-bound-view-sections-v2"
VERSION = "source-bound-view-sections-v3"
PINNED_VERSIONS = (FIELD_VERSION, VERSION)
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
