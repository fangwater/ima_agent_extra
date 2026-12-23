//! Deterministic cross-time stable analyst entity resolution.
//!
//! Builds an in-memory canonical analyst registry from:
//! 1. Embedded corroborated F/Z credential seed (`config/byline_credentials_v1.json`)
//! 2. Aggregated `ima_reports.digest_v2_report_identities` + `byline_evidence`
//! 3. Aggregated `ima_reports.digest_v2_views.section_byline_v1`
//! 4. Optional Hibor catalog `reports.metadata->>'author'` fallback (used only when PDF
//!    single/co-author bylines are absent and never allowed to override printed certificates)
//!
//! Guarantees:
//! - Strictly separates own judgment (`attribution_kind == "author"`) from third-party
//!   relayed views (`cited_source` / `unknown`): relayed views always have `analyst_id = None`,
//!   `analyst_ids = None`, `analyst_cardinality = None`, while exposing `cited_source_name`.
//! - Anchors certified analysts to immutable regulatory license IDs (`anl_z_*`, `anl_f_*`,
//!   `anl_s_*`) so the same analyst retains one ID across time and cross-institution moves.
//! - Prevents false merges from multi-person concatenated `analyst_cert` strings, polluted `F`
//!   templates, and cross-institution homonyms.
//! - Supports 1..=5 co-authors (`analyst_ids` ordered, scalar `analyst_id` = first author,
//!   `analyst_cardinality` = author count; 6+ morning-brief rosters excluded).

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::sync::OnceLock;

use anyhow::{Context, Result};
use regex::Regex;
use serde::Deserialize;
use serde_json::Value;
use sha2::{Digest, Sha256};

pub const ANALYST_IDENTITY_POLICY_VERSION: &str = "analyst-identity-v4";
pub const MAX_COAUTHORS: usize = 5;
/// `analyst_id_tier` of `anl_team_*` identities, which are never individuals.
pub const TEAM_TIER: &str = "team";

const EMBEDDED_CREDENTIALS_JSON: &str =
    include_str!("../../../config/byline_credentials_v1.json");

#[derive(Debug, Clone)]
pub struct AnalystReportAggRow {
    pub institution: String,
    pub analyst_name: String,
    pub analyst_cert: String,
    pub ev_status: String,
    pub mult_sigs: Option<Value>,
    pub hibor_author: Option<String>,
    pub report_count: i64,
    pub min_dt: Option<String>,
    pub max_dt: Option<String>,
}

#[derive(Debug, Clone)]
pub struct SectionBylineAggRow {
    pub institution: String,
    pub name: String,
    pub cert: String,
    pub view_count: i64,
    pub min_dt: Option<String>,
    pub max_dt: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AnalystCatalogRow {
    pub analyst_id: String,
    pub canonical_name: String,
    pub id_tier: String,
    pub cert_z: Option<String>,
    pub cert_f: Option<String>,
    pub cert_s: Option<String>,
    pub institutions: Vec<String>,
    pub first_seen_dt: Option<String>,
    pub last_seen_dt: Option<String>,
    pub report_count: i64,
}

#[derive(Debug, Clone)]
pub struct TeamAggRow {
    pub institution: String,
    pub team: String,
    pub report_count: i64,
    pub min_dt: Option<String>,
    pub max_dt: Option<String>,
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct ResolvedViewAttribution {
    pub analyst_id: Option<String>,
    pub analyst_name: Option<String>,
    pub analyst_ids: Option<Vec<String>>,
    pub analyst_cardinality: Option<i16>,
    pub analyst_id_tier: Option<String>,
    pub analyst_credit_source: Option<String>,
    pub cited_source_name: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
struct ResolvedPerson {
    analyst_id: String,
    canonical_name: String,
    id_tier: &'static str,
}

#[derive(Debug, Clone, PartialEq, Eq)]
enum CertKind {
    Z(String),
    F(String),
    S(String),
    MalformedZ(String),
}

#[derive(Debug, Deserialize)]
struct SeedCredentialsJson {
    #[serde(default)]
    combinations: HashMap<String, SeedCombination>,
}

#[derive(Debug, Deserialize)]
struct SeedCombination {
    name: String,
    f: String,
    z: String,
    #[serde(default = "default_one")]
    source_count: u64,
}

fn default_one() -> u64 {
    1
}

struct NameRegexes {
    ws: Regex,
    valid_cjk: Regex,
    bad_substr: Regex,
    cert_split: Regex,
    author_split: Regex,
    z_std: Regex,
    z_extra_zero: Regex,
    z_malformed: Regex,
    f_std: Regex,
    f_legacy8: Regex,
    f_short7: Regex,
    s_std: Regex,
}

fn regexes() -> &'static NameRegexes {
    static RE: OnceLock<NameRegexes> = OnceLock::new();
    RE.get_or_init(|| NameRegexes {
        ws: Regex::new(r"[\s\u{3000}\u{200b}\u{feff}]+").unwrap(),
        valid_cjk: Regex::new(r"^[\p{Han}·]{2,4}$").unwrap(),
        bad_substr: Regex::new(
            r"团队|研究|期货|中心|投研|资讯|策略|日报|周报|月报|点评|报告|投资|咨询|公司|有限|股份|部门|电话|邮箱|微信|联系|免责|声明|风险|提示|目录|摘要|观点|行情|总结|综述|早报|晚报|晨报|商品|黑色|有色|化工|能化|金属|贵金属|油脂|油料|生猪|养殖|能源|工业|金融|股指|国债|期权|套利|基差|库存|需求|供给|供应|价格|市场|行业|板块|品种|指数|现货|合约|延续|上涨|下跌|震荡|偏强|偏弱|看多|看空|去库|累库|上行|下行|不止|高级|分析|助理|首席|总监|经理|登记|编号|执业|证书|资格|从业|产量|总产|开工|出口|全国|通胀|新闻|日期|结论|价差|手记|许可|谈判|原油|亏损|承接|错配|周度|月度|月出|月储|月维|格局|看涨|偏多|硕士|学士|博士|整理|标的|其他|聚烯烃|铁矿|美元|新增|致谢|能变化|端分化|铂和钯|月以来|量变化|本周值|最低价|总成本|年月日|菜粕|豆粕|沪铝|黄金|伦锌|硅系|路线|铜冠|金源|特朗|卡塔尔|沙特",
        )
        .unwrap(),
        cert_split: Regex::new(r"[/,，、;\s]+").unwrap(),
        author_split: Regex::new(r"[，,、;；/\s]+").unwrap(),
        z_std: Regex::new(r"^Z00\d{5}$").unwrap(),
        z_extra_zero: Regex::new(r"^Z0000\d{4}$").unwrap(),
        z_malformed: Regex::new(r"^Z00\d{4,8}$").unwrap(),
        f_std: Regex::new(r"^(?:F0\d{7}|F02\d{5})$").unwrap(),
        f_legacy8: Regex::new(r"^F3\d{6}$").unwrap(),
        f_short7: Regex::new(r"^F2\d{5}$").unwrap(),
        s_std: Regex::new(r"^S\d{10,14}$").unwrap(),
    })
}

/// Normalize known institution formatting and short-name variants for entity linking.
/// Note: The exported `institution` column on view rows keeps the upstream DB value untouched;
/// this normalization is used strictly for cross-report analyst disambiguation & catalog history.
pub fn normalize_institution(raw: &str) -> String {
    let trimmed = raw.trim().replace('（', "(").replace('）', ")");
    match trimmed.as_str() {
        "格林期货" => "格林大华期货".to_owned(),
        "融达期货(郑州)" => "华融融达期货".to_owned(),
        "国泰期货" => "国泰君安期货".to_owned(),
        "华联期" => "华联期货".to_owned(),
        "紫金天风" => "紫金天风期货".to_owned(),
        "南华纯苯" => "南华期货".to_owned(),
        "国泰海通" => "国泰海通证券".to_owned(),
        "国联民生" => "国联民生证券".to_owned(),
        "大同证券研究" => "大同证券".to_owned(),
        "申万宏源" => "申万宏源证券".to_owned(),
        "中证鹏元资信评估股份有限公司" => "中证鹏元".to_owned(),
        "金元证券研究所" => "金元证券".to_owned(),
        "中国银河" => "银河证券".to_owned(),
        "广金期货" => "广州金控期货".to_owned(),
        "太平洋" => "太平洋证券".to_owned(),
        "国庆后" => String::new(),
        _ => trimmed,
    }
}

/// Deterministically clean and validate a Chinese analyst name, rejecting OCR/headline/role noise.
pub fn clean_person_name(raw: &str) -> Option<String> {
    let re = regexes();
    let mut s = re
        .ws
        .replace_all(raw.trim(), "")
        .trim_matches(|c| matches!(c, '·' | '•' | '・'))
        .to_owned();
    if s.is_empty() {
        return None;
    }
    for suf in ["高级分析师", "首席分析师", "分析师", "研究员", "高级", "分析"] {
        if let Some(stem) = s.strip_suffix(suf) {
            let stem_chars = stem.chars().count();
            if (2..=3).contains(&stem_chars) {
                s = stem.to_owned();
                break;
            }
        }
    }
    if !re.valid_cjk.is_match(&s) {
        return None;
    }
    // Reject exact placeholder/noise terms
    if matches!(
        s.as_str(),
        "张三" | "李四" | "宏观" | "月下" | "沃沃" | "国庆后"
    ) {
        return None;
    }
    // Reject all-identical repeated character noise (e.g. "最最最", "一一一", "大大大")
    let mut chars = s.chars();
    if let Some(first) = chars.next() {
        if chars.all(|c| c == first) {
            return None;
        }
    }
    if re.bad_substr.is_match(&s) {
        return None;
    }
    Some(s)
}

fn classify_code(raw: &str) -> Option<CertKind> {
    let re = regexes();
    let up = re.ws.replace_all(raw.trim(), "").to_ascii_uppercase();
    if up.is_empty() {
        return None;
    }
    let normalized = if re.f_legacy8.is_match(&up) || re.f_short7.is_match(&up) {
        format!("F0{}", &up[1..])
    } else if re.z_extra_zero.is_match(&up) {
        format!("Z{}", &up[2..])
    } else {
        up
    };

    if re.z_std.is_match(&normalized) {
        Some(CertKind::Z(normalized))
    } else if re.f_std.is_match(&normalized) {
        Some(CertKind::F(normalized))
    } else if re.s_std.is_match(&normalized) {
        Some(CertKind::S(normalized))
    } else if re.z_malformed.is_match(&normalized) {
        Some(CertKind::MalformedZ(normalized))
    } else {
        None
    }
}

fn split_and_classify_codes(raw_cert: &str) -> (Vec<String>, Vec<String>, Vec<String>, Vec<String>) {
    let re = regexes();
    let mut zs = BTreeSet::new();
    let mut fs = BTreeSet::new();
    let mut ss = BTreeSet::new();
    let mut mzs = BTreeSet::new();

    for tok in re.cert_split.split(raw_cert) {
        let t = tok.trim();
        if t.is_empty() {
            continue;
        }
        if let Some(kind) = classify_code(t) {
            match kind {
                CertKind::Z(c) => {
                    zs.insert(c);
                }
                CertKind::F(c) => {
                    fs.insert(c);
                }
                CertKind::S(c) => {
                    ss.insert(c);
                }
                CertKind::MalformedZ(c) => {
                    mzs.insert(c);
                }
            }
        }
    }
    (
        zs.into_iter().collect(),
        fs.into_iter().collect(),
        ss.into_iter().collect(),
        mzs.into_iter().collect(),
    )
}

fn hamming_or_adjacent_swap_1(a: &str, b: &str) -> bool {
    let ab = a.as_bytes();
    let bb = b.as_bytes();
    if ab.len() != bb.len() {
        return false;
    }
    let diffs: Vec<usize> = (0..ab.len()).filter(|&i| ab[i] != bb[i]).collect();
    match diffs.as_slice() {
        [_] => true,
        &[i, j] if j == i + 1 && ab[i] == bb[j] && ab[j] == bb[i] => true,
        _ => false,
    }
}

fn edit_distance_le_1(a: &str, b: &str) -> bool {
    if a == b {
        return true;
    }
    if hamming_or_adjacent_swap_1(a, b) {
        return true;
    }
    let ab = a.as_bytes();
    let bb = b.as_bytes();
    if ab.len().abs_diff(bb.len()) != 1 {
        return false;
    }
    let (short, long) = if ab.len() < bb.len() { (ab, bb) } else { (bb, ab) };
    let (mut i, mut j, mut diff) = (0usize, 0usize, 0usize);
    while i < short.len() && j < long.len() {
        if short[i] == long[j] {
            i += 1;
            j += 1;
        } else {
            diff += 1;
            if diff > 1 {
                return false;
            }
            j += 1;
        }
    }
    true
}

fn inst_name_scoped_id(norm_inst: &str, clean_name: &str) -> String {
    let mut hasher = Sha256::new();
    hasher.update(norm_inst.as_bytes());
    hasher.update(b"|");
    hasher.update(clean_name.as_bytes());
    let digest = hasher.finalize();
    let mut hex = String::with_capacity(12);
    for b in &digest[..6] {
        use std::fmt::Write;
        let _ = write!(&mut hex, "{b:02x}");
    }
    format!("anl_in_{hex}")
}

/// Stable ID and display name of an institution's team (`team` = "" for the whole research team).
fn team_identity(raw_institution: &str, team: &str) -> Option<(String, String)> {
    let ni = normalize_institution(raw_institution);
    if ni.is_empty() {
        return None;
    }
    let id = inst_name_scoped_id(&ni, &format!("team:{team}")).replacen("anl_in_", "anl_team_", 1);
    let label = if team.is_empty() { "研究" } else { team };
    Some((id, format!("{ni}{label}团队")))
}

fn z_to_id(z: &str) -> String {
    format!("anl_z_{}", &z[1..])
}

fn f_to_id(f: &str) -> String {
    format!("anl_f_{}", &f[1..])
}

fn s_to_id(s: &str) -> String {
    format!("anl_s_{}", &s[1..])
}

fn majority_key(counts: &HashMap<String, u64>) -> Option<(String, u64, u64)> {
    let total: u64 = counts.values().sum();
    if total == 0 {
        return None;
    }
    counts
        .iter()
        .max_by(|(ka, va), (kb, vb)| va.cmp(vb).then_with(|| kb.cmp(ka)))
        .map(|(k, &v)| (k.clone(), v, total))
}

type PersonAliases = HashMap<(String, String, String), String>;

/// A person's additional printed credential, proven to be theirs or copied from a colleague.
#[derive(Debug, Clone)]
pub struct AnalystAliasRow {
    pub institution: String,
    pub name: String,
    pub code: String,
    pub canonical: String,
}

/// The lasting credential to use instead of `cert`, if this person signed with another one.
fn lasting_cert(aliases: &PersonAliases, norm_inst: &str, name: Option<&str>, cert: &str) -> Option<String> {
    if aliases.is_empty() {
        return None;
    }
    let name = name?;
    let (zs, fs, _, _) = split_and_classify_codes(cert);
    zs.iter()
        .chain(&fs)
        .find_map(|c| aliases.get(&(norm_inst.to_owned(), name.to_owned(), c.clone())).cloned())
}

fn extract_sig_codes_string(sig: &Value) -> String {
    if let Some(arr) = sig.get("codes").and_then(Value::as_array) {
        let parts: Vec<&str> = arr.iter().filter_map(Value::as_str).collect();
        if !parts.is_empty() {
            return parts.join("/");
        }
    }
    sig.get("cert")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_owned()
}

fn is_valid_iso_dt(dt: &str) -> bool {
    dt.len() == 10 && dt.as_bytes()[4] == b'-' && dt.as_bytes()[7] == b'-' && dt != "_unknown"
}

fn update_dt_bounds(cur_min: &mut Option<String>, cur_max: &mut Option<String>, dt_min: Option<&str>, dt_max: Option<&str>) {
    if let Some(d) = dt_min.filter(|s| is_valid_iso_dt(s)) {
        match cur_min {
            Some(existing) if d < existing.as_str() => *existing = d.to_owned(),
            None => *cur_min = Some(d.to_owned()),
            _ => {}
        }
    }
    if let Some(d) = dt_max.filter(|s| is_valid_iso_dt(s)) {
        match cur_max {
            Some(existing) if d > existing.as_str() => *existing = d.to_owned(),
            None => *cur_max = Some(d.to_owned()),
            _ => {}
        }
    }
}

#[derive(Debug, Default)]
struct CatalogAccum {
    canonical_name: String,
    id_tier: &'static str,
    cert_z: Option<String>,
    cert_f_counts: HashMap<String, u64>,
    cert_s: Option<String>,
    institutions: BTreeSet<String>,
    first_seen_dt: Option<String>,
    last_seen_dt: Option<String>,
    report_count: i64,
}

#[derive(Debug)]
pub struct AnalystRegistry {
    /// (norm_inst, clean_name, printed code) -> the person's own lasting credential.
    person_alias: PersonAliases,
    /// Canonical Z code -> canonical Z code (collapses verified OCR single-digit typos/swaps).
    z_alias: HashMap<String, String>,
    /// (malformed_z, clean_name) -> canonical Z code.
    mal_z_alias: HashMap<(String, String), String>,
    /// Canonical Z code -> canonical owner name.
    z_owner: HashMap<String, String>,
    /// Canonical F code -> canonical Z code (when >=90% single-owner binding).
    f_to_canon_z: HashMap<String, String>,
    /// (polluted_f, clean_name) -> canonical Z code.
    fn_to_canon_z: HashMap<(String, String), String>,
    /// Standalone canonical F code -> canonical owner name.
    f_owner: HashMap<String, String>,
    /// Canonical S code -> canonical owner name.
    s_owner: HashMap<String, String>,
    /// (norm_inst, clean_name) -> dominant cert-backed analyst (when >=90% dominance).
    inst_name_to_cert: HashMap<(String, String), ResolvedPerson>,
    /// Final sorted catalog rows for `_catalog/analysts.parquet`.
    catalog_rows: Vec<AnalystCatalogRow>,
}

impl AnalystRegistry {
    /// Empty registry (useful for unit tests without DB/seed).
    pub fn empty() -> Self {
        Self {
            person_alias: PersonAliases::new(),
            z_alias: HashMap::new(),
            mal_z_alias: HashMap::new(),
            z_owner: HashMap::new(),
            f_to_canon_z: HashMap::new(),
            fn_to_canon_z: HashMap::new(),
            f_owner: HashMap::new(),
            s_owner: HashMap::new(),
            inst_name_to_cert: HashMap::new(),
            catalog_rows: Vec::new(),
        }
    }

