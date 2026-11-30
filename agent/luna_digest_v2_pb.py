"""Protobuf (proto3) wire-format encoders for luna_digest_v2_web."""
from __future__ import annotations

from typing import Any

from . import digest_v2_pb2 as pb


def _s(v: Any) -> str:
    return "" if v is None else str(v)


def _i(v: Any, default: int = 0) -> int:
    if v is None or v == "":
        return default
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _f_opt(msg: Any, field: str, v: Any) -> None:
    if v is None or v == "":
        return
    try:
        setattr(msg, field, float(v))
    except (TypeError, ValueError):
        return


def _i_opt(msg: Any, field: str, v: Any) -> None:
    if v is None or v == "":
        return
    try:
        setattr(msg, field, int(v))
    except (TypeError, ValueError):
        return


def _fill_bboxes(target_repeated: Any, bboxes: Any) -> None:
    if not bboxes:
        return
    for b in bboxes:
        if isinstance(b, (list, tuple)) and len(b) == 4:
            box = target_repeated.add()
            box.x0 = float(b[0])
            box.y0 = float(b[1])
            box.x1 = float(b[2])
            box.y1 = float(b[3])


def _fill_evidence(ev_msg: pb.Evidence, ev_dict: dict[str, Any] | None) -> None:
    if not ev_dict:
        return
    ev_msg.source_kind = _s(ev_dict.get("source_kind"))
    for bid in ev_dict.get("block_ids") or []:
        ev_msg.block_ids.append(_s(bid))
    _fill_bboxes(ev_msg.bboxes, ev_dict.get("bboxes"))


def _fill_coverage(cov_msg: pb.CoverageStats, cov: dict[str, Any] | None) -> None:
    if not cov:
        return
    cov_msg.catalog_total = _i(cov.get("catalog_total"))
    cov_msg.processed_count = _i(cov.get("processed_count"))
    cov_msg.view_report_count = _i(cov.get("view_report_count"))
    cov_msg.institution_count = _i(cov.get("institution_count"))
    cov_msg.catalog_institution_count = _i(cov.get("catalog_institution_count"))
    for inst in cov.get("institutions") or []:
        cov_msg.institutions.append(_s(inst))


def _fill_compact_view(cv_msg: pb.CompactView, v: dict[str, Any]) -> None:
    cv_msg.item_id = _s(v.get("item_id"))
    cv_msg.horizon_bucket = _s(v.get("horizon_bucket"))
    cv_msg.stance_type = _s(v.get("stance_type"))
    cv_msg.topic_slot = _s(v.get("topic_slot"))
    cv_msg.view_role = _s(v.get("view_role"))
    cv_msg.implication = _s(v.get("implication"))
    cv_msg.conviction = _s(v.get("conviction"))
    _f_opt(cv_msg, "view_score", v.get("view_score"))
    cv_msg.score_basis = _s(v.get("score_basis"))
    cv_msg.review_status = _s(v.get("review_status"))
    cv_msg.page_number = _i(v.get("page_number"), 1)
    cv_msg.merged_count = _i(v.get("merged_count"), 1)
    for mp in v.get("merged_pages") or []:
        cv_msg.merged_pages.append(_i(mp, 1))
    cv_msg.statement = _s(v.get("statement"))
    cv_msg.quote = _s(v.get("quote"))
    _fill_bboxes(cv_msg.bboxes, v.get("bboxes"))


