use std::collections::{BTreeMap, HashMap, HashSet};
use std::sync::OnceLock;

use anyhow::{Context, Result};
use regex::Regex;
use serde::Deserialize;

const EMBEDDED_CATALOG_JSON: &str =
    include_str!("../../../config/cn_futures_product_catalog.json");

#[derive(Debug, Clone, Deserialize)]
pub struct ProductMeta {
    pub code: String,
    pub name: String,
    pub sector: String,
    pub exchange: Option<String>,
}

impl ProductMeta {
    pub fn is_fallback_bucket(&self) -> bool {
        self.code == "_macro_or_sector" || self.code == "_other"
    }
}

#[derive(Debug, Deserialize)]
struct RawCatalogJson {
    products: Vec<ProductMeta>,
    synonyms: HashMap<String, String>,
    symbol_to_product: HashMap<String, String>,
    compound_product_splits: HashMap<String, Vec<String>>,
    intermediate_to_parent: HashMap<String, String>,
    macro_baskets: Vec<String>,
    copper_context_nodes: Vec<String>,
    delimiter_split_pattern: String,
}

#[derive(Debug)]
pub struct ProductCatalog {
    pub products_by_name: HashMap<String, ProductMeta>,
    pub products_list: Vec<ProductMeta>,
    /// Lowercase synonym key -> canonical product name (or compound key like `焦煤/焦炭`).
    pub synonyms_lower: HashMap<String, String>,
    /// Lowercase exchange symbol prefix (e.g. `rb`, `cu`) -> canonical product name.
    pub symbol_to_product: HashMap<String, String>,
    pub compound_product_splits: HashMap<String, Vec<String>>,
    pub intermediate_to_parent: HashMap<String, String>,
    pub macro_baskets: HashSet<String>,
    pub copper_context_nodes: HashSet<String>,
    pub delimiter_split_re: Regex,
    pub contract_symbol_re: Regex,
}

static GLOBAL_CATALOG: OnceLock<ProductCatalog> = OnceLock::new();

impl ProductCatalog {
    pub fn global() -> &'static Self {
        GLOBAL_CATALOG.get_or_init(|| {
            Self::from_embedded().expect("embedded cn_futures_product_catalog.json must be valid")
        })
    }

    pub fn from_embedded() -> Result<Self> {
        Self::from_json_str(EMBEDDED_CATALOG_JSON)
    }

    pub fn from_json_str(raw: &str) -> Result<Self> {
        let parsed: RawCatalogJson = serde_json::from_str(raw)
            .context("failed to parse cn_futures_product_catalog.json")?;

        let mut products_by_name = HashMap::with_capacity(parsed.products.len());
        for p in &parsed.products {
            products_by_name.insert(p.name.clone(), p.clone());
        }

        let mut synonyms_lower = HashMap::with_capacity(parsed.synonyms.len());
        for (k, v) in parsed.synonyms {
            synonyms_lower.insert(k.to_lowercase(), v);
        }

        let mut symbol_to_product = HashMap::with_capacity(parsed.symbol_to_product.len());
        for (k, v) in parsed.symbol_to_product {
            symbol_to_product.insert(k.to_lowercase(), v);
        }

        let macro_baskets: HashSet<String> = parsed.macro_baskets.into_iter().collect();
        let copper_context_nodes: HashSet<String> =
            parsed.copper_context_nodes.into_iter().collect();

        let delimiter_split_re = Regex::new(&parsed.delimiter_split_pattern)
            .with_context(|| format!("invalid delimiter_split_pattern: {}", parsed.delimiter_split_pattern))?;
        let contract_symbol_re = Regex::new(r"^([A-Za-z]{1,3})(?:\d{2,4})?$")
            .expect("static contract symbol regex must compile");

        Ok(Self {
            products_by_name,
            products_list: parsed.products,
            synonyms_lower,
            symbol_to_product,
            compound_product_splits: parsed.compound_product_splits,
            intermediate_to_parent: parsed.intermediate_to_parent,
            macro_baskets,
            copper_context_nodes,
            delimiter_split_re,
            contract_symbol_re,
        })
    }

    pub fn get_product(&self, canonical_name: &str) -> Option<&ProductMeta> {
        self.products_by_name.get(canonical_name)
    }

    pub fn all_products_sorted(&self) -> Vec<ProductMeta> {
        let mut by_code: BTreeMap<String, ProductMeta> = BTreeMap::new();
        for p in &self.products_list {
            by_code.insert(p.code.clone(), p.clone());
        }
        by_code.into_values().collect()
    }

    pub fn lookup_intermediate(&self, raw: &str) -> Option<(&str, &str)> {
        let key = if raw.eq_ignore_ascii_case("px") {
            "PX"
        } else {
            raw
        };
        self.intermediate_to_parent
            .get_key_value(key)
            .map(|(k, v)| (k.as_str(), v.as_str()))
    }

    pub fn is_intermediate_node(&self, node: &str) -> bool {
        let key = if node.eq_ignore_ascii_case("px") {
            "PX"
        } else {
            node
        };
        self.intermediate_to_parent.contains_key(key)
    }

    pub fn lookup_symbol(&self, raw: &str) -> Option<&str> {
        let caps = self.contract_symbol_re.captures(raw.trim())?;
        let prefix = caps.get(1)?.as_str().to_lowercase();
        self.symbol_to_product.get(&prefix).map(String::as_str)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn embedded_catalog_loads_all_83_products_and_aliases() {
        let cat = ProductCatalog::global();
        assert_eq!(cat.products_list.len(), 83);
        assert!(cat.synonyms_lower.len() >= 123);
        assert_eq!(cat.get_product("螺纹钢").unwrap().code, "rb");
        assert_eq!(cat.get_product("宏观或板块").unwrap().code, "_macro_or_sector");
        assert_eq!(cat.get_product("其他").unwrap().code, "_other");
        assert!(cat.get_product("宏观或板块").unwrap().is_fallback_bucket());
        assert!(!cat.get_product("螺纹钢").unwrap().is_fallback_bucket());
        assert_eq!(cat.lookup_symbol("rb2701"), Some("螺纹钢"));
        assert_eq!(cat.lookup_symbol("AO"), Some("氧化铝"));
    }
}