    /// Build registry using the embedded `config/byline_credentials_v1.json` seed plus DB aggregates.
    pub fn build_with_embedded_seed(
        report_aggs: &[AnalystReportAggRow],
        section_aggs: &[SectionBylineAggRow],
        printed: &[SectionBylineAggRow],
        aliases: &[AnalystAliasRow],
    ) -> Result<Self> {
        Self::build_with_aliases(EMBEDDED_CREDENTIALS_JSON, report_aggs, section_aggs, printed, aliases)
    }

    /// Build registry from explicit seed JSON + aggregated DB inputs (fully deterministic).
    pub fn build_from_seed_json(
        seed_json: &str,
        report_aggs: &[AnalystReportAggRow],
        section_aggs: &[SectionBylineAggRow],
    ) -> Result<Self> {
        Self::build_with_printed(seed_json, report_aggs, section_aggs, &[])
    }

    /// `printed` holds layout-proven credential owners: any other source naming a different
    /// owner for one of those codes is ignored instead of being outvoted.
    pub fn build_with_printed(
        seed_json: &str,
        report_aggs: &[AnalystReportAggRow],
        section_aggs: &[SectionBylineAggRow],
        printed: &[SectionBylineAggRow],
    ) -> Result<Self> {
        Self::build_with_aliases(seed_json, report_aggs, section_aggs, printed, &[])
    }