def _fill_view_item(v_msg: pb.ViewItem, v: dict[str, Any]) -> None:
    v_msg.item_id = _s(v.get("item_id"))
    v_msg.pdf_sha256 = _s(v.get("pdf_sha256"))
    v_msg.page_number = _i(v.get("page_number"), 1)
    v_msg.kind = _s(v.get("kind"))
    v_msg.stance_type = _s(v.get("stance_type"))
    v_msg.topic_slot = _s(v.get("topic_slot"))
    v_msg.view_role = _s(v.get("view_role"))
    v_msg.subject = _s(v.get("subject"))
    v_msg.target_product = _s(v.get("target_product"))
    v_msg.resolved_product = _s(v.get("resolved_product"))
    v_msg.contract = _s(v.get("contract"))
    v_msg.direction = _s(v.get("direction"))
    v_msg.price_direction = _s(v.get("price_direction"))
    v_msg.price_implication = _s(v.get("price_implication"))
    v_msg.implication = _s(v.get("implication"))
    v_msg.metric_direction = _s(v.get("metric_direction"))
    v_msg.conviction = _s(v.get("conviction"))
    v_msg.strategy_action = _s(v.get("strategy_action"))
    v_msg.horizon_bucket = _s(v.get("horizon_bucket"))
    v_msg.horizon_text = _s(v.get("horizon_text"))
    v_msg.condition_text = _s(v.get("condition_text"))
    for dt in v.get("driver_tags") or []:
        v_msg.driver_tags.append(_s(dt))
    v_msg.statement = _s(v.get("statement"))
    v_msg.template_statement = _s(v.get("template_statement"))
    v_msg.quote = _s(v.get("quote"))
    v_msg.review_status = _s(v.get("review_status"))
    v_msg.review_reason = _s(v.get("review_reason"))
    v_msg.author_display = _s(v.get("author_display"))
    v_msg.institution = _s(v.get("institution"))
    v_msg.analyst_name = _s(v.get("analyst_name"))
    v_msg.report_date = _s(v.get("report_date"))
    v_msg.doc_report_date = _s(v.get("doc_report_date"))
    v_msg.pdf_created_at = _s(v.get("pdf_created_at"))
    v_msg.signal_eligibility = _s(v.get("signal_eligibility"))
    v_msg.is_actionable_signal = bool(v.get("is_actionable_signal"))
    _f_opt(v_msg, "view_score", v.get("view_score"))
    v_msg.is_horizon_canonical = bool(v.get("is_horizon_canonical", True))
    v_msg.merged_count = _i(v.get("merged_count"), 1)
    for mp in v.get("merged_pages") or []:
        v_msg.merged_pages.append(_i(mp, 1))
    _fill_evidence(v_msg.evidence, v.get("evidence"))
    v_msg.entry_zone = _s(v.get("entry_zone"))
    v_msg.stop_loss = _s(v.get("stop_loss"))
    v_msg.target_zone = _s(v.get("target_zone"))
    v_msg.long_leg = _s(v.get("long_leg"))
    v_msg.short_leg = _s(v.get("short_leg"))
    v_msg.is_spread_leg = bool(v.get("is_spread_leg"))
    v_msg.subject_chain_node = _s(v.get("subject_chain_node"))


def encode_overview_pb(data: dict[str, Any]) -> bytes:
    msg = pb.OverviewResponse()
    s = data.get("stats") or {}
    msg.stats.runs = _i(s.get("runs"))
    msg.stats.facts_total = _i(s.get("facts_total"))
    msg.stats.facts_verified = _i(s.get("facts_verified"))
    msg.stats.views_total = _i(s.get("views_total"))
    msg.stats.views_verified = _i(s.get("views_verified"))
    msg.stats.total_calls = _i(s.get("total_calls"))
    msg.stats.total_input_tokens = _i(s.get("total_input_tokens"))
    msg.stats.total_cached_tokens = _i(s.get("total_cached_tokens"))
    for p in data.get("products") or []:
        msg.products.append(_s(p))
    for pub in data.get("publishers") or []:
        msg.publishers.append(_s(pub))
    return msg.SerializeToString()


