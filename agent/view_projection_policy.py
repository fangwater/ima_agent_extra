"""Version markers for source-bound view projection."""

VERSION_KEY = "source_bound_view_sections_version"
LEGACY_VERSION = "source-bound-view-sections-v1"
VERSION = "source-bound-view-sections-v2"
VERSIONS = (LEGACY_VERSION, VERSION)
VERSION_SUFFIX = "+" + VERSION


def pinned_products(policy, requested):
    products = policy.get("projection_report_products")
    if not isinstance(products, list) or not all(isinstance(s, str) for s in products):
        raise ValueError("Source-bound view policy requires frozen report products")
    if requested is not None and list(requested) != products:
        raise ValueError("Requested report products differ from the frozen extraction context")
    return products