    /// As above; `aliases` map a person's additional printed credentials to their lasting one
    /// before anything is counted, so reprinted templates neither split nor merge people.
    pub fn build_with_aliases(
        seed_json: &str,
        report_aggs: &[AnalystReportAggRow],
        section_aggs: &[SectionBylineAggRow],
        printed: &[SectionBylineAggRow],
        aliases: &[AnalystAliasRow],
    ) -> Result<Self> {
        let person_alias: PersonAliases = aliases
            .iter()
            .filter_map(|a| {
                let name = clean_person_name(&a.name)?;
                Some(((normalize_institution(&a.institution), name, a.code.clone()), a.canonical.clone()))
            })
            .collect();
        let seed: SeedCredentialsJson = if seed_json.trim().is_empty() {
            SeedCredentialsJson {
                combinations: HashMap::new(),
            }
        } else {
            serde_json::from_str(seed_json)
                .context("failed to parse config/byline_credentials_v1.json")?
        };

        #[derive(Default)]
        struct Pass1 {
            z_names: HashMap<String, HashMap<String, u64>>,
            f_names: HashMap<String, HashMap<String, u64>>,
            s_names: HashMap<String, HashMap<String, u64>>,
            code_insts: HashMap<String, HashMap<String, u64>>,
            fz_pairs: HashMap<(String, String), u64>,
            fzn_pairs: HashMap<(String, String, String), u64>,
            mal_z_obs: HashMap<(String, String), u64>,
            proven: HashMap<String, String>,
            aliases: PersonAliases,
        }

        impl Pass1 {
            fn record_single_sig(
                &mut self,
                norm_inst: &str,
                raw_name: &str,
                raw_cert: &str,
                weight: u64,
            ) {
                if weight == 0 || raw_cert.trim().is_empty() {
                    return;
                }
                let clean = clean_person_name(raw_name);
                let own = lasting_cert(&self.aliases, norm_inst, clean.as_deref(), raw_cert);
                let raw_cert = own.as_deref().unwrap_or(raw_cert);
                let (zs, fs, ss, mzs) = split_and_classify_codes(raw_cert);
                let valid_total = zs.len() + fs.len() + ss.len();
                if let Some(ref nm) = clean {
                    if zs
                        .iter()
                        .chain(&fs)
                        .chain(&ss)
                        .any(|c| self.proven.get(c).is_some_and(|owner| owner != nm))
                    {
                        return;
                    }
                }
                if zs.len() <= 1
                    && fs.len() <= 1
                    && ss.len() <= 1
                    && mzs.is_empty()
                    && valid_total > 0
                {
                    for z in &zs {
                        if let Some(ref nm) = clean {
                            *self
                                .z_names
                                .entry(z.clone())
                                .or_default()
                                .entry(nm.clone())
                                .or_default() += weight;
                        }
                        if !norm_inst.is_empty() {
                            *self
                                .code_insts
                                .entry(z.clone())
                                .or_default()
                                .entry(norm_inst.to_owned())
                                .or_default() += weight;
                        }
                    }
                    for f in &fs {
                        if let Some(ref nm) = clean {
                            *self
                                .f_names
                                .entry(f.clone())
                                .or_default()
                                .entry(nm.clone())
                                .or_default() += weight;
                        }
                        if !norm_inst.is_empty() {
                            *self
                                .code_insts
                                .entry(f.clone())
                                .or_default()
                                .entry(norm_inst.to_owned())
                                .or_default() += weight;
                        }
                    }
                    for s in &ss {
                        if let Some(ref nm) = clean {
                            *self
                                .s_names
                                .entry(s.clone())
                                .or_default()
                                .entry(nm.clone())
                                .or_default() += weight;
                        }
                        if !norm_inst.is_empty() {
                            *self
                                .code_insts
                                .entry(s.clone())
                                .or_default()
                                .entry(norm_inst.to_owned())
                                .or_default() += weight;
                        }
                    }
                    if fs.len() == 1 && zs.len() == 1 {
                        *self.fz_pairs.entry((fs[0].clone(), zs[0].clone())).or_default() += weight;
                        if let Some(ref nm) = clean {
                            *self
                                .fzn_pairs
                                .entry((fs[0].clone(), zs[0].clone(), nm.clone()))
                                .or_default() += weight;
                        }
                    }
                } else if mzs.len() == 1 {
                    if let Some(nm) = clean {
                        *self.mal_z_obs.entry((mzs[0].clone(), nm)).or_default() += weight;
                    }
                }
            }
        }

        let mut p1 = Pass1 { aliases: person_alias.clone(), ..Pass1::default() };
        for row in printed {
            if let Some(nm) = clean_person_name(&row.name) {
                let (zs, fs, ss, _) = split_and_classify_codes(&row.cert);
                for code in zs.into_iter().chain(fs).chain(ss) {
                    p1.proven.insert(code, nm.clone());
                }
            }
        }
        for row in printed {
            let ni = normalize_institution(&row.institution);
            p1.record_single_sig(&ni, &row.name, &row.cert, row.view_count.max(1) as u64);
        }

        // Pass 1a: Seed corroborated (name, F, Z) combinations (primary trusted evidence)
        for combo in seed.combinations.values() {
            let pair_str = format!("{}/{}", combo.f, combo.z);
            p1.record_single_sig("", &combo.name, &pair_str, combo.source_count.max(1));
        }

        // Pass 1b: Report-level single-author resolved certs (primary trusted evidence)
        for row in report_aggs {
            let ni = normalize_institution(&row.institution);
            let w = row.report_count.max(1) as u64;
            if !row.analyst_cert.trim().is_empty() {
                p1.record_single_sig(&ni, &row.analyst_name, &row.analyst_cert, w);
            }
        }

        // Pass 1c: View-level section_byline_v1 (primary trusted evidence)
        for row in section_aggs {
            let ni = normalize_institution(&row.institution);
            let w = row.view_count.max(1) as u64;
            p1.record_single_sig(&ni, &row.name, &row.cert, w);
        }

        // Snapshot primary single-author canonical owners AND (inst, owner) -> Z sets so noisy
        // multi-column PDF `status = "multiple"` signatures can NEVER override an established
        // cert owner OR attach a colleague's unseen Z cert onto an already-certified analyst.
        let primary_z_owner: HashMap<String, String> = p1
            .z_names
            .iter()
            .filter_map(|(k, nc)| majority_key(nc).map(|(owner, _, _)| (k.clone(), owner)))
            .collect();
        let primary_f_owner: HashMap<String, String> = p1
            .f_names
            .iter()
            .filter_map(|(k, nc)| majority_key(nc).map(|(owner, _, _)| (k.clone(), owner)))
            .collect();
        let primary_s_owner: HashMap<String, String> = p1
            .s_names
            .iter()
            .filter_map(|(k, nc)| majority_key(nc).map(|(owner, _, _)| (k.clone(), owner)))
            .collect();
        let mut primary_inst_name_zs: HashMap<(String, String), BTreeSet<String>> = HashMap::new();
        for (z, owner) in &primary_z_owner {
            if let Some(insts) = p1.code_insts.get(z) {
                for inst in insts.keys() {
                    primary_inst_name_zs
                        .entry((inst.clone(), owner.clone()))
                        .or_default()
                        .insert(z.clone());
                }
            }
        }

        // Pass 1d: Fallback evidence from `byline_evidence.status == "multiple"` signatures.
        // Only admit a signature when its codes do not conflict with primary cert owners AND do
        // not attach a conflicting Z cert to an analyst who already has a primary Z at `ni`.
        for row in report_aggs {
            if row.ev_status != "multiple" {
                continue;
            }
            let ni = normalize_institution(&row.institution);
            let w = row.report_count.max(1) as u64;
            if let Some(arr) = row.mult_sigs.as_ref().and_then(Value::as_array) {
                let mut seen_sig = BTreeSet::new();
                for sig in arr {
                    let sname = sig.get("name").and_then(Value::as_str).unwrap_or("");
                    let scert = extract_sig_codes_string(sig);
                    if scert.is_empty() {
                        continue;
                    }
                    let key = (sname.to_owned(), scert.clone());
                    if !seen_sig.insert(key) {
                        continue;
                    }
                    let clean = clean_person_name(sname);
                    let scert = lasting_cert(&person_alias, &ni, clean.as_deref(), &scert).unwrap_or(scert);
                    let (zs, fs, ss, mzs) = split_and_classify_codes(&scert);
                    if zs.len() > 1 || fs.len() > 1 || ss.len() > 1 || !mzs.is_empty() {
                        continue;
                    }
                    let z_conflict = zs.first().is_some_and(|z| {
                        primary_z_owner
                            .get(z)
                            .is_some_and(|po| clean.as_deref() != Some(po.as_str()))
                    });
                    let f_conflict = fs.first().is_some_and(|f| {
                        primary_f_owner
                            .get(f)
                            .is_some_and(|po| clean.as_deref() != Some(po.as_str()))
                    });
                    let s_conflict = ss.first().is_some_and(|s| {
                        primary_s_owner
                            .get(s)
                            .is_some_and(|po| clean.as_deref() != Some(po.as_str()))
                    });
                    let person_z_conflict = match (zs.first(), clean.as_deref()) {
                        (Some(z), Some(nm)) if !ni.is_empty() => primary_inst_name_zs
                            .get(&(ni.clone(), nm.to_owned()))
                            .is_some_and(|known_zs| !known_zs.contains(z)),
                        _ => false,
                    };
                    if z_conflict || f_conflict || s_conflict || person_z_conflict {
                        continue;
                    }
                    p1.record_single_sig(&ni, sname, &scert, w);
                }
            }
        }

        let Pass1 {
            z_names,
            f_names,
            s_names,
            code_insts,
            fz_pairs,
            fzn_pairs,
            mal_z_obs,
            proven: _,
            aliases: _,
        } = p1;

        // Pass 2a: Canonical owner name per Z/F/S
        let mut z_owner_raw: HashMap<String, String> = HashMap::new();
        let mut z_total: HashMap<String, u64> = HashMap::new();
        for (z, nc) in &z_names {
            if let Some((owner, _, tot)) = majority_key(nc) {
                z_owner_raw.insert(z.clone(), owner);
                z_total.insert(z.clone(), tot);
            }
        }
        let mut f_owner: HashMap<String, String> = HashMap::new();
        let mut f_total: HashMap<String, u64> = HashMap::new();
        for (f, nc) in &f_names {
            if let Some((owner, _, tot)) = majority_key(nc) {
                f_owner.insert(f.clone(), owner);
                f_total.insert(f.clone(), tot);
            }
        }
        let mut s_owner: HashMap<String, String> = HashMap::new();
        let mut s_total: HashMap<String, u64> = HashMap::new();
        for (s, nc) in &s_names {
            if let Some((owner, _, tot)) = majority_key(nc) {
                s_owner.insert(s.clone(), owner);
                s_total.insert(s.clone(), tot);
            }
        }

        // Pass 2b: Conservative Z-code OCR single-digit typo / adjacent-swap alias collapse
        // Requires: exact same canonical owner name + shared normalized institution +
        // hamming/adjacent-swap distance == 1 + major_count >= 5 * minor_count.
        let mut by_z_owner: HashMap<String, Vec<String>> = HashMap::new();
        for (z, nm) in &z_owner_raw {
            by_z_owner.entry(nm.clone()).or_default().push(z.clone());
        }
        let mut z_alias: HashMap<String, String> = HashMap::new();
        for zs in by_z_owner.values_mut() {
            if zs.len() < 2 {
                continue;
            }
            zs.sort_by(|a, b| {
                let ca = z_total.get(a).copied().unwrap_or(0);
                let cb = z_total.get(b).copied().unwrap_or(0);
                cb.cmp(&ca).then_with(|| a.cmp(b))
            });
            for i in 0..zs.len() {
                let z_maj = &zs[i];
                if z_alias.contains_key(z_maj) {
                    continue;
                }
                let maj_cnt = z_total.get(z_maj).copied().unwrap_or(0);
                let maj_insts = code_insts.get(z_maj);
                for z_min in &zs[(i + 1)..] {
                    if z_alias.contains_key(z_min) {
                        continue;
                    }
                    let min_cnt = z_total.get(z_min).copied().unwrap_or(0);
                    if min_cnt > 0
                        && maj_cnt >= 5 * min_cnt
                        && hamming_or_adjacent_swap_1(z_maj, z_min)
                    {
                        let shared_inst = match (maj_insts, code_insts.get(z_min)) {
                            (Some(a), Some(b)) => a.keys().any(|k| b.contains_key(k)),
                            _ => false,
                        };
                        if shared_inst {
                            z_alias.insert(z_min.clone(), z_maj.clone());
                        }
                    }
                }
            }
        }

        // Canonical owner map after Z alias collapse
        let mut z_owner: HashMap<String, String> = HashMap::new();
        let mut z_canon_total: HashMap<String, u64> = HashMap::new();
        for (z, owner) in &z_owner_raw {
            let cz = z_alias.get(z).unwrap_or(z);
            let c_owner = z_owner_raw.get(cz).unwrap_or(owner);
            z_owner.insert(cz.clone(), c_owner.clone());
            *z_canon_total.entry(cz.clone()).or_default() += z_total.get(z).copied().unwrap_or(0);
        }

        // Pass 2c: Resolve malformed/truncated Z codes uniquely by same owner name + prefix/edit<=1
        let mut mal_z_alias: HashMap<(String, String), String> = HashMap::new();
        for (mz, nm) in mal_z_obs.keys() {
            if let Some(zs) = by_z_owner.get(nm) {
                let mut matched = BTreeSet::new();
                for z in zs {
                    let cz = z_alias.get(z).unwrap_or(z);
                    if cz.starts_with(mz.as_str())
                        || mz.starts_with(cz.as_str())
                        || edit_distance_le_1(mz, cz)
                    {
                        matched.insert(cz.clone());
                    }
                }
                if matched.len() == 1 {
                    mal_z_alias.insert((mz.clone(), nm.clone()), matched.into_iter().next().unwrap());
                }
            }
        }

        // Pass 2d: Bind F -> canonical Z cleanly (never bridges two distinct people)
        let mut f_to_z_counts: HashMap<String, HashMap<String, u64>> = HashMap::new();
        for ((f, z), &cnt) in &fz_pairs {
            let cz = z_alias.get(z).unwrap_or(z).clone();
            *f_to_z_counts.entry(f.clone()).or_default().entry(cz).or_default() += cnt;
        }
        let mut fn_to_z_counts: HashMap<(String, String), HashMap<String, u64>> = HashMap::new();
        for ((f, z, nm), &cnt) in &fzn_pairs {
            let cz = z_alias.get(z).unwrap_or(z).clone();
            *fn_to_z_counts
                .entry((f.clone(), nm.clone()))
                .or_default()
                .entry(cz)
                .or_default() += cnt;
        }

        let mut f_to_canon_z: HashMap<String, String> = HashMap::new();
        let mut polluted_fs: BTreeSet<String> = BTreeSet::new();
        for (f, zc) in &f_to_z_counts {
            if let Some((top_z, top_cnt, tot)) = majority_key(zc) {
                if top_cnt * 10 >= tot * 9 {
                    f_to_canon_z.insert(f.clone(), top_z);
                } else {
                    polluted_fs.insert(f.clone());
                }
            }
        }

        let mut fn_to_canon_z: HashMap<(String, String), String> = HashMap::new();
        for ((f, nm), zc) in &fn_to_z_counts {
            if let Some((top_z, top_cnt, tot)) = majority_key(zc) {
                if top_cnt * 10 >= tot * 9 {
                    fn_to_canon_z.insert((f.clone(), nm.clone()), top_z);
                }
            }
        }

        // Pass 2e: Build (norm_inst, clean_name) -> cert-backed analyst weighted counts
        let mut inst_name_cert_counts: HashMap<(String, String), HashMap<String, (String, u64)>> =
            HashMap::new();

        for (z, insts) in &code_insts {
            if !z.starts_with('Z') {
                continue;
            }
            let cz = z_alias.get(z).unwrap_or(z);
            let Some(owner) = z_owner.get(cz) else {
                continue;
            };
            let aid = z_to_id(cz);
            for (inst, &cnt) in insts {
                let entry = inst_name_cert_counts
                    .entry((inst.clone(), owner.clone()))
                    .or_default()
                    .entry(aid.clone())
                    .or_insert_with(|| (owner.clone(), 0));
                entry.1 += cnt;
            }
        }

        // Bind unpaired F-only codes to a unique Z-backed analyst if same (inst, owner) matches 1 Z
        let mut f_extra_binds = Vec::new();
        for (f, owner) in &f_owner {
            if f_to_canon_z.contains_key(f) || polluted_fs.contains(f) {
                continue;
            }
            if let Some(insts) = code_insts.get(f) {
                let mut matched_z_ids = BTreeSet::new();
                for inst in insts.keys() {
                    if let Some(id_map) = inst_name_cert_counts.get(&(inst.clone(), owner.clone())) {
                        for aid in id_map.keys() {
                            if aid.starts_with("anl_z_") {
                                matched_z_ids.insert(aid.clone());
                            }
                        }
                    }
                }
                if matched_z_ids.len() == 1 {
                    let only_aid = matched_z_ids.into_iter().next().unwrap();
                    let cz = format!("Z{}", &only_aid["anl_z_".len()..]);
                    f_extra_binds.push((f.clone(), cz));
                }
            }
        }
        for (f, cz) in f_extra_binds {
            f_to_canon_z.insert(f, cz);
        }

        // Add remaining standalone F-only and S-only analysts to (norm_inst, clean_name) map
        for (f, owner) in &f_owner {
            if f_to_canon_z.contains_key(f) || polluted_fs.contains(f) {
                continue;
            }
            let aid = f_to_id(f);
            if let Some(insts) = code_insts.get(f) {
                for (inst, &cnt) in insts {
                    let entry = inst_name_cert_counts
                        .entry((inst.clone(), owner.clone()))
                        .or_default()
                        .entry(aid.clone())
                        .or_insert_with(|| (owner.clone(), 0));
                    entry.1 += cnt;
                }
            }
        }
        for (s, owner) in &s_owner {
            let aid = s_to_id(s);
            if let Some(insts) = code_insts.get(s) {
                for (inst, &cnt) in insts {
                    let entry = inst_name_cert_counts
                        .entry((inst.clone(), owner.clone()))
                        .or_default()
                        .entry(aid.clone())
                        .or_insert_with(|| (owner.clone(), 0));
                    entry.1 += cnt;
                }
            }
        }

        // Only populate (norm_inst, clean_name) -> cert_global when ONE cert ID holds >=90% weight
        let mut inst_name_to_cert: HashMap<(String, String), ResolvedPerson> = HashMap::new();
        for (k, id_map) in &inst_name_cert_counts {
            let total: u64 = id_map.values().map(|(_, c)| *c).sum();
            if total == 0 {
                continue;
            }
            if let Some((top_aid, (top_name, top_cnt))) = id_map
                .iter()
                .max_by(|(a_id, (_, a_c)), (b_id, (_, b_c))| a_c.cmp(b_c).then_with(|| b_id.cmp(a_id)))
            {
                if *top_cnt * 10 >= total * 9 {
                    inst_name_to_cert.insert(
                        k.clone(),
                        ResolvedPerson {
                            analyst_id: top_aid.clone(),
                            canonical_name: top_name.clone(),
                            id_tier: "cert_global",
                        },
                    );
                }
            }
        }

        // Remove unused f_total / s_total warnings via explicit lookup maps
        let _ = (&f_total, &s_total);

        let mut registry = Self {
            person_alias,
            z_alias,
            mal_z_alias,
            z_owner,
            f_to_canon_z,
            fn_to_canon_z,
            f_owner,
            s_owner,
            inst_name_to_cert,
            catalog_rows: Vec::new(),
        };

        // Pass 3: Populate `_catalog/analysts.parquet` deterministically using the EXACT SAME
        // resolution functions used per view row so referential integrity is 100% guaranteed.
        registry.catalog_rows = registry.build_catalog_rows(report_aggs, section_aggs, &fz_pairs);

        Ok(registry)
    }