def encode_reports_list_pb(reports: list[dict[str, Any]]) -> bytes:
    msg = pb.ReportsListResponse()
    for r in reports or []:
        item = msg.reports.add()
        item.run_id = _s(r.get("run_id"))
        item.pdf_sha256 = _s(r.get("pdf_sha256"))
        item.pdf_path = _s(r.get("pdf_path"))
        item.runner_version = _s(r.get("runner_version"))
        item.model = _s(r.get("model"))
        item.page_count = _i(r.get("page_count"))
        c = r.get("counts") or {}
        item.counts.facts_total = _i(c.get("facts_total"))
        item.counts.facts_verified = _i(c.get("facts_verified"))
        item.counts.views_total = _i(c.get("views_total"))
        item.counts.views_verified = _i(c.get("views_verified"))
        item.report_date = _s(r.get("report_date"))
        item.title = _s(r.get("title"))
        for pub in r.get("publishers") or []:
            item.publishers.append(_s(pub))
        for p in r.get("products") or []:
            item.products.append(_s(p))
        item.author_display = _s(r.get("author_display"))
        item.institution = _s(r.get("institution"))
        item.analyst_name = _s(r.get("analyst_name"))
        item.doc_report_date = _s(r.get("doc_report_date"))
        item.pdf_created_at = _s(r.get("pdf_created_at"))
    return msg.SerializeToString()


