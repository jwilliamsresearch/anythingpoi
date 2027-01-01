//! Reads categories.txt and sorts places from either source into one kind.

use anyhow::{Context, Result, bail};
use std::collections::HashMap;

const TEXT: &str = include_str!("../categories.txt");

pub type KindId = u16;
pub const UNSORTED: KindId = 0;

pub struct Kinds {
    /// (group, kind). Entry 0 is unsorted.
    pub names: Vec<(String, String)>,
    /// (group, what you go there for)
    pub groups: Vec<(String, String)>,
    exact: HashMap<String, HashMap<String, KindId>>,
    any: Vec<(String, KindId)>,
    overture: HashMap<String, KindId>,
}

pub enum Sorted {
    Kind(KindId),
    /// Carries a tag we list but don't count as a place, such as a bench.
    Skip,
    /// No tag that makes it a place, such as a street.
    NotAPlace,
}

impl Kinds {
    pub fn load() -> Result<Self> {
        let mut k = Kinds {
            names: vec![("unsorted".into(), "unsorted".into())],
            groups: vec![],
            exact: HashMap::new(),
            any: vec![],
            overture: HashMap::new(),
        };
        let mut group = String::new();
        for (n, line) in TEXT.lines().enumerate() {
            let line = line.trim();
            if line.is_empty() || line.starts_with('#') {
                continue;
            }
            if let Some(g) = line.strip_prefix('[') {
                let (name, purpose) = g.split_once("] ").context("a group needs a purpose")?;
                group = name.to_string();
                k.groups.push((group.clone(), purpose.to_string()));
                continue;
            }
            let parts: Vec<&str> = line.split('|').map(str::trim).collect();
            let [name, osm, overture] = parts[..] else {
                bail!("categories.txt line {}: expected three parts", n + 1)
            };
            let id = k.names.len() as KindId;
            if k.names.iter().any(|(_, other)| other == name) {
                bail!("categories.txt line {}: {name} is listed twice", n + 1);
            }
            k.names.push((group.clone(), name.to_string()));
            for tag in osm.split_whitespace() {
                let (key, value) = tag.split_once('=').with_context(|| format!("bad tag {tag}"))?;
                if value == "*" {
                    k.any.push((key.into(), id));
                } else if k.exact.entry(key.into()).or_default().insert(value.into(), id).is_some() {
                    bail!("categories.txt line {}: {tag} is listed twice", n + 1);
                }
            }
            for c in overture.split_whitespace() {
                if k.overture.insert(c.into(), id).is_some() {
                    bail!("categories.txt line {}: {c} is listed twice", n + 1);
                }
            }
        }
        // A key that only has exact values (amenity, tourism) still marks a place: it goes to unsorted.
        for key in ["amenity", "tourism", "leisure"] {
            k.any.push((key.into(), UNSORTED));
        }
        Ok(k)
    }

    pub fn group(&self, id: KindId) -> &str {
        &self.names[id as usize].0
    }

    pub fn osm(&self, tags: &[(String, String)]) -> Sorted {
        let hit = tags
            .iter()
            .filter_map(|(key, value)| {
                let values = self.exact.get(key)?;
                value.split(';').filter_map(|v| values.get(v.trim())).min()
            })
            .min()
            .copied();
        let hit = hit.or_else(|| {
            let found = |key: &str| tags.iter().any(|(k, v)| k == key && v != "no");
            self.any.iter().find(|(key, _)| found(key)).map(|(_, id)| *id)
        });
        match hit {
            None => Sorted::NotAPlace,
            Some(id) if self.group(id) == "skip" => Sorted::Skip,
            Some(id) => Sorted::Kind(id),
        }
    }

    /// `path` runs from the broadest Overture category to the most specific.
    pub fn overture(&self, path: &[String]) -> KindId {
        path.iter().rev().find_map(|c| self.overture.get(c)).copied().unwrap_or(UNSORTED)
    }

    /// Categories we list that the source never uses: a spelling mistake, or something they renamed.
    pub fn overture_unknown(&self, seen: &std::collections::HashSet<String>) -> Vec<String> {
        let mut out: Vec<String> = self.overture.keys().filter(|c| !seen.contains(*c)).cloned().collect();
        out.sort();
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn osm(list: &[(&str, &str)]) -> String {
        let k = Kinds::load().unwrap();
        let tags: Vec<_> = list.iter().map(|(a, b)| (a.to_string(), b.to_string())).collect();
        match k.osm(&tags) {
            Sorted::Kind(id) => k.names[id as usize].1.clone(),
            Sorted::Skip => "SKIP".into(),
            Sorted::NotAPlace => "NONE".into(),
        }
    }

    #[test]
    fn every_kind_follows_the_rules() {
        let k = Kinds::load().unwrap();
        for (i, (group, name)) in k.names.iter().enumerate().skip(1).filter(|(_, n)| n.0 != "skip") {
            let id = i as KindId;
            let osm = k.any.iter().any(|a| a.1 == id) || k.exact.values().any(|v| v.values().any(|x| *x == id));
            let overture = k.overture.values().any(|x| *x == id);
            assert!(name.starts_with("other_") || (osm && overture), "rule 3: {group}/{name} is in one source only");
        }
        for (group, _) in k.groups.iter().filter(|g| g.0 != "skip") {
            let others = k.names.iter().filter(|(g, n)| g == group && n.starts_with("other_")).count();
            assert_eq!(others, 1, "rule 4: {group}");
        }
    }

    #[test]
    fn sorts_osm() {
        assert_eq!(osm(&[("amenity", "cafe")]), "cafe");
        assert_eq!(osm(&[("shop", "unheard_of")]), "other_shop");
        assert_eq!(osm(&[("amenity", "unheard_of")]), "unsorted");
        assert_eq!(osm(&[("highway", "residential")]), "NONE");
        assert_eq!(osm(&[("shop", "vacant")]), "SKIP");
        assert_eq!(osm(&[("historic", "castle"), ("tourism", "museum")]), "museum");
        assert_eq!(osm(&[("shop", "bakery;butcher")]), "bakery");
    }

    #[test]
    fn sorts_overture_by_the_most_specific_match() {
        let k = Kinds::load().unwrap();
        let name = |p: &[&str]| {
            let p: Vec<String> = p.iter().map(|s| s.to_string()).collect();
            k.names[k.overture(&p) as usize].1.clone()
        };
        assert_eq!(name(&["food_and_drink", "restaurant", "pizza_restaurant"]), "restaurant");
        assert_eq!(name(&["food_and_drink", "restaurant", "burger_restaurant"]), "fast_food");
        assert_eq!(name(&["brand_new"]), "unsorted");
        assert_eq!(name(&[]), "unsorted");
    }
}