    /// Add team identities to the catalog so that `anl_team_*` keys resolve like personal ones.
    pub fn add_teams(&mut self, teams: &[TeamAggRow]) {
        let mut acc: BTreeMap<String, AnalystCatalogRow> = BTreeMap::new();
        for t in teams {
            let Some((id, name)) = team_identity(&t.institution, &t.team) else { continue };
            let row = acc.entry(id.clone()).or_insert_with(|| AnalystCatalogRow {
                analyst_id: id,
                canonical_name: name,
                id_tier: TEAM_TIER.to_owned(),
                cert_z: None,
                cert_f: None,
                cert_s: None,
                institutions: vec![normalize_institution(&t.institution)],
                first_seen_dt: None,
                last_seen_dt: None,
                report_count: 0,
            });
            row.report_count += t.report_count;
            update_dt_bounds(
                &mut row.first_seen_dt,
                &mut row.last_seen_dt,
                t.min_dt.as_deref(),
                t.max_dt.as_deref(),
            );
        }
        self.catalog_rows.extend(acc.into_values());
        self.catalog_rows.sort_by(|a, b| a.analyst_id.cmp(&b.analyst_id));
    }

    /// Team identity for an own-judgment view without any individual signer. The individual
    /// author list and count stay NULL so that a team never looks like a single author.
    pub fn with_team(
        &self,
        resolved: ResolvedViewAttribution,
        attribution_kind: &str,
        raw_institution: Option<&str>,
        team: Option<&str>,
    ) -> ResolvedViewAttribution {
        if attribution_kind != "author" || resolved.analyst_id.is_some() {
            return resolved;
        }
        match team.and_then(|t| team_identity(raw_institution.unwrap_or(""), t)) {
            Some((id, name)) => ResolvedViewAttribution {
                analyst_id: Some(id),
                analyst_name: Some(name),
                analyst_id_tier: Some(TEAM_TIER.to_owned()),
                analyst_credit_source: Some("team_signature".to_owned()),
                ..resolved
            },
            None => resolved,
        }
    }

    pub fn catalog_rows(&self) -> &[AnalystCatalogRow] {
        &self.catalog_rows
    }