def encode_product_matrix_pb(mat: dict[str, Any], *, include_items: bool = True) -> bytes:
    msg = pb.ProductMatrixResponse()
    s = mat.get("summary") or {}
    msg.summary.total_views = _i(s.get("total_views"))
    msg.summary.verified_views = _i(s.get("verified_views"))
    msg.summary.bucket_count = _i(s.get("bucket_count"))
    msg.summary.product_count = _i(s.get("product_count"))
    msg.summary.date_count = _i(s.get("date_count"))

    for d in mat.get("dates") or []:
        msg.dates.append(_s(d))

    for p in mat.get("products") or []:
        ps = msg.products.add()
        ps.product = _s(p.get("product"))
        ps.total = _i(p.get("total"))
        ps.verified = _i(p.get("verified"))
        ps.bullish = _i(p.get("bullish"))
        ps.bearish = _i(p.get("bearish"))
        ps.range = _i(p.get("range"))
        ps.dates = _i(p.get("dates"))
        ps.latest_date = _s(p.get("latest_date"))
        ps.latest_stance = _s(p.get("latest_stance"))
        if p.get("coverage"):
            _fill_coverage(ps.coverage, p["coverage"])

    for prod, pts in (mat.get("factor_series") or {}).items():
        ent = msg.factor_series.add()
        ent.product = _s(prod)
        for pt in pts or []:
            fp = ent.points.add()
            fp.report_date = _s(pt.get("report_date"))
            fp.effective_session = _s(pt.get("effective_session"))
            fp.net_stance = _s(pt.get("net_stance"))
            fp.n_reports_total = _i(pt.get("n_reports_total"))
            fp.n_reports_with_conclusion = _i(pt.get("n_reports_with_conclusion"))
            fp.n_reports_context_only = _i(pt.get("n_reports_context_only"))
            fp.n_raw_conclusions = _i(pt.get("n_raw_conclusions"))
            fp.n_dedup_conclusions = _i(pt.get("n_dedup_conclusions"))
            fp.n_dup_collapsed = _i(pt.get("n_dup_collapsed"))
            fp.institution_count = _i(pt.get("institution_count"))
            fp.catalog_total = _i(pt.get("catalog_total"))
            fp.processed_count = _i(pt.get("processed_count"))
            for vs in pt.get("voting_scores") or []:
                fp.voting_scores.append(float(vs))
            _f_opt(fp, "rating_mean", pt.get("rating_mean"))
            _f_opt(fp, "rating_mean_effective", pt.get("rating_mean_effective"))
            _f_opt(fp, "driver_balance_score", pt.get("driver_balance_score"))
            _f_opt(fp, "ema20_prev", pt.get("ema20_prev"))
            _f_opt(fp, "ema20_raw", pt.get("ema20_raw"))
            _f_opt(fp, "rating_ewm_20", pt.get("rating_ewm_20"))
            fp.valid_obs = _i(pt.get("valid_obs"))
            fp.alpha_20 = float(pt.get("alpha_20") if pt.get("alpha_20") is not None else 0.0952)
            fp.one_minus_alpha_20 = float(pt.get("one_minus_alpha_20") if pt.get("one_minus_alpha_20") is not None else 0.9048)
            _f_opt(fp, "rating_std", pt.get("rating_std"))
            _f_opt(fp, "breadth", pt.get("breadth"))
            _f_opt(fp, "agreement", pt.get("agreement"))
            _f_opt(fp, "norm_signal", pt.get("norm_signal"))
            fp.gate_long = float(pt.get("gate_long") if pt.get("gate_long") is not None else 1.0)
            fp.gate_short = float(pt.get("gate_short") if pt.get("gate_short") is not None else 1.0)
            fp.n_upgrades = _i(pt.get("n_upgrades"))
            fp.n_downgrades = _i(pt.get("n_downgrades"))
            _f_opt(fp, "mean_score_delta", pt.get("mean_score_delta"))
            _f_opt(fp, "turning_signal", pt.get("turning_signal"))

    for b in mat.get("buckets") or []:
        bm = msg.buckets.add()
        bm.product = _s(b.get("product"))
        bm.report_date = _s(b.get("report_date"))
        bm.net_stance = _s(b.get("net_stance"))
        c = b.get("counts") or {}
        bm.counts.total = _i(c.get("total"))
        bm.counts.verified = _i(c.get("verified"))
        bm.counts.bullish = _i(c.get("bullish"))
        bm.counts.bearish = _i(c.get("bearish"))
        bm.counts.range = _i(c.get("range"))
        bm.counts.neutral = _i(c.get("neutral"))
        bm.counts.two_sided = _i(c.get("two_sided"))
        bm.counts.unknown = _i(c.get("unknown"))

        q = b.get("quant") or {}
        _f_opt(bm.quant, "conclusion_score", q.get("conclusion_score"))
        _f_opt(bm.quant, "conclusion_score_incl_pending", q.get("conclusion_score_incl_pending"))
        _f_opt(bm.quant, "rating_mean", q.get("rating_mean"))
        _f_opt(bm.quant, "driver_balance_score", q.get("driver_balance_score"))
        _f_opt(bm.quant, "rating_std", q.get("rating_std"))
        bm.quant.n_events = _i(q.get("n_events"))
        bm.quant.n_reports_total = _i(q.get("n_reports_total"))
        bm.quant.n_reports_with_conclusion = _i(q.get("n_reports_with_conclusion"))
        bm.quant.n_raw_conclusions = _i(q.get("n_raw_conclusions"))
        bm.quant.n_conclusions = _i(q.get("n_conclusions"))
        bm.quant.n_conclusions_verified = _i(q.get("n_conclusions_verified"))
        bm.quant.n_dup_collapsed = _i(q.get("n_dup_collapsed"))
        bm.quant.n_actionable = _i(q.get("n_actionable"))
        bm.quant.n_drivers = _i(q.get("n_drivers"))
        bm.quant.bull_drivers = _i(q.get("bull_drivers"))
        bm.quant.bear_drivers = _i(q.get("bear_drivers"))
        bm.quant.neutral_drivers = _i(q.get("neutral_drivers"))
        bm.quant.has_two_sided_drivers = bool(q.get("has_two_sided_drivers"))
        bm.quant.n_brokers = _i(q.get("n_brokers"))
        for a in q.get("authors") or []:
            bm.quant.authors.append(_s(a))
        _f_opt(bm.quant, "breadth", q.get("breadth"))
        _f_opt(bm.quant, "agreement", q.get("agreement"))
        bm.quant.available_at_max = _s(q.get("available_at_max"))
        bm.quant.n_upgrades = _i(q.get("n_upgrades"))
        bm.quant.n_downgrades = _i(q.get("n_downgrades"))
        _f_opt(bm.quant, "mean_score_delta", q.get("mean_score_delta"))
        _f_opt(bm.quant, "turning_signal", q.get("turning_signal"))

        for ev in q.get("report_events") or []:
            em = bm.quant.report_events.add()
            em.pdf_sha256 = _s(ev.get("pdf_sha256"))
            em.title = _s(ev.get("title"))
            em.institution = _s(ev.get("institution"))
            em.analyst_name = _s(ev.get("analyst_name"))
            em.author_display = _s(ev.get("author_display"))
            em.filename_date = _s(ev.get("filename_date"))
            em.doc_report_date = _s(ev.get("doc_report_date"))
            em.pdf_created_at = _s(ev.get("pdf_created_at"))
            em.after_0900_cutoff = bool(ev.get("after_0900_cutoff"))
            for h in ev.get("horizons") or []:
                em.horizons.append(_s(h))
            em.raw_view_count = _i(ev.get("raw_view_count"))
            em.raw_conclusion_count = _i(ev.get("raw_conclusion_count"))
            em.dedup_conclusion_count = _i(ev.get("dedup_conclusion_count"))
            em.dedup_dropped = _i(ev.get("dedup_dropped"))
            em.implication = _s(ev.get("implication"))
            _f_opt(em, "conclusion_score", ev.get("conclusion_score"))
            _f_opt(em, "prev_institution_score", ev.get("prev_institution_score"))
            _f_opt(em, "score_delta", ev.get("score_delta"))
            em.stance_change = _s(ev.get("stance_change"))
            _f_opt(em, "conclusion_score_incl_pending", ev.get("conclusion_score_incl_pending"))
            _f_opt(em, "driver_score", ev.get("driver_score"))
            em.driver_count = _i(ev.get("driver_count"))
            em.driver_bull_count = _i(ev.get("driver_bull_count"))
            em.driver_bear_count = _i(ev.get("driver_bear_count"))
            em.driver_neutral_count = _i(ev.get("driver_neutral_count"))
            em.risk_count = _i(ev.get("risk_count"))
            em.primary_item_id = _s(ev.get("primary_item_id"))
            em.primary_horizon = _s(ev.get("primary_horizon"))
            em.primary_conviction = _s(ev.get("primary_conviction"))
            em.primary_stance_type = _s(ev.get("primary_stance_type"))
            em.primary_score_basis = _s(ev.get("primary_score_basis"))
            em.primary_quote = _s(ev.get("primary_quote"))
            _fill_bboxes(em.primary_bboxes, ev.get("primary_bboxes"))
            em.headline = _s(ev.get("headline"))
            _i_opt(em, "headline_page", ev.get("headline_page"))
            em.headline_merged_count = _i(ev.get("headline_merged_count"))
            for mp in ev.get("headline_merged_pages") or []:
                em.headline_merged_pages.append(_i(mp, 1))
            for cc in ev.get("canonical_conclusions") or []:
                _fill_compact_view(em.canonical_conclusions.add(), cc)
            for dh in ev.get("driver_highlights") or []:
                _fill_compact_view(em.driver_highlights.add(), dh)

        if b.get("coverage"):
            _fill_coverage(bm.coverage, b["coverage"])
        bm.headline = _s(b.get("headline"))
        for pub in b.get("publishers") or []:
            bm.publishers.append(_s(pub))
        for act in b.get("actions") or []:
            bm.actions.append(_s(act))
        for drv in b.get("drivers") or []:
            bm.drivers.append(_s(drv))
        for ref in b.get("reports") or []:
            rm = bm.reports.add()
            rm.pdf_sha256 = _s(ref.get("pdf_sha256"))
            rm.title = _s(ref.get("title"))
            rm.publisher = _s(ref.get("publisher"))
            rm.analyst_name = _s(ref.get("analyst_name"))
            rm.author_display = _s(ref.get("author_display"))
            rm.doc_report_date = _s(ref.get("doc_report_date"))
            rm.pdf_created_at = _s(ref.get("pdf_created_at"))
            rm.page_count = _i(ref.get("page_count"), 1)

        bm.has_items = bool(include_items and "items" in b)
        if bm.has_items:
            for it in b.get("items") or []:
                _fill_view_item(bm.items.add(), it)

    return msg.SerializeToString()


