/* Zero-dependency proto3 binary wire-format decoder for proto/digest_v2.proto */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.PbCodec = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const td = new TextDecoder("utf-8");

  class Reader {
    constructor(buf, start = 0, end = buf.byteLength) {
      this.u8 = buf instanceof Uint8Array ? buf : new Uint8Array(buf);
      this.dv = new DataView(this.u8.buffer, this.u8.byteOffset, this.u8.byteLength);
      this.pos = start;
      this.end = end;
    }

    eof() {
      return this.pos >= this.end;
    }

    uint32() {
      let val = 0;
      let shift = 0;
      while (this.pos < this.end) {
        const b = this.u8[this.pos++];
        val |= (b & 0x7f) << shift;
        if ((b & 0x80) === 0) return val >>> 0;
        shift += 7;
        if (shift >= 35) break;
      }
      // Consume remaining bytes of 64-bit negative int32 varint if present
      while (this.pos < this.end && (this.u8[this.pos++] & 0x80) !== 0) {}
      return val >>> 0;
    }

    int32() {
      return this.uint32() | 0;
    }

    int64() {
      let lo = 0n;
      let shift = 0n;
      while (this.pos < this.end) {
        const b = BigInt(this.u8[this.pos++]);
        lo |= (b & 0x7fn) << shift;
        if ((b & 0x80n) === 0n) break;
        shift += 7n;
      }
      if (lo >= 0x8000000000000000n) lo -= 0x10000000000000000n;
      return Number(lo);
    }

    bool() {
      return this.uint32() !== 0;
    }

    float() {
      const v = this.dv.getFloat32(this.pos, true);
      this.pos += 4;
      return v;
    }

    double() {
      const v = this.dv.getFloat64(this.pos, true);
      this.pos += 8;
      return v;
    }

    string() {
      const len = this.uint32();
      const s = td.decode(this.u8.subarray(this.pos, this.pos + len));
      this.pos += len;
      return s;
    }

    sub() {
      const len = this.uint32();
      const child = new Reader(this.u8, this.pos, this.pos + len);
      this.pos += len;
      return child;
    }

    packedInt32(target) {
      const len = this.uint32();
      const end = this.pos + len;
      while (this.pos < end) target.push(this.int32());
    }

    packedDouble(target) {
      const len = this.uint32();
      const end = this.pos + len;
      while (this.pos < end) target.push(this.double());
    }

    skip(wt) {
      if (wt === 0) {
        while (this.pos < this.end && (this.u8[this.pos++] & 0x80) !== 0) {}
      } else if (wt === 1) {
        this.pos += 8;
      } else if (wt === 2) {
        const len = this.uint32();
        this.pos += len;
      } else if (wt === 5) {
        this.pos += 4;
      } else {
        throw new Error(`Unsupported protobuf wire type: ${wt}`);
      }
    }
  }

  function decodeBBox(r) {
    let x0 = 0, y0 = 0, x1 = 0, y1 = 0;
    while (!r.eof()) {
      const tag = r.uint32();
      const fn = tag >>> 3, wt = tag & 7;
      if (fn === 1) x0 = r.float();
      else if (fn === 2) y0 = r.float();
      else if (fn === 3) x1 = r.float();
      else if (fn === 4) y1 = r.float();
      else r.skip(wt);
    }
    return [x0, y0, x1, y1];
  }

  function decodeEvidence(r) {
    const out = { source_kind: "", block_ids: [], bboxes: [] };
    while (!r.eof()) {
      const tag = r.uint32();
      const fn = tag >>> 3, wt = tag & 7;
      if (fn === 1) out.source_kind = r.string();
      else if (fn === 2) out.block_ids.push(r.string());
      else if (fn === 3) out.bboxes.push(decodeBBox(r.sub()));
      else r.skip(wt);
    }
    return out;
  }

  function decodeReportCounts(r) {
    const out = { facts_total: 0, facts_verified: 0, views_total: 0, views_verified: 0 };
    while (!r.eof()) {
      const tag = r.uint32();
      const fn = tag >>> 3, wt = tag & 7;
      if (fn === 1) out.facts_total = r.int32();
      else if (fn === 2) out.facts_verified = r.int32();
      else if (fn === 3) out.views_total = r.int32();
      else if (fn === 4) out.views_verified = r.int32();
      else r.skip(wt);
    }
    return out;
  }

  function decodeCoverage(r) {
    const out = {
      catalog_total: 0,
      processed_count: 0,
      view_report_count: 0,
      institution_count: 0,
      catalog_institution_count: 0,
      institutions: [],
    };
    while (!r.eof()) {
      const tag = r.uint32();
      const fn = tag >>> 3, wt = tag & 7;
      if (fn === 1) out.catalog_total = r.int32();
      else if (fn === 2) out.processed_count = r.int32();
      else if (fn === 3) out.view_report_count = r.int32();
      else if (fn === 4) out.institution_count = r.int32();
      else if (fn === 5) out.catalog_institution_count = r.int32();
      else if (fn === 6) out.institutions.push(r.string());
      else r.skip(wt);
    }
    return out;
  }

  function decodeBucketCounts(r) {
    const out = { total: 0, verified: 0, bullish: 0, bearish: 0, range: 0, neutral: 0, two_sided: 0, unknown: 0 };
    while (!r.eof()) {
      const tag = r.uint32();
      const fn = tag >>> 3, wt = tag & 7;
      if (fn === 1) out.total = r.int32();
      else if (fn === 2) out.verified = r.int32();
      else if (fn === 3) out.bullish = r.int32();
      else if (fn === 4) out.bearish = r.int32();
      else if (fn === 5) out.range = r.int32();
      else if (fn === 6) out.neutral = r.int32();
      else if (fn === 7) out.two_sided = r.int32();
      else if (fn === 8) out.unknown = r.int32();
      else r.skip(wt);
    }
    return out;
  }

  function decodeCompactView(r) {
    const out = {
      item_id: "", horizon_bucket: "", stance_type: "", topic_slot: "", view_role: "",
      implication: "", conviction: "", view_score: null, score_basis: "", review_status: "",
      page_number: 1, merged_count: 1, merged_pages: [], statement: "", quote: "", bboxes: [],
    };
    while (!r.eof()) {
      const tag = r.uint32();
      const fn = tag >>> 3, wt = tag & 7;
      switch (fn) {
        case 1: out.item_id = r.string(); break;
        case 2: out.horizon_bucket = r.string(); break;
        case 3: out.stance_type = r.string(); break;
        case 4: out.topic_slot = r.string(); break;
        case 5: out.view_role = r.string(); break;
        case 6: out.implication = r.string(); break;
        case 7: out.conviction = r.string(); break;
        case 8: out.view_score = r.double(); break;
        case 9: out.score_basis = r.string(); break;
        case 10: out.review_status = r.string(); break;
        case 11: out.page_number = r.int32(); break;
        case 12: out.merged_count = r.int32(); break;
        case 13:
          if (wt === 2) r.packedInt32(out.merged_pages);
          else out.merged_pages.push(r.int32());
          break;
        case 14: out.statement = r.string(); break;
        case 15: out.quote = r.string(); break;
        case 16: out.bboxes.push(decodeBBox(r.sub())); break;
        default: r.skip(wt);
      }
    }
    return out;
  }

  function decodeReportEvent(r) {
    const out = {
      pdf_sha256: "", title: "", institution: "", analyst_name: "", author_display: "",
      filename_date: "", doc_report_date: "", pdf_created_at: "", after_0900_cutoff: false,
      horizons: [], raw_view_count: 0, raw_conclusion_count: 0, dedup_conclusion_count: 0, dedup_dropped: 0,
      implication: "", conclusion_score: null, conclusion_score_incl_pending: null, driver_score: null,
      driver_count: 0, driver_bull_count: 0, driver_bear_count: 0, driver_neutral_count: 0, risk_count: 0,
      primary_item_id: "", primary_horizon: "", primary_conviction: "", primary_stance_type: "",
      primary_score_basis: "", primary_quote: "", primary_bboxes: [], headline: "", headline_page: null,
      headline_merged_count: 0, headline_merged_pages: [], canonical_conclusions: [], driver_highlights: [],
      prev_institution_score: null, score_delta: null, stance_change: "",
    };
    while (!r.eof()) {
      const tag = r.uint32();
      const fn = tag >>> 3, wt = tag & 7;
      switch (fn) {
        case 1: out.pdf_sha256 = r.string(); break;
        case 2: out.title = r.string(); break;
        case 3: out.institution = r.string(); break;
        case 4: out.analyst_name = r.string(); break;
        case 5: out.author_display = r.string(); break;
        case 6: out.filename_date = r.string(); break;
        case 7: out.doc_report_date = r.string(); break;
        case 8: out.pdf_created_at = r.string(); break;
        case 9: out.after_0900_cutoff = r.bool(); break;
        case 10: out.horizons.push(r.string()); break;
        case 11: out.raw_view_count = r.int32(); break;
        case 12: out.raw_conclusion_count = r.int32(); break;
        case 13: out.dedup_conclusion_count = r.int32(); break;
        case 14: out.dedup_dropped = r.int32(); break;
        case 15: out.implication = r.string(); break;
        case 16: out.conclusion_score = r.double(); break;
        case 17: out.conclusion_score_incl_pending = r.double(); break;
        case 18: out.driver_score = r.double(); break;
        case 19: out.driver_count = r.int32(); break;
        case 20: out.driver_bull_count = r.int32(); break;
        case 21: out.driver_bear_count = r.int32(); break;
        case 22: out.driver_neutral_count = r.int32(); break;
        case 23: out.risk_count = r.int32(); break;
        case 24: out.primary_item_id = r.string(); break;
        case 25: out.primary_horizon = r.string(); break;
        case 26: out.primary_conviction = r.string(); break;
        case 27: out.primary_stance_type = r.string(); break;
        case 28: out.primary_score_basis = r.string(); break;
        case 29: out.primary_quote = r.string(); break;
        case 30: out.primary_bboxes.push(decodeBBox(r.sub())); break;
        case 31: out.headline = r.string(); break;
        case 32: out.headline_page = r.int32(); break;
        case 33: out.headline_merged_count = r.int32(); break;
        case 34:
          if (wt === 2) r.packedInt32(out.headline_merged_pages);
          else out.headline_merged_pages.push(r.int32());
          break;
        case 35: out.canonical_conclusions.push(decodeCompactView(r.sub())); break;
        case 36: out.driver_highlights.push(decodeCompactView(r.sub())); break;
        case 37: out.prev_institution_score = r.double(); break;
        case 38: out.score_delta = r.double(); break;
        case 39: out.stance_change = r.string(); break;
        default: r.skip(wt);
      }
    }
    return out;
  }

  function decodeBucketQuant(r) {
    const out = {
      conclusion_score: null, conclusion_score_incl_pending: null, rating_mean: null,
      driver_balance_score: null, rating_std: null, n_events: 0, n_reports_total: 0,
      n_reports_with_conclusion: 0, n_raw_conclusions: 0, n_conclusions: 0, n_conclusions_verified: 0,
      n_dup_collapsed: 0, n_actionable: 0, n_drivers: 0, bull_drivers: 0, bear_drivers: 0,
      neutral_drivers: 0, has_two_sided_drivers: false, n_brokers: 0, authors: [],
      breadth: null, agreement: null, available_at_max: "", report_events: [],
      n_upgrades: 0, n_downgrades: 0, mean_score_delta: null, turning_signal: null,
    };
    while (!r.eof()) {
      const tag = r.uint32();
      const fn = tag >>> 3, wt = tag & 7;
      switch (fn) {
        case 1: out.conclusion_score = r.double(); break;
        case 2: out.conclusion_score_incl_pending = r.double(); break;
        case 3: out.rating_mean = r.double(); break;
        case 4: out.driver_balance_score = r.double(); break;
        case 5: out.rating_std = r.double(); break;
        case 6: out.n_events = r.int32(); break;
        case 7: out.n_reports_total = r.int32(); break;
        case 8: out.n_reports_with_conclusion = r.int32(); break;
        case 9: out.n_raw_conclusions = r.int32(); break;
        case 10: out.n_conclusions = r.int32(); break;
        case 11: out.n_conclusions_verified = r.int32(); break;
        case 12: out.n_dup_collapsed = r.int32(); break;
        case 13: out.n_actionable = r.int32(); break;
        case 14: out.n_drivers = r.int32(); break;
        case 15: out.bull_drivers = r.int32(); break;
        case 16: out.bear_drivers = r.int32(); break;
        case 17: out.neutral_drivers = r.int32(); break;
        case 18: out.has_two_sided_drivers = r.bool(); break;
        case 19: out.n_brokers = r.int32(); break;
        case 20: out.authors.push(r.string()); break;
        case 21: out.breadth = r.double(); break;
        case 22: out.agreement = r.double(); break;
        case 23: out.available_at_max = r.string(); break;
        case 24: out.report_events.push(decodeReportEvent(r.sub())); break;
        case 25: out.n_upgrades = r.int32(); break;
        case 26: out.n_downgrades = r.int32(); break;
        case 27: out.mean_score_delta = r.double(); break;
        case 28: out.turning_signal = r.double(); break;
        default: r.skip(wt);
      }
    }
    return out;
  }

  function decodeReportRef(r) {
    const out = {
      pdf_sha256: "", title: "", publisher: "", analyst_name: "",
      author_display: "", doc_report_date: "", pdf_created_at: "", page_count: 1,
    };
    while (!r.eof()) {
      const tag = r.uint32();
      const fn = tag >>> 3, wt = tag & 7;
      switch (fn) {
        case 1: out.pdf_sha256 = r.string(); break;
        case 2: out.title = r.string(); break;
        case 3: out.publisher = r.string(); break;
        case 4: out.analyst_name = r.string(); break;
        case 5: out.author_display = r.string(); break;
        case 6: out.doc_report_date = r.string(); break;
        case 7: out.pdf_created_at = r.string(); break;
        case 8: out.page_count = r.int32(); break;
        default: r.skip(wt);
      }
    }
    return out;
  }

  function decodeViewItem(r) {
    const out = {
      item_id: "", pdf_sha256: "", page_number: 1, kind: "", stance_type: "", topic_slot: "",
      view_role: "", subject: "", target_product: "", resolved_product: "", contract: "",
      direction: "", price_direction: "", price_implication: "", implication: "", metric_direction: "",
      conviction: "", strategy_action: "", horizon_bucket: "", horizon_text: "", condition_text: "",
      driver_tags: [], statement: "", template_statement: "", quote: "", review_status: "",
      review_reason: "", author_display: "", institution: "", analyst_name: "", report_date: "",
      doc_report_date: "", pdf_created_at: "", signal_eligibility: "", is_actionable_signal: false,
      view_score: null, is_horizon_canonical: false, merged_count: 1, merged_pages: [], evidence: { bboxes: [] },
      entry_zone: "", stop_loss: "", target_zone: "", long_leg: "", short_leg: "", is_spread_leg: false, subject_chain_node: "",
    };
    while (!r.eof()) {
      const tag = r.uint32();
      const fn = tag >>> 3, wt = tag & 7;
      switch (fn) {
        case 1: out.item_id = r.string(); break;
        case 2: out.pdf_sha256 = r.string(); break;
        case 3: out.page_number = r.int32(); break;
        case 4: out.kind = r.string(); break;
        case 5: out.stance_type = r.string(); break;
        case 6: out.topic_slot = r.string(); break;
        case 7: out.view_role = r.string(); break;
        case 8: out.subject = r.string(); break;
        case 9: out.target_product = r.string(); break;
        case 10: out.resolved_product = r.string(); break;
        case 11: out.contract = r.string(); break;
        case 12: out.direction = r.string(); break;
        case 13: out.price_direction = r.string(); break;
        case 14: out.price_implication = r.string(); break;
        case 15: out.implication = r.string(); break;
        case 16: out.metric_direction = r.string(); break;
        case 17: out.conviction = r.string(); break;
        case 18: out.strategy_action = r.string(); break;
        case 19: out.horizon_bucket = r.string(); break;
        case 20: out.horizon_text = r.string(); break;
        case 21: out.condition_text = r.string(); break;
        case 22: out.driver_tags.push(r.string()); break;
        case 23: out.statement = r.string(); break;
        case 24: out.template_statement = r.string(); break;
        case 25: out.quote = r.string(); break;
        case 26: out.review_status = r.string(); break;
        case 27: out.review_reason = r.string(); break;
        case 28: out.author_display = r.string(); break;
        case 29: out.institution = r.string(); break;
        case 30: out.analyst_name = r.string(); break;
        case 31: out.report_date = r.string(); break;
        case 32: out.doc_report_date = r.string(); break;
        case 33: out.pdf_created_at = r.string(); break;
        case 34: out.signal_eligibility = r.string(); break;
        case 35: out.is_actionable_signal = r.bool(); break;
        case 36: out.view_score = r.double(); break;
        case 37: out.is_horizon_canonical = r.bool(); break;
        case 38: out.merged_count = r.int32(); break;
        case 39:
          if (wt === 2) r.packedInt32(out.merged_pages);
          else out.merged_pages.push(r.int32());
          break;
        case 40: out.evidence = decodeEvidence(r.sub()); break;
        case 41: out.entry_zone = r.string(); break;
        case 42: out.stop_loss = r.string(); break;
        case 43: out.target_zone = r.string(); break;
        case 44: out.long_leg = r.string(); break;
        case 45: out.short_leg = r.string(); break;
        case 46: out.is_spread_leg = r.bool(); break;
        case 47: out.subject_chain_node = r.string(); break;
        default: r.skip(wt);
      }
    }
    return out;
  }

  function decodeProductDateBucket(r) {
    const out = {
      product: "", report_date: "", net_stance: "", counts: {}, quant: {},
      coverage: null, headline: "", publishers: [], actions: [], drivers: [],
      reports: [], _items: [], _has_items: false,
    };
    while (!r.eof()) {
      const tag = r.uint32();
      const fn = tag >>> 3, wt = tag & 7;
      switch (fn) {
        case 1: out.product = r.string(); break;
        case 2: out.report_date = r.string(); break;
        case 3: out.net_stance = r.string(); break;
        case 4: out.counts = decodeBucketCounts(r.sub()); break;
        case 5: out.quant = decodeBucketQuant(r.sub()); break;
        case 6: out.coverage = decodeCoverage(r.sub()); break;
        case 7: out.headline = r.string(); break;
        case 8: out.publishers.push(r.string()); break;
        case 9: out.actions.push(r.string()); break;
        case 10: out.drivers.push(r.string()); break;
        case 11: out.reports.push(decodeReportRef(r.sub())); break;
        case 12: out._items.push(decodeViewItem(r.sub())); break;
        case 13: out._has_items = r.bool(); break;
        default: r.skip(wt);
      }
    }
    if (out._has_items || out._items.length) out.items = out._items;
    delete out._items;
    delete out._has_items;
    return out;
  }

  function decodeProductSummary(r) {
    const out = {
      product: "", total: 0, verified: 0, bullish: 0, bearish: 0, range: 0,
      dates: 0, latest_date: "", latest_stance: "", coverage: null,
    };
    while (!r.eof()) {
      const tag = r.uint32();
      const fn = tag >>> 3, wt = tag & 7;
      switch (fn) {
        case 1: out.product = r.string(); break;
        case 2: out.total = r.int32(); break;
        case 3: out.verified = r.int32(); break;
        case 4: out.bullish = r.int32(); break;
        case 5: out.bearish = r.int32(); break;
        case 6: out.range = r.int32(); break;
        case 7: out.dates = r.int32(); break;
        case 8: out.latest_date = r.string(); break;
        case 9: out.latest_stance = r.string(); break;
        case 10: out.coverage = decodeCoverage(r.sub()); break;
        default: r.skip(wt);
      }
    }
    return out;
  }

  function decodeFactorPoint(r) {
    const out = {
      report_date: "", effective_session: "", net_stance: "",
      n_reports_total: 0, n_reports_with_conclusion: 0, n_reports_context_only: 0,
      n_raw_conclusions: 0, n_dedup_conclusions: 0, n_dup_collapsed: 0,
      institution_count: 0, catalog_total: 0, processed_count: 0,
      voting_scores: [], rating_mean: null, rating_mean_effective: null, driver_balance_score: null,
      ema20_prev: null, ema20_raw: null, rating_ewm_20: null, valid_obs: 0,
      alpha_20: 0.0952, one_minus_alpha_20: 0.9048, rating_std: null, breadth: null,
      agreement: null, norm_signal: null, gate_long: 1.0, gate_short: 1.0,
      n_upgrades: 0, n_downgrades: 0, mean_score_delta: null, turning_signal: null,
    };
    while (!r.eof()) {
      const tag = r.uint32();
      const fn = tag >>> 3, wt = tag & 7;
      switch (fn) {
        case 1: out.report_date = r.string(); break;
        case 2: out.effective_session = r.string(); break;
        case 3: out.net_stance = r.string(); break;
        case 4: out.n_reports_total = r.int32(); break;
        case 5: out.n_reports_with_conclusion = r.int32(); break;
        case 6: out.n_reports_context_only = r.int32(); break;
        case 7: out.n_raw_conclusions = r.int32(); break;
        case 8: out.n_dedup_conclusions = r.int32(); break;
        case 9: out.n_dup_collapsed = r.int32(); break;
        case 10: out.institution_count = r.int32(); break;
        case 11: out.catalog_total = r.int32(); break;
        case 12: out.processed_count = r.int32(); break;
        case 13:
          if (wt === 2) r.packedDouble(out.voting_scores);
          else out.voting_scores.push(r.double());
          break;
        case 14: out.rating_mean = r.double(); break;
        case 15: out.rating_mean_effective = r.double(); break;
        case 16: out.driver_balance_score = r.double(); break;
        case 17: out.ema20_prev = r.double(); break;
        case 18: out.ema20_raw = r.double(); break;
        case 19: out.rating_ewm_20 = r.double(); break;
        case 20: out.valid_obs = r.int32(); break;
        case 21: out.alpha_20 = r.double(); break;
        case 22: out.one_minus_alpha_20 = r.double(); break;
        case 23: out.rating_std = r.double(); break;
        case 24: out.breadth = r.double(); break;
        case 25: out.agreement = r.double(); break;
        case 26: out.norm_signal = r.double(); break;
        case 27: out.gate_long = r.double(); break;
        case 28: out.gate_short = r.double(); break;
        case 29: out.n_upgrades = r.int32(); break;
        case 30: out.n_downgrades = r.int32(); break;
        case 31: out.mean_score_delta = r.double(); break;
        case 32: out.turning_signal = r.double(); break;
        default: r.skip(wt);
      }
    }
    return out;
  }

  function decodeOverview(buf) {
    const r = new Reader(buf);
    const out = { stats: {}, products: [], publishers: [] };
    while (!r.eof()) {
      const tag = r.uint32();
      const fn = tag >>> 3, wt = tag & 7;
      if (fn === 1) {
        const sr = r.sub();
        const s = {
          runs: 0, facts_total: 0, facts_verified: 0, views_total: 0,
          views_verified: 0, total_calls: 0, total_input_tokens: 0, total_cached_tokens: 0,
        };
        while (!sr.eof()) {
          const st = sr.uint32();
          const sfn = st >>> 3, swt = st & 7;
          if (sfn === 1) s.runs = sr.int32();
          else if (sfn === 2) s.facts_total = sr.int32();
          else if (sfn === 3) s.facts_verified = sr.int32();
          else if (sfn === 4) s.views_total = sr.int32();
          else if (sfn === 5) s.views_verified = sr.int32();
          else if (sfn === 6) s.total_calls = sr.int32();
          else if (sfn === 7) s.total_input_tokens = sr.int64();
          else if (sfn === 8) s.total_cached_tokens = sr.int64();
          else sr.skip(swt);
        }
        out.stats = s;
      } else if (fn === 2) out.products.push(r.string());
      else if (fn === 3) out.publishers.push(r.string());
      else r.skip(wt);
    }
    return out;
  }

  function decodeReportsList(buf) {
    const r = new Reader(buf);
    const reports = [];
    while (!r.eof()) {
      const tag = r.uint32();
      const fn = tag >>> 3, wt = tag & 7;
      if (fn === 1) {
        const ir = r.sub();
        const item = {
          run_id: "", pdf_sha256: "", pdf_path: "", runner_version: "", model: "", page_count: 0,
          counts: {}, report_date: "", title: "", publishers: [], products: [],
          author_display: "", institution: "", analyst_name: "", doc_report_date: "", pdf_created_at: "",
        };
        while (!ir.eof()) {
          const it = ir.uint32();
          const ifn = it >>> 3, iwt = it & 7;
          switch (ifn) {
            case 1: item.run_id = ir.string(); break;
            case 2: item.pdf_sha256 = ir.string(); break;
            case 3: item.pdf_path = ir.string(); break;
            case 4: item.runner_version = ir.string(); break;
            case 5: item.model = ir.string(); break;
            case 6: item.page_count = ir.int32(); break;
            case 7: item.counts = decodeReportCounts(ir.sub()); break;
            case 8: item.report_date = ir.string(); break;
            case 9: item.title = ir.string(); break;
            case 10: item.publishers.push(ir.string()); break;
            case 11: item.products.push(ir.string()); break;
            case 12: item.author_display = ir.string(); break;
            case 13: item.institution = ir.string(); break;
            case 14: item.analyst_name = ir.string(); break;
            case 15: item.doc_report_date = ir.string(); break;
            case 16: item.pdf_created_at = ir.string(); break;
            default: ir.skip(iwt);
          }
        }
        reports.push(item);
      } else r.skip(wt);
    }
    return { reports };
  }

  function decodeProductMatrix(buf) {
    const r = new Reader(buf);
    const out = { buckets: [], products: [], dates: [], factor_series: {}, summary: {} };
    while (!r.eof()) {
      const tag = r.uint32();
      const fn = tag >>> 3, wt = tag & 7;
      if (fn === 1) out.buckets.push(decodeProductDateBucket(r.sub()));
      else if (fn === 2) out.products.push(decodeProductSummary(r.sub()));
      else if (fn === 3) out.dates.push(r.string());
      else if (fn === 4) {
        const er = r.sub();
        let prod = "";
        const pts = [];
        while (!er.eof()) {
          const et = er.uint32();
          const efn = et >>> 3, ewt = et & 7;
          if (efn === 1) prod = er.string();
          else if (efn === 2) pts.push(decodeFactorPoint(er.sub()));
          else er.skip(ewt);
        }
        out.factor_series[prod] = pts;
      } else if (fn === 5) {
        const sr = r.sub();
        const s = { total_views: 0, verified_views: 0, bucket_count: 0, product_count: 0, date_count: 0 };
        while (!sr.eof()) {
          const st = sr.uint32();
          const sfn = st >>> 3, swt = st & 7;
          if (sfn === 1) s.total_views = sr.int32();
          else if (sfn === 2) s.verified_views = sr.int32();
          else if (sfn === 3) s.bucket_count = sr.int32();
          else if (sfn === 4) s.product_count = sr.int32();
          else if (sfn === 5) s.date_count = sr.int32();
          else sr.skip(swt);
        }
        out.summary = s;
      } else r.skip(wt);
    }
    return out;
  }

  function decodeReportDetail(buf) {
    const r = new Reader(buf);
    const out = { run: {}, facts: [], views: [], page_texts: [] };
    while (!r.eof()) {
      const tag = r.uint32();
      const fn = tag >>> 3, wt = tag & 7;
      if (fn === 1) {
        const rr = r.sub();
        const run = {
          run_id: "", pdf_sha256: "", pdf_path: "", title: "", report_date: "", page_count: 1,
          counts: {}, products: [], publishers: [], author_display: "",
          visual_gaps: [], skipped_pages: [], review_omissions: [],
        };
        while (!rr.eof()) {
          const rt = rr.uint32();
          const rfn = rt >>> 3, rwt = rt & 7;
          switch (rfn) {
            case 1: run.run_id = rr.string(); break;
            case 2: run.pdf_sha256 = rr.string(); break;
            case 3: run.pdf_path = rr.string(); break;
            case 4: run.title = rr.string(); break;
            case 5: run.report_date = rr.string(); break;
            case 6: run.page_count = rr.int32(); break;
            case 7: run.counts = decodeReportCounts(rr.sub()); break;
            case 8: run.products.push(rr.string()); break;
            case 9: run.publishers.push(rr.string()); break;
            case 10: run.author_display = rr.string(); break;
            case 11: {
              const gr = rr.sub();
              const g = { page_number: 1, title_or_quote: "", reason: "" };
              while (!gr.eof()) {
                const gt = gr.uint32();
                const gfn = gt >>> 3, gwt = gt & 7;
                if (gfn === 1) g.page_number = gr.int32();
                else if (gfn === 2) g.title_or_quote = gr.string();
                else if (gfn === 3) g.reason = gr.string();
                else gr.skip(gwt);
              }
              run.visual_gaps.push(g);
              break;
            }
            case 12: {
              const sp = rr.sub();
              const s = { page_number: 1, reason: "" };
              while (!sp.eof()) {
                const st = sp.uint32();
                const sfn = st >>> 3, swt = st & 7;
                if (sfn === 1) s.page_number = sp.int32();
                else if (sfn === 2) s.reason = sp.string();
                else sp.skip(swt);
              }
              run.skipped_pages.push(s);
              break;
            }
            case 13: {
              const om = rr.sub();
              const o = { subject: "", item_type: "", quote: "", reason: "" };
              while (!om.eof()) {
                const ot = om.uint32();
                const ofn = ot >>> 3, owt = ot & 7;
                if (ofn === 1) o.subject = om.string();
                else if (ofn === 2) o.item_type = om.string();
                else if (ofn === 3) o.quote = om.string();
                else if (ofn === 4) o.reason = om.string();
                else om.skip(owt);
              }
              run.review_omissions.push(o);
              break;
            }
            default: rr.skip(rwt);
          }
        }
        out.run = run;
      } else if (fn === 2) {
        const fr = r.sub();
        const f = {
          item_id: "", page_number: 1, kind: "", metric_category: "", subject: "", metric: "",
          value: "", raw_value_text: "", unit: "", measure_type: "", comparison_kind: "",
          asof: "", period_text: "", source_name: "", source_role: "", quote: "",
          review_status: "", review_reason: "", evidence: { bboxes: [] },
        };
        while (!fr.eof()) {
          const ft = fr.uint32();
          const ffn = ft >>> 3, fwt = ft & 7;
          switch (ffn) {
            case 1: f.item_id = fr.string(); break;
            case 2: f.page_number = fr.int32(); break;
            case 3: f.kind = fr.string(); break;
            case 4: f.metric_category = fr.string(); break;
            case 5: f.subject = fr.string(); break;
            case 6: f.metric = fr.string(); break;
            case 7: f.value = fr.string(); break;
            case 8: f.raw_value_text = fr.string(); break;
            case 9: f.unit = fr.string(); break;
            case 10: f.measure_type = fr.string(); break;
            case 11: f.comparison_kind = fr.string(); break;
            case 12: f.asof = fr.string(); break;
            case 13: f.period_text = fr.string(); break;
            case 14: f.source_name = fr.string(); break;
            case 15: f.source_role = fr.string(); break;
            case 16: f.quote = fr.string(); break;
            case 17: f.review_status = fr.string(); break;
            case 18: f.review_reason = fr.string(); break;
            case 19: f.evidence = decodeEvidence(fr.sub()); break;
            default: fr.skip(fwt);
          }
        }
        out.facts.push(f);
      } else if (fn === 3) {
        out.views.push(decodeViewItem(r.sub()));
      } else if (fn === 4) {
        const pr = r.sub();
        const p = { page_number: 1, text: "", ocr_lines: [] };
        while (!pr.eof()) {
          const pt = pr.uint32();
          const pfn = pt >>> 3, pwt = pt & 7;
          if (pfn === 1) p.page_number = pr.int32();
          else if (pfn === 2) p.text = pr.string();
          else if (pfn === 3) p.ocr_lines.push(pr.string());
          else pr.skip(pwt);
        }
        out.page_texts.push(p);
      } else r.skip(wt);
    }
    return out;
  }

  return {
    decodeOverview,
    decodeReportsList,
    decodeProductMatrix,
    decodeReportDetail,
  };
});