    /// Resolve a single `(norm_inst, raw_name, raw_cert)` signature to a canonical person.
    fn resolve_single_signature(
        &self,
        norm_inst: &str,
        raw_name: Option<&str>,
        raw_cert: Option<&str>,
    ) -> Option<ResolvedPerson> {
        let clean = raw_name.and_then(clean_person_name);
        let cert_str = raw_cert.unwrap_or("").trim();
        let own = lasting_cert(&self.person_alias, norm_inst, clean.as_deref(), cert_str);
        let cert_str = own.as_deref().unwrap_or(cert_str);

        if !cert_str.is_empty() {
            let (zs, fs, ss, mzs) = split_and_classify_codes(cert_str);

            // Multi-person concatenated cert blob (e.g. F+F+Z+Z): only match the cert whose
            // canonical owner equals `clean_name`, otherwise fall back to `(norm_inst, clean_name)`.
            let is_multi_blob = zs.len() > 1 || fs.len() > 1 || ss.len() > 1;
            if is_multi_blob {
                if let Some(ref nm) = clean {
                    for z in &zs {
                        let cz = self.z_alias.get(z).unwrap_or(z);
                        if self.z_owner.get(cz).map(String::as_str) == Some(nm.as_str()) {
                            return Some(ResolvedPerson {
                                analyst_id: z_to_id(cz),
                                canonical_name: nm.clone(),
                                id_tier: "cert_global",
                            });
                        }
                    }
                    for f in &fs {
                        if let Some(cz) = self
                            .fn_to_canon_z
                            .get(&(f.clone(), nm.clone()))
                            .or_else(|| self.f_to_canon_z.get(f))
                        {
                            if self.z_owner.get(cz).map(String::as_str) == Some(nm.as_str()) {
                                return Some(ResolvedPerson {
                                    analyst_id: z_to_id(cz),
                                    canonical_name: nm.clone(),
                                    id_tier: "cert_global",
                                });
                            }
                        }
                        if self.f_owner.get(f).map(String::as_str) == Some(nm.as_str()) {
                            return Some(ResolvedPerson {
                                analyst_id: f_to_id(f),
                                canonical_name: nm.clone(),
                                id_tier: "cert_global",
                            });
                        }
                    }
                    return self.resolve_name_only(norm_inst, nm);
                }
                return None;
            }

            // Single Z code (standard or uniquely-matched malformed Z)
            let resolved_z: Option<String> = if let Some(z) = zs.first() {
                Some(self.z_alias.get(z).unwrap_or(z).clone())
            } else if let (Some(mz), Some(nm)) = (mzs.first(), clean.as_ref()) {
                self.mal_z_alias.get(&(mz.clone(), nm.clone())).cloned()
            } else {
                None
            };

            if let Some(cz) = resolved_z {
                if let Some(owner) = self.z_owner.get(&cz) {
                    // Guard against PDF template copy-paste where a DIFFERENT verified analyst at
                    // the same institution printed another colleague's Z code.
                    if let Some(ref nm) = clean {
                        if nm != owner && !norm_inst.is_empty() {
                            if let Some(own_person) =
                                self.inst_name_to_cert.get(&(norm_inst.to_owned(), nm.clone()))
                            {
                                if own_person.analyst_id != z_to_id(&cz) {
                                    return Some(own_person.clone());
                                }
                            }
                        }
                    }
                    return Some(ResolvedPerson {
                        analyst_id: z_to_id(&cz),
                        canonical_name: owner.clone(),
                        id_tier: "cert_global",
                    });
                }
                if let Some(nm) = clean {
                    return Some(ResolvedPerson {
                        analyst_id: z_to_id(&cz),
                        canonical_name: nm,
                        id_tier: "cert_global",
                    });
                }
                return None;
            }

            // Single F code (no Z on this signature)
            if let Some(f) = fs.first() {
                if let Some(ref nm) = clean {
                    if let Some(cz) = self.fn_to_canon_z.get(&(f.clone(), nm.clone())) {
                        let owner = self.z_owner.get(cz).cloned().unwrap_or_else(|| nm.clone());
                        return Some(ResolvedPerson {
                            analyst_id: z_to_id(cz),
                            canonical_name: owner,
                            id_tier: "cert_global",
                        });
                    }
                }
                if let Some(cz) = self.f_to_canon_z.get(f) {
                    if let Some(owner) = self.z_owner.get(cz) {
                        if let Some(ref nm) = clean {
                            if nm != owner && !norm_inst.is_empty() {
                                if let Some(own_person) =
                                    self.inst_name_to_cert.get(&(norm_inst.to_owned(), nm.clone()))
                                {
                                    if own_person.analyst_id != z_to_id(cz) {
                                        return Some(own_person.clone());
                                    }
                                }
                            }
                        }
                        return Some(ResolvedPerson {
                            analyst_id: z_to_id(cz),
                            canonical_name: owner.clone(),
                            id_tier: "cert_global",
                        });
                    }
                }
                if let Some(owner) = self.f_owner.get(f) {
                    if let Some(ref nm) = clean {
                        if nm != owner && !norm_inst.is_empty() {
                            if let Some(own_person) =
                                self.inst_name_to_cert.get(&(norm_inst.to_owned(), nm.clone()))
                            {
                                if own_person.analyst_id != f_to_id(f) {
                                    return Some(own_person.clone());
                                }
                            }
                        }
                    }
                    return Some(ResolvedPerson {
                        analyst_id: f_to_id(f),
                        canonical_name: owner.clone(),
                        id_tier: "cert_global",
                    });
                }
                if let Some(nm) = clean {
                    return Some(ResolvedPerson {
                        analyst_id: f_to_id(f),
                        canonical_name: nm,
                        id_tier: "cert_global",
                    });
                }
                return None;
            }

            // Single S code (SAC securities license)
            if let Some(s) = ss.first() {
                if let Some(owner) = self.s_owner.get(s) {
                    return Some(ResolvedPerson {
                        analyst_id: s_to_id(s),
                        canonical_name: owner.clone(),
                        id_tier: "cert_global",
                    });
                }
                if let Some(nm) = clean {
                    return Some(ResolvedPerson {
                        analyst_id: s_to_id(s),
                        canonical_name: nm,
                        id_tier: "cert_global",
                    });
                }
                return None;
            }
        }

        // Cert-free fallback: require clean person name + non-empty normalized institution
        let nm = clean?;
        self.resolve_name_only(norm_inst, &nm)
    }

    fn resolve_name_only(&self, norm_inst: &str, clean_name: &str) -> Option<ResolvedPerson> {
        if norm_inst.is_empty() {
            return None;
        }
        // Reject institution-prefix noise masquerading as a person name (e.g. "铜冠金源" in "铜冠金源期货")
        if clean_name.chars().count() >= 3 && norm_inst.starts_with(clean_name) {
            return None;
        }
        if let Some(cert_person) = self
            .inst_name_to_cert
            .get(&(norm_inst.to_owned(), clean_name.to_owned()))
        {
            return Some(cert_person.clone());
        }
        Some(ResolvedPerson {
            analyst_id: inst_name_scoped_id(norm_inst, clean_name),
            canonical_name: clean_name.to_owned(),
            id_tier: "inst_name_scoped",
        })
    }

    fn resolve_multiple_signatures(
        &self,
        norm_inst: &str,
        sigs: &[Value],
    ) -> Option<Vec<ResolvedPerson>> {
        let mut people = Vec::new();
        let mut seen = BTreeSet::new();
        for sig in sigs {
            let sname = sig.get("name").and_then(Value::as_str);
            let scert = extract_sig_codes_string(sig);
            let cert_opt = if scert.is_empty() {
                None
            } else {
                Some(scert.as_str())
            };
            let clean = sname.and_then(clean_person_name);
            let resolved = match self.resolve_single_signature(norm_inst, sname, cert_opt) {
                Some(p) => {
                    // Column-swap guard for multi-author PDF headers: when a printed author name
                    // disagrees with the attached cert's canonical owner, resolve the printed name
                    // directly so a shifted cert column never steals a colleague's author slot.
                    if let Some(ref nm) = clean {
                        if p.canonical_name != *nm {
                            self.resolve_name_only(norm_inst, nm).or(Some(p))
                        } else {
                            Some(p)
                        }
                    } else {
                        Some(p)
                    }
                }
                None => clean
                    .as_deref()
                    .and_then(|nm| self.resolve_name_only(norm_inst, nm)),
            };
            if let Some(p) = resolved {
                if seen.insert(p.analyst_id.clone()) {
                    people.push(p);
                }
            }
        }
        if people.is_empty() || people.len() > MAX_COAUTHORS {
            return None;
        }
        Some(people)
    }

    fn resolve_hibor_author_list(
        &self,
        norm_inst: &str,
        raw_hibor: &str,
    ) -> Option<Vec<ResolvedPerson>> {
        if norm_inst.is_empty() {
            return None;
        }
        let trimmed = raw_hibor.trim();
        if trimmed.is_empty() {
            return None;
        }
        let re = regexes();
        let tokens: Vec<&str> = re
            .author_split
            .split(trimmed)
            .map(str::trim)
            .filter(|t| !t.is_empty())
            .collect();
        if tokens.is_empty() || tokens.len() > MAX_COAUTHORS {
            return None;
        }
        let mut people = Vec::new();
        let mut seen = BTreeSet::new();
        for tok in tokens {
            // Strict: if ANY token is not a valid clean Chinese person name, reject the whole field
            let clean = clean_person_name(tok)?;
            let person = self.resolve_name_only(norm_inst, &clean)?;
            if seen.insert(person.analyst_id.clone()) {
                people.push(person);
            }
        }
        if people.is_empty() || people.len() > MAX_COAUTHORS {
            return None;
        }
        Some(people)
    }