def encode_report_detail_pb(detail: dict[str, Any]) -> bytes:
    msg = pb.ReportDetailResponse()
    r = detail.get("run") or {}
    msg.run.run_id = _s(r.get("run_id"))
    msg.run.pdf_sha256 = _s(r.get("pdf_sha256"))
    msg.run.pdf_path = _s(r.get("pdf_path"))
    msg.run.title = _s(r.get("title"))
    msg.run.report_date = _s(r.get("report_date"))
    msg.run.page_count = _i(r.get("page_count"), 1)
    c = r.get("counts") or {}
    msg.run.counts.facts_total = _i(c.get("facts_total"))
    msg.run.counts.facts_verified = _i(c.get("facts_verified"))
    msg.run.counts.views_total = _i(c.get("views_total"))
    msg.run.counts.views_verified = _i(c.get("views_verified"))
    for p in r.get("products") or []:
        msg.run.products.append(_s(p))
    for pub in r.get("publishers") or []:
        msg.run.publishers.append(_s(pub))
    msg.run.author_display = _s(r.get("author_display"))
    for g in r.get("visual_gaps") or []:
        gm = msg.run.visual_gaps.add()
        gm.page_number = _i(g.get("page_number"), 1)
        gm.title_or_quote = _s(g.get("title_or_quote"))
        gm.reason = _s(g.get("reason"))
    for sp in r.get("skipped_pages") or []:
        sm = msg.run.skipped_pages.add()
        sm.page_number = _i(sp.get("page_number"), 1)
        sm.reason = _s(sp.get("reason"))
    for om in r.get("review_omissions") or []:
        omm = msg.run.review_omissions.add()
        omm.subject = _s(om.get("subject"))
        omm.item_type = _s(om.get("item_type"))
        omm.quote = _s(om.get("quote"))
        omm.reason = _s(om.get("reason"))

    for f in detail.get("facts") or []:
        fm = msg.facts.add()
        fm.item_id = _s(f.get("item_id"))
        fm.page_number = _i(f.get("page_number"), 1)
        fm.kind = _s(f.get("kind"))
        fm.metric_category = _s(f.get("metric_category"))
        fm.subject = _s(f.get("subject"))
        fm.metric = _s(f.get("metric"))
        fm.value = _s(f.get("value"))
        fm.raw_value_text = _s(f.get("raw_value_text"))
        fm.unit = _s(f.get("unit"))
        fm.measure_type = _s(f.get("measure_type"))
        fm.comparison_kind = _s(f.get("comparison_kind"))
        fm.asof = _s(f.get("asof"))
        fm.period_text = _s(f.get("period_text"))
        fm.source_name = _s(f.get("source_name"))
        fm.source_role = _s(f.get("source_role"))
        fm.quote = _s(f.get("quote"))
        fm.review_status = _s(f.get("review_status"))
        fm.review_reason = _s(f.get("review_reason"))
        _fill_evidence(fm.evidence, f.get("evidence"))

    for v in detail.get("views") or []:
        _fill_view_item(msg.views.add(), v)

    for pt in detail.get("page_texts") or []:
        pm = msg.page_texts.add()
        pm.page_number = _i(pt.get("page_number"), 1)
        pm.text = _s(pt.get("text"))
        for ln in pt.get("ocr_lines") or []:
            pm.ocr_lines.append(_s(ln))

    return msg.SerializeToString()
