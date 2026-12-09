"""Reconcile field evidence using the policies frozen with this extraction."""
from . import fresh_character_quote_locations, historical_price_field_correction, product_outlook_grid
from .view_projection_policy import BASIS_VERSION


def reconcile_initial_views(rows, pages, pdf, digest, products, guard, *, run_review, section_version=None):
    options = {"report_products": products, "view_guard_version": guard}
    rows = historical_price_field_correction.reconcile_initial_views(rows, pages, pdf, digest, options)
    revised = product_outlook_grid.reconcile_initial_views(rows, pages, pdf, digest, options)
    if not run_review:
        for before, row in zip(rows, revised, strict=True):
            if row is not before:
                row.update(review_status="review_required", review_reason="product_outlook_grid_awaiting_independent_review")
    revised = fresh_character_quote_locations.reconcile_initial_views(revised, pages, pdf, digest, options)
    if section_version == BASIS_VERSION:
        from .basis_forecast_reconciliation import reconcile_basis_fields
        revised = reconcile_basis_fields(revised, pages, pdf, digest)
    return revised