    /// Resolve view-level analyst attribution while strictly separating own judgment (`author`)
    /// from third-party relayed views (`cited_source` / `unknown`).
    #[allow(clippy::too_many_arguments)]
    pub fn resolve_view_attribution(
        &self,
        attribution_kind: &str,
        raw_attribution_name: Option<&str>,
        raw_institution: Option<&str>,
        section_byline_v1: Option<&Value>,
        report_analyst_name: Option<&str>,
        report_analyst_cert: Option<&str>,
        report_byline_evidence: Option<&Value>,
        hibor_meta_author: Option<&str>,
        printed: Option<(&str, &Value)>,
    ) -> ResolvedViewAttribution {
        // Strict separation: relayed (`cited_source`) and `unknown` views NEVER inherit report
        // analyst IDs into judgment-owner columns.
        if attribution_kind != "author" {
            let cited = raw_attribution_name
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .map(str::to_owned);
            return ResolvedViewAttribution {
                analyst_id: None,
                analyst_name: None,
                analyst_ids: None,
                analyst_cardinality: None,
                analyst_id_tier: None,
                analyst_credit_source: None,
                cited_source_name: cited,
            };
        }

        let ni = normalize_institution(raw_institution.unwrap_or(""));

        // Tier 1: View-level `section_byline_v1` (highest priority for multi-product compilations)
        if let Some(sb) = section_byline_v1.and_then(Value::as_object) {
            let sname = sb.get("name").and_then(Value::as_str);
            let scert = sb.get("cert").and_then(Value::as_str);
            if let Some(p) = self.resolve_single_signature(&ni, sname, scert) {
                return Self::pack_resolved(vec![p], "section_byline");
            }
        }

        // Tier 1b: signature (or printed product duty) of the PDF section enclosing this view
        if let Some((method, people)) = printed {
            if let Some(ps) = people
                .as_array()
                .and_then(|sigs| self.resolve_multiple_signatures(&ni, sigs))
            {
                let source = match (method, ps.len()) {
                    ("duty", _) => "product_duty",
                    (_, 1) => "section_byline",
                    _ => "section_coauthor",
                };
                return Self::pack_resolved(ps, source);
            }
        }

        // Tier 2..5: Report-level resolution (shared identically with `_catalog/analysts.parquet`)
        let ev_status = report_byline_evidence
            .and_then(|v| v.get("status"))
            .and_then(Value::as_str)
            .unwrap_or("");
        let mult_sigs = report_byline_evidence
            .and_then(|v| v.get("signatures"))
            .and_then(Value::as_array)
            .map(Vec::as_slice);
        if let Some((people, source)) = self.resolve_report_level(
            &ni,
            report_analyst_name,
            report_analyst_cert,
            ev_status,
            mult_sigs,
            hibor_meta_author,
        ) {
            return Self::pack_resolved(people, source);
        }

        ResolvedViewAttribution::default()
    }

    /// ID of the single inferred author, limited to people already in the analysts catalog.
    pub fn resolve_inferred(&self, raw_institution: Option<&str>, people: &Value) -> Option<String> {
        let ni = normalize_institution(raw_institution.unwrap_or(""));
        let found = self.resolve_multiple_signatures(&ni, people.as_array()?)?;
        let [person] = found.as_slice() else { return None };
        self.catalog_rows()
            .binary_search_by(|row| row.analyst_id.as_str().cmp(&person.analyst_id))
            .is_ok()
            .then(|| person.analyst_id.clone())
    }

    /// Shared report-level resolution ladder used by both `resolve_view_attribution`
    /// and `build_catalog_rows` to guarantee 100% referential integrity between
    /// view partitions and `_catalog/analysts.parquet`.
    fn resolve_report_level(
        &self,
        norm_inst: &str,
        report_analyst_name: Option<&str>,
        report_analyst_cert: Option<&str>,
        ev_status: &str,
        mult_sigs: Option<&[Value]>,
        hibor_meta_author: Option<&str>,
    ) -> Option<(Vec<ResolvedPerson>, &'static str)> {
        // Tier 2 & 3: Report-level single author (`digest_v2_report_identities`)
        let rep_cert = report_analyst_cert.map(str::trim).filter(|s| !s.is_empty());
        let rep_name = report_analyst_name.map(str::trim).filter(|s| !s.is_empty());
        if rep_cert.is_some() || rep_name.is_some() {
            if let Some(p) = self.resolve_single_signature(norm_inst, rep_name, rep_cert) {
                let source = if rep_cert.is_some() {
                    "pdf_cert"
                } else {
                    "pdf_name"
                };
                return Some((vec![p], source));
            }
        }

        // Tier 4: Report-level PDF co-authors (`byline_evidence.status == "multiple"`, 1..=5 authors)
        if ev_status == "multiple" {
            if let Some(sigs) = mult_sigs {
                if let Some(people) = self.resolve_multiple_signatures(norm_inst, sigs) {
                    let has_code = sigs.iter().any(|s| !extract_sig_codes_string(s).is_empty());
                    let source = if people.len() == 1 {
                        if has_code { "pdf_cert" } else { "pdf_name" }
                    } else {
                        "pdf_coauthor"
                    };
                    return Some((people, source));
                }
            }
            return None;
        }

        // Do not apply Hibor catalog fallback to explicit team-only or multi-section roster reports
        if matches!(ev_status, "team" | "section_or_roster") {
            return None;
        }

        // Tier 5: Hibor upstream catalog `reports.metadata->>'author'` fallback (1..=5 authors)
        if let Some(hibor) = hibor_meta_author {
            if let Some(people) = self.resolve_hibor_author_list(norm_inst, hibor) {
                let source = if people.len() == 1 {
                    "hibor_catalog_single"
                } else {
                    "hibor_catalog_coauthor"
                };
                return Some((people, source));
            }
        }

        None
    }

    fn pack_resolved(people: Vec<ResolvedPerson>, credit_source: &str) -> ResolvedViewAttribution {
        let primary = &people[0];
        let ids: Vec<String> = people.iter().map(|p| p.analyst_id.clone()).collect();
        let card = ids.len() as i16;
        ResolvedViewAttribution {
            analyst_id: Some(primary.analyst_id.clone()),
            analyst_name: Some(primary.canonical_name.clone()),
            analyst_ids: Some(ids),
            analyst_cardinality: Some(card),
            analyst_id_tier: Some(primary.id_tier.to_owned()),
            analyst_credit_source: Some(credit_source.to_owned()),
            cited_source_name: None,
        }
    }

    fn build_catalog_rows(
        &self,
        report_aggs: &[AnalystReportAggRow],
        section_aggs: &[SectionBylineAggRow],
        fz_pairs: &HashMap<(String, String), u64>,
    ) -> Vec<AnalystCatalogRow> {
        let mut acc: BTreeMap<String, CatalogAccum> = BTreeMap::new();

        // Pre-seed Z->F weights so every Z-backed analyst displays their primary F cert
        let mut z_to_f_weights: HashMap<String, HashMap<String, u64>> = HashMap::new();
        for ((f, z), &cnt) in fz_pairs {
            let cz = self.z_alias.get(z).unwrap_or(z);
            *z_to_f_weights
                .entry(z_to_id(cz))
                .or_default()
                .entry(f.clone())
                .or_default() += cnt;
        }

        let mut touch_person = |p: &ResolvedPerson,
                                ni: &str,
                                rep_cnt: i64,
                                only_count_if_new: bool,
                                min_dt: Option<&str>,
                                max_dt: Option<&str>| {
            let mut is_new = false;
            let entry = acc.entry(p.analyst_id.clone()).or_insert_with(|| {
                is_new = true;
                let mut ca = CatalogAccum {
                    canonical_name: p.canonical_name.clone(),
                    id_tier: p.id_tier,
                    ..CatalogAccum::default()
                };
                if let Some(z_digits) = p.analyst_id.strip_prefix("anl_z_") {
                    ca.cert_z = Some(format!("Z{z_digits}"));
                    if let Some(fmap) = z_to_f_weights.get(&p.analyst_id) {
                        ca.cert_f_counts = fmap.clone();
                    }
                } else if let Some(f_digits) = p.analyst_id.strip_prefix("anl_f_") {
                    *ca.cert_f_counts.entry(format!("F{f_digits}")).or_default() += 1;
                } else if let Some(s_digits) = p.analyst_id.strip_prefix("anl_s_") {
                    ca.cert_s = Some(format!("S{s_digits}"));
                }
                ca
            });
            if !ni.is_empty() {
                entry.institutions.insert(ni.to_owned());
            }
            if !only_count_if_new || is_new {
                entry.report_count += rep_cnt;
            }
            update_dt_bounds(&mut entry.first_seen_dt, &mut entry.last_seen_dt, min_dt, max_dt);
        };

        for row in report_aggs {
            let ni = normalize_institution(&row.institution);
            let mult_sigs = row.mult_sigs.as_ref().and_then(Value::as_array).map(Vec::as_slice);
            if let Some((ps, _source)) = self.resolve_report_level(
                &ni,
                Some(row.analyst_name.as_str()),
                Some(row.analyst_cert.as_str()),
                &row.ev_status,
                mult_sigs,
                row.hibor_author.as_deref(),
            ) {
                for p in &ps {
                    touch_person(
                        p,
                        &ni,
                        row.report_count,
                        false,
                        row.min_dt.as_deref(),
                        row.max_dt.as_deref(),
                    );
                }
            }
        }

        // Also ensure every section_byline_v1 analyst exists in `_catalog/analysts.parquet`
        for row in section_aggs {
            let ni = normalize_institution(&row.institution);
            let cert_opt = if row.cert.trim().is_empty() {
                None
            } else {
                Some(row.cert.as_str())
            };
            let name_opt = if row.name.trim().is_empty() {
                None
            } else {
                Some(row.name.as_str())
            };
            if let Some(p) = self.resolve_single_signature(&ni, name_opt, cert_opt) {
                // Report count comes from report-level aggs; add 1 only if section-only
                touch_person(
                    &p,
                    &ni,
                    1,
                    true,
                    row.min_dt.as_deref(),
                    row.max_dt.as_deref(),
                );
            }
        }

        acc.into_iter()
            .map(|(analyst_id, ca)| {
                let cert_f = majority_key(&ca.cert_f_counts).map(|(f, _, _)| f);
                AnalystCatalogRow {
                    analyst_id,
                    canonical_name: ca.canonical_name,
                    id_tier: ca.id_tier.to_owned(),
                    cert_z: ca.cert_z,
                    cert_f,
                    cert_s: ca.cert_s,
                    institutions: ca.institutions.into_iter().collect(),
                    first_seen_dt: ca.first_seen_dt,
                    last_seen_dt: ca.last_seen_dt,
                    report_count: ca.report_count,
                }
            })
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn agg(
        inst: &str,
        name: &str,
        cert: &str,
        ev_status: &str,
        mult_sigs: Option<Value>,
        hibor_author: Option<&str>,
        cnt: i64,
    ) -> AnalystReportAggRow {
        AnalystReportAggRow {
            institution: inst.to_owned(),
            analyst_name: name.to_owned(),
            analyst_cert: cert.to_owned(),
            ev_status: ev_status.to_owned(),
            mult_sigs,
            hibor_author: hibor_author.map(str::to_owned),
            report_count: cnt,
            min_dt: Some("2025-01-02".to_owned()),
            max_dt: Some("2026-12-08".to_owned()),
        }
    }

    #[test]
    fn clean_name_filters_noise_and_keeps_valid_cjk() {
        assert_eq!(clean_person_name("张  航"), Some("张航".to_owned()));
        assert_eq!(clean_person_name("姚禹高级"), Some("姚禹".to_owned()));
        assert_eq!(clean_person_name("安然分析"), Some("安然".to_owned()));
        assert_eq!(clean_person_name("去库延续"), None);
        assert_eq!(clean_person_name("宏观"), None);
        assert_eq!(clean_person_name("上行不止"), None);
        assert_eq!(clean_person_name("最最最"), None);
        assert_eq!(clean_person_name("张三"), None);
        assert_eq!(clean_person_name("登记编号"), None);
        assert_eq!(clean_person_name("华泰期货研究院"), None);
    }

    #[test]
    fn cross_institution_job_change_keeps_same_global_z_id() {
        let aggs = vec![
            agg("国信期货", "邵荟憧", "F3055550/Z0015224", "resolved", None, None, 30),
            agg("国贸期货", "邵荟憧", "F03055550/Z0015224", "resolved", None, None, 40),
        ];
        let reg = AnalystRegistry::build_from_seed_json("", &aggs, &[]).unwrap();

        let r1 = reg.resolve_view_attribution(
            "author",
            None,
            Some("国信期货"),
            None,
            Some("邵荟憧"),
            Some("F3055550/Z0015224"),
            None,
            None, None);
        let r2 = reg.resolve_view_attribution(
            "author",
            None,
            Some("国贸期货"),
            None,
            Some("邵荟憧"),
            Some("F03055550"),
            None,
            None, None);
        assert_eq!(r1.analyst_id.as_deref(), Some("anl_z_0015224"));
        assert_eq!(r2.analyst_id.as_deref(), Some("anl_z_0015224"));
        assert_eq!(r1.analyst_id_tier.as_deref(), Some("cert_global"));
        assert_eq!(r1.cited_source_name, None);

        let cat = reg
            .catalog_rows()
            .iter()
            .find(|r| r.analyst_id == "anl_z_0015224")
            .unwrap();
        assert_eq!(cat.canonical_name, "邵荟憧");
        assert_eq!(cat.institutions, vec!["国信期货", "国贸期货"]);
        assert_eq!(cat.cert_z.as_deref(), Some("Z0015224"));
        assert_eq!(cat.cert_f.as_deref(), Some("F03055550"));
    }

    #[test]
    fn homonyms_at_different_institutions_never_collide() {
        let aggs = vec![
            agg("银河期货", "黄莹", "F03111919/Z0018607", "resolved", None, None, 50),
            agg("申银万国期货", "黄莹", "F3053602/Z0015364", "resolved", None, None, 40),
            agg("华泰期货", "陈明", "", "resolved", None, None, 10),
            agg("永安期货", "陈明", "", "resolved", None, None, 10),
        ];
        let reg = AnalystRegistry::build_from_seed_json("", &aggs, &[]).unwrap();

        let h1 = reg.resolve_view_attribution("author", None, Some("银河期货"), None, Some("黄莹"), None, None, None, None);
        let h2 = reg.resolve_view_attribution("author", None, Some("申银万国期货"), None, Some("黄莹"), None, None, None, None);
        assert_eq!(h1.analyst_id.as_deref(), Some("anl_z_0018607"));
        assert_eq!(h2.analyst_id.as_deref(), Some("anl_z_0015364"));

        // Uncertified homonyms stay institution-scoped and distinct
        let c1 = reg.resolve_view_attribution("author", None, Some("华泰期货"), None, Some("陈明"), None, None, None, None);
        let c2 = reg.resolve_view_attribution("author", None, Some("永安期货"), None, Some("陈明"), None, None, None, None);
        assert_ne!(c1.analyst_id, c2.analyst_id);
        assert_eq!(c1.analyst_id_tier.as_deref(), Some("inst_name_scoped"));
        assert!(c1.analyst_id.as_deref().unwrap().starts_with("anl_in_"));
    }

    #[test]
    fn z_ocr_typo_transposition_truncated_and_noise_name_handled_cleanly() {
        let aggs = vec![
            agg("东证期货", "陈张晴", "F03133806/Z0024295", "resolved", None, None, 228),
            agg("东证期货", "陈张晴", "F03133806/Z0044295", "resolved", None, None, 3),
            agg("国泰君安期货", "郑玉洁", "Z0021502", "resolved", None, None, 474),
            agg("国泰君安期货", "郑玉洁", "Z0021520", "resolved", None, None, 1),
            agg("东亚期货", "陈乃轩", "F03114325/Z0023138", "resolved", None, None, 100),
            agg("东亚期货", "陈乃轩", "Z002313", "resolved", None, None, 5),
            agg("大越期货", "金泽彬", "F3048432/Z0015557", "resolved", None, None, 1000),
            agg("大越期货", "上行不止", "F3048432/Z0015557", "resolved", None, None, 1),
        ];
        let reg = AnalystRegistry::build_from_seed_json("", &aggs, &[]).unwrap();

        let czq = reg.resolve_view_attribution("author", None, Some("东证期货"), None, Some("陈张晴"), Some("Z0044295"), None, None, None);
        assert_eq!(czq.analyst_id.as_deref(), Some("anl_z_0024295"));

        let zyj = reg.resolve_view_attribution("author", None, Some("国泰君安期货"), None, Some("郑玉洁"), Some("Z0021520"), None, None, None);
        assert_eq!(zyj.analyst_id.as_deref(), Some("anl_z_0021502"));

        let cnx = reg.resolve_view_attribution("author", None, Some("东亚期货"), None, Some("陈乃轩"), Some("Z002313"), None, None, None);
        assert_eq!(cnx.analyst_id.as_deref(), Some("anl_z_0023138"));

        // Noise headline "上行不止" with valid Z cert resolves to canonical owner 金泽彬
        let jzb = reg.resolve_view_attribution("author", None, Some("大越期货"), None, Some("上行不止"), Some("Z0015557"), None, None, None);
        assert_eq!(jzb.analyst_id.as_deref(), Some("anl_z_0015557"));
        assert_eq!(jzb.analyst_name.as_deref(), Some("金泽彬"));
    }

    #[test]
    fn multi_person_cert_blob_never_chains_distinct_analysts() {
        let aggs = vec![
            agg("华联期货", "黄忠夏", "F0285615/Z0010771", "resolved", None, None, 200),
            agg("华联期货", "蒋琴", "F3027808/Z0014038", "resolved", None, None, 130),
            // Corrupted multi-person blob concatenating both people's certs
            agg(
                "华联期货",
                "黄忠夏",
                "F0285615/Z0010771/F3027808/Z0014038",
                "resolved",
                None,
                None,
                5,
            ),
        ];
        let reg = AnalystRegistry::build_from_seed_json("", &aggs, &[]).unwrap();

        let a = reg.resolve_view_attribution("author", None, Some("华联期货"), None, Some("黄忠夏"), Some("F0285615/Z0010771/F3027808/Z0014038"), None, None, None);
        let b = reg.resolve_view_attribution("author", None, Some("华联期货"), None, Some("蒋琴"), Some("Z0014038"), None, None, None);
        assert_eq!(a.analyst_id.as_deref(), Some("anl_z_0010771"));
        assert_eq!(b.analyst_id.as_deref(), Some("anl_z_0014038"));
    }

    #[test]
    fn coauthors_pick_first_author_and_reject_6plus_roster() {
        let mult_2 = json!({
            "status": "multiple",
            "signatures": [
                {"name": "娄载亮", "page": 1, "codes": ["F0278872", "Z0010402"]},
                {"name": "李佩昆", "page": 1, "codes": ["F03091778", "Z0020611"]},
                {"name": "娄载亮", "page": 52, "codes": ["F0278872", "Z0010402"]}
            ]
        });
        let mult_6 = json!({
            "status": "multiple",
            "signatures": [
                {"name": "赵一", "codes": ["Z0000001"]},
                {"name": "钱二", "codes": ["Z0000002"]},
                {"name": "孙三", "codes": ["Z0000003"]},
                {"name": "李四", "codes": ["Z0000004"]},
                {"name": "周五", "codes": ["Z0000005"]},
                {"name": "吴六", "codes": ["Z0000006"]},
                {"name": "郑七", "codes": ["Z0000007"]}
            ]
        });
        let aggs = vec![
            agg("中泰期货", "", "", "multiple", Some(mult_2["signatures"].clone()), None, 50),
            agg("某期货", "", "", "unresolved", None, Some("王静，苏妙达"), 20),
            agg("某期货", "王静", "F0235424/Z0000771", "resolved", None, None, 100),
        ];
        let reg = AnalystRegistry::build_from_seed_json("", &aggs, &[]).unwrap();

        let r_co = reg.resolve_view_attribution("author", None, Some("中泰期货"), None, None, None, Some(&mult_2), None, None);
        assert_eq!(r_co.analyst_id.as_deref(), Some("anl_z_0010402"));
        assert_eq!(r_co.analyst_name.as_deref(), Some("娄载亮"));
        assert_eq!(
            r_co.analyst_ids,
            Some(vec!["anl_z_0010402".to_owned(), "anl_z_0020611".to_owned()])
        );
        assert_eq!(r_co.analyst_cardinality, Some(2));
        assert_eq!(r_co.analyst_credit_source.as_deref(), Some("pdf_coauthor"));

        // 6+ roster is excluded
        let r_roster = reg.resolve_view_attribution("author", None, Some("中泰期货"), None, None, None, Some(&mult_6), None, None);
        assert_eq!(r_roster.analyst_id, None);
        assert_eq!(r_roster.analyst_ids, None);

        // Hibor catalog fallback co-authors: first author matches cert_global, second inst_name_scoped
        let r_hibor = reg.resolve_view_attribution("author", None, Some("某期货"), None, None, None, None, Some("王静，苏妙达"), None);
        assert_eq!(r_hibor.analyst_id.as_deref(), Some("anl_z_0000771"));
        assert_eq!(r_hibor.analyst_name.as_deref(), Some("王静"));
        assert_eq!(r_hibor.analyst_cardinality, Some(2));
        assert_eq!(r_hibor.analyst_credit_source.as_deref(), Some("hibor_catalog_coauthor"));
        assert_eq!(r_hibor.analyst_id_tier.as_deref(), Some("cert_global"));
        assert!(r_hibor.analyst_ids.as_ref().unwrap()[1].starts_with("anl_in_"));
    }

    #[test]
    fn cited_source_and_unknown_strictly_separated_from_own_judgment() {
        let aggs = vec![agg(
            "国泰君安期货",
            "张航",
            "Z0018008",
            "resolved",
            None,
            None,
            100,
        )];
        let reg = AnalystRegistry::build_from_seed_json("", &aggs, &[]).unwrap();

        let own = reg.resolve_view_attribution(
            "author",
            Some("国泰君安期货研究所"),
            Some("国泰君安期货"),
            None,
            Some("张航"),
            Some("Z0018008"),
            None,
            None, None);
        assert_eq!(own.analyst_id.as_deref(), Some("anl_z_0018008"));
        assert_eq!(own.cited_source_name, None);

        let relayed = reg.resolve_view_attribution(
            "cited_source",
            Some("Mysteel"),
            Some("国泰君安期货"),
            None,
            Some("张航"),
            Some("Z0018008"),
            None,
            None, None);
        assert_eq!(relayed.analyst_id, None);
        assert_eq!(relayed.analyst_name, None);
        assert_eq!(relayed.analyst_ids, None);
        assert_eq!(relayed.analyst_cardinality, None);
        assert_eq!(relayed.analyst_id_tier, None);
        assert_eq!(relayed.analyst_credit_source, None);
        assert_eq!(relayed.cited_source_name.as_deref(), Some("Mysteel"));

        let unk = reg.resolve_view_attribution(
            "unknown",
            None,
            Some("国泰君安期货"),
            None,
            Some("张航"),
            Some("Z0018008"),
            None,
            None, None);
        assert_eq!(unk.analyst_id, None);
        assert_eq!(unk.analyst_ids, None);
    }

    #[test]
    fn section_byline_overrides_report_level_author() {
        let sec = vec![SectionBylineAggRow {
            institution: "国泰君安期货".to_owned(),
            name: "张航".to_owned(),
            cert: "Z0018008".to_owned(),
            view_count: 50,
            min_dt: Some("2025-05-01".to_owned()),
            max_dt: Some("2026-12-08".to_owned()),
        }];
        let aggs = vec![agg(
            "国泰君安期货",
            "张广硕",
            "Z0020198",
            "resolved",
            None,
            None,
            100,
        )];
        let reg = AnalystRegistry::build_from_seed_json("", &aggs, &sec).unwrap();

        let sb = json!({"name": "张航", "cert": "Z0018008", "product": "多晶硅"});
        let res = reg.resolve_view_attribution(
            "author",
            None,
            Some("国泰君安期货"),
            Some(&sb),
            Some("张广硕"),
            Some("Z0020198"),
            None,
            None, None);
        assert_eq!(res.analyst_id.as_deref(), Some("anl_z_0018008"));
        assert_eq!(res.analyst_name.as_deref(), Some("张航"));
        assert_eq!(res.analyst_credit_source.as_deref(), Some("section_byline"));
    }

    #[test]
    fn multiple_column_swap_never_pollutes_primary_cert_owner() {
        // Real-world regression: 2-column PDF headers swapped (师橙, Z0014806=封帆's cert) and
        // (陈思捷, Z0016047=师橙's cert) in `multiple` signatures, while single-author reports
        // clearly establish 师橙=Z0016047 and 封帆=Z0014806.
        let swapped = json!([
            {"name": "师橙", "codes": ["F3046665", "Z0014806"]},
            {"name": "陈思捷", "codes": ["F3080232", "Z0016047"]}
        ]);
        let aggs = vec![
            agg("华泰期货", "师橙", "F3080232/Z0016047", "resolved", None, None, 29),
            agg("华泰期货", "封帆", "F3046665/Z0014806", "resolved", None, None, 4),
            agg("华泰期货", "", "", "multiple", Some(swapped.clone()), None, 19),
            agg("华泰期货", "", "", "unresolved", None, Some("师橙"), 500),
        ];
        let reg = AnalystRegistry::build_from_seed_json("", &aggs, &[]).unwrap();

        // Cert-free Hibor reports of 师橙 must upgrade to Z0016047 (never split to inst_name_scoped)
        let hibor = reg.resolve_view_attribution(
            "author",
            None,
            Some("华泰期货"),
            None,
            None,
            None,
            None,
            Some("师橙"), None);
        assert_eq!(hibor.analyst_id.as_deref(), Some("anl_z_0016047"));
        assert_eq!(hibor.analyst_name.as_deref(), Some("师橙"));
        assert_eq!(hibor.analyst_id_tier.as_deref(), Some("cert_global"));

        // Swapped multiple-author report resolves 师橙 as first author (Z0016047) and 陈思捷 as
        // second author (inst_name_scoped), NEVER attributing 师橙's slot to 封帆!
        let ev = json!({"status": "multiple", "signatures": swapped});
        let co = reg.resolve_view_attribution(
            "author",
            None,
            Some("华泰期货"),
            None,
            None,
            None,
            Some(&ev),
            None, None);
        assert_eq!(co.analyst_id.as_deref(), Some("anl_z_0016047"));
        assert_eq!(co.analyst_name.as_deref(), Some("师橙"));
        assert_eq!(co.analyst_cardinality, Some(2));
        let ids = co.analyst_ids.unwrap();
        assert_eq!(ids[0], "anl_z_0016047");
        assert!(ids[1].starts_with("anl_in_"));

        // Leading dot stripping & noise filtering
        assert_eq!(clean_person_name("·陈嘉昕").as_deref(), Some("陈嘉昕"));
        assert_eq!(clean_person_name("周度总产"), None);
        assert_eq!(clean_person_name("菜粕"), None);
        assert_eq!(clean_person_name("国内新闻"), None);
    }

    #[test]
    fn teams_fill_only_unsigned_own_views_and_never_count_as_an_author() {
        let mut reg = AnalystRegistry::build_from_seed_json("", &[], &[]).unwrap();
        let agg = |team: &str| TeamAggRow {
            institution: "永安期货".into(), team: team.into(), report_count: 2, min_dt: None, max_dt: None,
        };
        reg.add_teams(&[agg("能化"), agg("黑色"), agg("")]);
        let run = |kind: &str, team: Option<&str>| {
            reg.with_team(ResolvedViewAttribution::default(), kind, Some("永安期货"), team)
        };
        let chem = run("author", Some("能化"));
        assert_eq!(chem.analyst_name.as_deref(), Some("永安期货能化团队"));
        assert_eq!(chem.analyst_id_tier.as_deref(), Some(TEAM_TIER));
        assert_eq!((chem.analyst_ids.clone(), chem.analyst_cardinality), (None, None));
        assert!(chem.analyst_id.as_deref().unwrap().starts_with("anl_team_"));
        assert_ne!(chem.analyst_id, run("author", Some("黑色")).analyst_id);
        assert_eq!(run("author", Some("")).analyst_name.as_deref(), Some("永安期货研究团队"));
        assert_eq!(run("author", None), ResolvedViewAttribution::default());
        assert_eq!(run("cited_source", Some("能化")).analyst_id, None);
        let person = ResolvedViewAttribution { analyst_id: Some("anl_z_0000001".into()), ..Default::default() };
        assert_eq!(reg.with_team(person.clone(), "author", Some("永安期货"), Some("能化")), person);
        assert_eq!(reg.catalog_rows().len(), 3);
        assert!(reg.catalog_rows().windows(2).all(|w| w[0].analyst_id < w[1].analyst_id));
    }

    #[test]
    fn one_person_with_two_printed_credentials_keeps_one_id() {
        // 沈忱 signs bond reports on 彭烜's template; 彭烜 keeps his own credential.
        let aggs = vec![
            agg("银河期货", "沈忱", "F3035416/Z0015142", "", None, None, 459),
            agg("银河期货", "沈忱", "F3053225/Z0015885", "", None, None, 47),
        ];
        let printed = vec![SectionBylineAggRow {
            institution: "银河期货".into(),
            name: "彭烜".into(),
            cert: "F03035416/Z0015142".into(),
            view_count: 99,
            min_dt: None,
            max_dt: None,
        }];
        let aliases = vec![AnalystAliasRow {
            institution: "银河期货".into(),
            name: "沈忱".into(),
            code: "Z0015142".into(),
            canonical: "Z0015885".into(),
        }];
        let reg = AnalystRegistry::build_with_aliases("", &aggs, &[], &printed, &aliases).unwrap();
        let id = |n: &str, c: Option<&str>| {
            reg.resolve_view_attribution(
                "author", None, Some("银河期货"), None, Some(n), c, None, None, None,
            )
            .analyst_id
            .unwrap()
        };
        assert_eq!(id("沈忱", Some("F3035416/Z0015142")), "anl_z_0015885");
        assert_eq!(id("沈忱", None), "anl_z_0015885");
        assert_eq!(id("彭烜", Some("F3035416/Z0015142")), "anl_z_0015142");
    }

    #[test]
    fn printed_credentials_override_shifted_legacy_owner() {
        // Legacy linear parsing paired 师橙 with the certificate of the column to the left.
        let aggs = vec![agg("华泰期货", "师橙", "F3080232/Z0016047", "", None, None, 29)];
        let row = |name: &str, cert: &str| SectionBylineAggRow {
            institution: "华泰期货".into(),
            name: name.into(),
            cert: cert.into(),
            view_count: 12,
            min_dt: None,
            max_dt: None,
        };
        let printed = vec![row("陈思捷", "F03080232/Z0016047"), row("师橙", "F03046665/Z0014806")];
        let reg = AnalystRegistry::build_with_printed("", &aggs, &[], &printed).unwrap();
        let by_name = |n: &str, c: Option<&str>| {
            let r = reg.resolve_view_attribution(
                "author", None, Some("华泰期货"), None, Some(n), c, None, None, None,
            );
            (r.analyst_id.unwrap(), r.analyst_name.unwrap())
        };
        assert_eq!(by_name("师橙", None), ("anl_z_0014806".into(), "师橙".into()));
        assert_eq!(by_name("陈思捷", None), ("anl_z_0016047".into(), "陈思捷".into()));
        assert_eq!(by_name("师橙", Some("F3080232/Z0016047")), ("anl_z_0014806".into(), "师橙".into()));
    }

    #[test]
    fn printed_view_signers_beat_report_authors_but_never_own_relayed_views() {
        let reg = AnalystRegistry::build_from_seed_json("", &[], &[]).unwrap();
        let people = serde_json::json!([{"name": "周小球", "codes": ["Z0001891"]}, {"name": "吴昊", "codes": ["Z0018592"]}]);
        let run = |kind: &str| {
            reg.resolve_view_attribution(
                kind, Some("某机构"), Some("国泰君安期货"), None, None, None, None, Some("王蓉"),
                Some(("section", &people)),
            )
        };
        let own = run("author");
        assert_eq!(own.analyst_id.as_deref(), Some("anl_z_0001891"));
        assert_eq!(own.analyst_cardinality, Some(2));
        assert_eq!(own.analyst_credit_source.as_deref(), Some("section_coauthor"));
        assert_eq!(run("cited_source").analyst_id, None);
    }
}
