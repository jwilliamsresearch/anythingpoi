//! Decides which OpenStreetMap and Overture records are the same place, and says why.

use crate::kinds::Kinds;
use crate::place::{Keys, Place};
use crate::text::{NameMatch, Rarity, compare_names};
use rayon::prelude::*;
use std::collections::{HashMap, HashSet};

/// No pair further apart than this is looked at.
pub const FAR_M: f64 = 150.0;
pub const SAME_NAME_M: f64 = 100.0;
pub const SIMILAR_NAME_M: f64 = 50.0;
/// A website host used by more places than this belongs to a chain or a platform, not to one place.
const SHARED_HOST: u32 = 3;
/// A shared word this rare is used by about 1 name in 150.
const RARE: f64 = 5.0;

#[derive(Clone, Copy, PartialEq, Eq, Debug, PartialOrd, Ord, Hash)]
pub enum Rule {
    Phone,
    Website,
    Address,
    SameName,
    SimilarName,
}

impl Rule {
    pub fn name(self) -> &'static str {
        match self {
            Rule::Phone => "phone",
            Rule::Website => "website",
            Rule::Address => "address",
            Rule::SameName => "same_name",
            Rule::SimilarName => "similar_name",
        }
    }
}

/// Everything known about one possible pair.
#[derive(Clone, Copy, Debug, Default)]
pub struct Evidence {
    pub metres: f64,
    pub name: NameMatch,
    pub identical_name: bool,
    /// Some(true) the same, Some(false) different, None if either side has none.
    pub phone: Option<bool>,
    pub website: Option<bool>,
    pub address: Option<bool>,
    pub same_kind: bool,
    pub same_group: bool,
    /// Either one is a stop, a car park or the like, which is often named after the building beside it.
    pub named_after: bool,
}

/// Kinds that come in groups sharing one name, and that borrow the names of their neighbours.
const BORROWS_NAMES: &[&str] = &["local_transport_stop", "ev_charging", "parking", "cash_machine", "post"];

/// The rules, in order. The first that holds is the reason recorded.
pub fn decide(e: &Evidence) -> Option<Rule> {
    let n = &e.name;
    if e.metres > FAR_M {
        return None;
    }
    let related = n.alike >= 0.5 || n.inside >= 0.6;
    if e.phone == Some(true) && (related || n.shared >= RARE) {
        return Some(Rule::Phone);
    }
    if e.website == Some(true) && related {
        return Some(Rule::Website);
    }
    if e.address == Some(true) && (n.alike >= 0.7 || n.inside >= 0.8) {
        return Some(Rule::Address);
    }
    // From here the name carries it, so a clear disagreement on everything else stops the join.
    let disagree = e.phone == Some(false) && e.address == Some(false);
    if disagree {
        return None;
    }
    if e.named_after && !e.same_group {
        return None;
    }
    if e.identical_name && e.metres <= SAME_NAME_M && (e.same_group || n.shared >= RARE) {
        return Some(Rule::SameName);
    }
    let similar = n.alike >= 0.8 || (n.inside >= 0.9 && n.shared >= RARE);
    // Names that are only similar need the rest not to argue.
    let against = [e.phone, e.website, e.address].iter().filter(|x| **x == Some(false)).count();
    (similar && against < 2 && e.same_group && e.metres <= SIMILAR_NAME_M).then_some(Rule::SimilarName)
}

/// Used only to choose between several possible partners.
fn strength(e: &Evidence) -> f64 {
    let yes = |o: Option<bool>, w: f64| if o == Some(true) { w } else { 0.0 };
    yes(e.phone, 3.0) + yes(e.website, 2.0) + yes(e.address, 2.0) + 3.0 * e.name.alike + e.name.inside
        + if e.same_kind { 1.0 } else if e.same_group { 0.5 } else { 0.0 }
        - e.metres / 50.0
}

pub fn metres(a: (f64, f64), b: (f64, f64)) -> f64 {
    let (la, lb) = (a.1.to_radians(), b.1.to_radians());
    let h = ((lb - la) / 2.0).sin().powi(2) + la.cos() * lb.cos() * ((b.0 - a.0).to_radians() / 2.0).sin().powi(2);
    2.0 * 6_371_008.8 * h.sqrt().min(1.0).asin()
}

/// Finds everything within FAR_M without comparing every place with every other.
struct Grid {
    dx: f64,
    dy: f64,
    cells: HashMap<(i32, i32), Vec<u32>>,
}

impl Grid {
    fn new(places: &[Place], max_lat: f64) -> Self {
        // One degree of latitude is at least 110.5 km. Cells are never smaller than FAR_M, at any latitude present.
        let dy = FAR_M / 110_500.0;
        let dx = FAR_M / (110_500.0 * max_lat.min(89.0).to_radians().cos());
        let mut g = Grid { dx, dy, cells: HashMap::new() };
        for (i, p) in places.iter().enumerate() {
            g.cells.entry(g.cell(p)).or_default().push(i as u32);
        }
        g
    }

    fn cell(&self, p: &Place) -> (i32, i32) {
        ((p.lon / self.dx).floor() as i32, (p.lat / self.dy).floor() as i32)
    }

    fn near(&self, p: &Place) -> impl Iterator<Item = usize> + '_ {
        let (x, y) = self.cell(p);
        (-1..=1)
            .flat_map(move |i| (-1..=1).map(move |j| (x + i, y + j)))
            .filter_map(|c| self.cells.get(&c))
            .flatten()
            .map(|i| *i as usize)
    }
}

pub struct Pair {
    pub osm: usize,
    pub overture: usize,
    pub rule: Rule,
    pub evidence: Evidence,
}

pub struct Matcher<'a> {
    pub kinds: &'a Kinds,
    pub rarity: Rarity,
    shared_hosts: HashSet<String>,
    /// Evidence to hide, so the rules can be tested against it.
    pub hide_phone: bool,
}

impl<'a> Matcher<'a> {
    pub fn new(kinds: &'a Kinds, osm: &[Keys], overture: &[Keys]) -> Self {
        let mut shared_hosts = HashSet::new();
        for side in [osm, overture] {
            let mut count: HashMap<&str, u32> = HashMap::new();
            for k in side {
                let hosts: HashSet<&str> = k.sites.iter().map(|s| s.0.as_str()).collect();
                hosts.into_iter().for_each(|h| *count.entry(h).or_default() += 1);
            }
            shared_hosts.extend(count.into_iter().filter(|c| c.1 > SHARED_HOST).map(|c| c.0.to_string()));
        }
        let rarity = Rarity::new(osm.iter().chain(overture).map(|k| &k.names[0]));
        Matcher { kinds, rarity, shared_hosts, hide_phone: false }
    }

    fn borrows(&self, p: &Place) -> bool {
        BORROWS_NAMES.contains(&self.kinds.names[p.kind as usize].1.as_str())
    }

    pub fn evidence(&self, a: (&Place, &Keys), b: (&Place, &Keys)) -> Evidence {
        let m = metres((a.0.lon, a.0.lat), (b.0.lon, b.0.lat));
        if m > FAR_M {
            return Evidence { metres: m, ..Default::default() };
        }
        let both = |x: bool, y: bool| !x && !y;
        let phone = (!self.hide_phone && both(a.1.phones.is_empty(), b.1.phones.is_empty()))
            .then(|| a.1.phones.iter().any(|p| b.1.phones.contains(p)));
        let website = both(a.1.sites.is_empty(), b.1.sites.is_empty()).then(|| {
            a.1.sites.iter().any(|(host, full)| {
                b.1.sites.iter().any(|(h, f)| {
                    if self.shared_hosts.contains(host) { full == f && full != host } else { host == h }
                })
            })
        });
        let address = a.1.address.as_ref().zip(b.1.address.as_ref()).map(|(x, y)| x == y);
        let identical_name = a.1.names[0] == b.1.names[0];
        // With nothing else in common, only an identical name can join a pair this far apart. Skip the slow part.
        let strong = [phone, website, address].contains(&Some(true));
        if !strong && !identical_name && m > SIMILAR_NAME_M {
            return Evidence { metres: m, ..Default::default() };
        }
        let mut name = NameMatch::default();
        for x in &a.1.names {
            for y in &b.1.names {
                let n = compare_names(x, y, &self.rarity);
                if (n.alike, n.inside) > (name.alike, name.inside) {
                    name = n;
                }
            }
        }
        Evidence {
            metres: m,
            name,
            identical_name,
            phone,
            website,
            address,
            same_kind: a.0.kind == b.0.kind && a.0.kind != 0,
            named_after: self.borrows(a.0) || self.borrows(b.0),
            same_group: self.kinds.group(a.0.kind) == self.kinds.group(b.0.kind) && a.0.kind != 0,
        }
    }

    /// Every pair that passes a rule, strongest first. Ties are settled by id, so the order never varies.
    fn possible(&self, a: (&[Place], &[Keys]), b: (&[Place], &[Keys]), max_lat: f64) -> Vec<Pair> {
        let grid = Grid::new(b.0, max_lat);
        let mut pairs: Vec<Pair> = (0..a.0.len())
            .into_par_iter()
            .flat_map_iter(|i| {
                let near: Vec<usize> = grid.near(&a.0[i]).collect();
                near.into_iter().filter_map(move |j| {
                    let e = self.evidence((&a.0[i], &a.1[i]), (&b.0[j], &b.1[j]));
                    decide(&e).map(|rule| Pair { osm: i, overture: j, rule, evidence: e })
                })
            })
            .collect();
        pairs.par_sort_by(|p, q| {
            strength(&q.evidence)
                .total_cmp(&strength(&p.evidence))
                .then_with(|| a.0[p.osm].id.cmp(&a.0[q.osm].id))
                .then_with(|| b.0[p.overture].id.cmp(&b.0[q.overture].id))
        });
        pairs
    }

    /// Each record joins at most one from the other source. Returns the joins, and the pairs that lost out.
    pub fn join(
        &self,
        osm: (&[Place], &[Keys]),
        ov: (&[Place], &[Keys]),
    ) -> (Vec<Pair>, Vec<Pair>) {
        let max_lat = osm.0.iter().chain(ov.0).map(|p| p.lat.abs()).fold(0.0, f64::max);
        let pairs = self.possible(osm, ov, max_lat);
        let (mut used_osm, mut used_ov) = (vec![false; osm.0.len()], vec![false; ov.0.len()]);
        let (mut joins, mut spare) = (vec![], vec![]);
        for p in pairs {
            if !used_osm[p.osm] && !used_ov[p.overture] {
                used_osm[p.osm] = true;
                used_ov[p.overture] = true;
                joins.push(p);
            } else {
                spare.push(p);
            }
        }
        (joins, spare)
    }

    /// For Overture records that weren't joined: the place each one seems to repeat. They are kept, and marked.
    pub fn repeats(&self, ov: (&[Place], &[Keys]), joins: &[Pair], spare: &[Pair]) -> HashMap<usize, Repeat> {
        let max_lat = ov.0.iter().map(|p| p.lat.abs()).fold(0.0, f64::max);
        let mut used_ov = vec![false; ov.0.len()];
        joins.iter().for_each(|j| used_ov[j.overture] = true);
        let alone = |p: &Place| !self.borrows(p);
        let mut repeats = HashMap::new();
        for p in spare {
            if !used_ov[p.overture] && alone(&ov.0[p.overture]) {
                repeats.entry(p.overture).or_insert(Repeat::OfOsm(p.osm));
            }
        }
        for p in self.possible(ov, ov, max_lat) {
            let (i, j) = (p.osm, p.overture);
            let close = p.evidence.metres <= SIMILAR_NAME_M && p.rule != Rule::SimilarName;
            if i >= j || !close || !alone(&ov.0[i]) || !alone(&ov.0[j]) {
                continue;
            }
            // Keep the joined one, then the one Overture is surer of, then the first by id.
            let rank = |x: usize| (used_ov[x], ov.0[x].confidence.unwrap_or(0.0));
            let (keep, extra) = if rank(j) > rank(i) { (j, i) } else { (i, j) };
            if !used_ov[extra] && !repeats.contains_key(&keep) {
                repeats.entry(extra).or_insert(Repeat::OfOverture(keep));
            }
        }
        // A kept record may have been marked later in the loop. Follow it to the end so none point at a repeat.
        let ends: HashMap<usize, Repeat> = repeats
            .keys()
            .map(|&k| {
                let mut at = repeats[&k];
                while let Repeat::OfOverture(next) = at {
                    match repeats.get(&next) {
                        Some(&r) => at = r,
                        None => break,
                    }
                }
                (k, at)
            })
            .collect();
        ends
    }
}

/// Overture's BrightQuery records come from company registers. On their own they show that a business is registered at
/// an address, which is often somebody's home, and not that there is a place to go to. They stay only if another
/// source has the place too.
pub fn register_only(p: &Place) -> bool {
    p.datasets == ["BrightQuery"]
}

#[derive(Clone, Copy, Debug)]
pub enum Repeat {
    OfOsm(usize),
    OfOverture(usize),
}

#[cfg(test)]
mod tests {
    use super::*;

    fn place(id: &str, name: &str, kind: &str, lat: f64, phone: &str, kinds: &Kinds) -> Place {
        Place {
            id: id.into(),
            name: name.into(),
            lon: 4.9,
            lat,
            kind: kinds.names.iter().position(|k| k.1 == kind).unwrap() as u16,
            phones: if phone.is_empty() { vec![] } else { vec![phone.into()] },
            ..Default::default()
        }
    }

    fn joined(osm: Vec<Place>, ov: Vec<Place>, kinds: &Kinds) -> Vec<(String, String, Rule)> {
        // Background names, so that common words count as common.
        let filler: Vec<Keys> = (0..2000)
            .map(|i| Keys::new(&place("x", &format!("Restaurant Nr{i}q"), "restaurant", 0.0, "", kinds)))
            .collect();
        let ko: Vec<Keys> = osm.iter().map(Keys::new).collect();
        let kv: Vec<Keys> = ov.iter().map(Keys::new).collect();
        let mut m = Matcher::new(kinds, &ko, &kv);
        m.rarity = Rarity::new(filler.iter().chain(&ko).chain(&kv).map(|k| &k.names[0]));
        let (j, _) = m.join((&osm, &ko), (&ov, &kv));
        j.iter().map(|p| (osm[p.osm].id.clone(), ov[p.overture].id.clone(), p.rule)).collect()
    }

    const M10: f64 = 10.0 / 111_195.0;

    #[test]
    fn same_place_with_different_kinds_is_joined() {
        // The old release kept these apart.
        let k = Kinds::load().unwrap();
        let j = joined(
            vec![place("a", "Subway", "fast_food", 52.0, "", &k)],
            vec![place("b", "Subway", "restaurant", 52.0 + M10, "", &k)],
            &k,
        );
        assert_eq!(j, [("a".into(), "b".into(), Rule::SameName)]);
    }

    #[test]
    fn neighbours_sharing_a_common_word_stay_apart() {
        let k = Kinds::load().unwrap();
        let j = joined(
            vec![place("a", "Restaurant Vermeer", "restaurant", 52.0, "", &k)],
            vec![place("b", "Restaurant Hals", "restaurant", 52.0 + M10, "", &k)],
            &k,
        );
        assert!(j.is_empty(), "{j:?}");
    }

    #[test]
    fn a_shared_phone_is_not_enough_without_a_related_name() {
        let k = Kinds::load().unwrap();
        let a = || vec![place("a", "Bakker Jansen", "bakery", 52.0, "020 123 4567", &k)];
        let b = |name| vec![place("b", name, "other_shop", 52.0 + M10, "+31201234567", &k)];
        assert!(joined(a(), b("Zonnestudio Ibiza"), &k).is_empty());
        assert_eq!(joined(a(), b("Jansen Brood en Banket"), &k)[0].2, Rule::Phone);
    }

    #[test]
    fn a_bus_stop_is_not_the_building_it_is_named_after() {
        // Found by reading a sample of real joins.
        let k = Kinds::load().unwrap();
        let j = joined(
            vec![place("a", "Open Ramen", "local_transport_stop", 52.0, "", &k)],
            vec![place("b", "Open Ramen", "care_home", 52.0 + M10, "", &k)],
            &k,
        );
        assert!(j.is_empty(), "{j:?}");
    }

    #[test]
    fn similar_names_are_not_joined_when_two_details_disagree() {
        let name = NameMatch { alike: 0.85, inside: 1.0, shared: 9.0 };
        let e = Evidence { metres: 5.0, name, same_group: true, ..Default::default() };
        assert_eq!(decide(&e), Some(Rule::SimilarName));
        assert_eq!(decide(&Evidence { website: Some(false), address: Some(false), ..e }), None);
    }

    #[test]
    fn distance_limits_hold() {
        let k = Kinds::load().unwrap();
        for (far, n) in [(9.0, 1), (11.0, 0)] {
            let j = joined(
                vec![place("a", "Vermeer", "cafe", 52.0, "", &k)],
                vec![place("b", "Vermeer", "cafe", 52.0 + far * M10, "", &k)],
                &k,
            );
            assert_eq!(j.len(), n, "{far}");
        }
    }

    #[test]
    fn each_record_joins_once_and_the_best_wins() {
        let k = Kinds::load().unwrap();
        let j = joined(
            vec![place("a", "Vermeer", "cafe", 52.0, "", &k)],
            vec![place("far", "Vermeer", "cafe", 52.0 + 5.0 * M10, "", &k), place("near", "Vermeer", "cafe", 52.0, "", &k)],
            &k,
        );
        assert_eq!(j, [("a".into(), "near".into(), Rule::SameName)]);
    }

    #[test]
    fn grid_misses_nothing() {
        let k = Kinds::load().unwrap();
        for lat in [0.0, 52.0, -43.0, 70.0] {
            let far = FAR_M - 1.0;
            let east = far / (111_195.0 * f64::to_radians(lat).cos());
            let a = place("a", "x", "cafe", lat, "", &k);
            for (dx, dy) in [(east, 0.0), (-east, 0.0), (0.0, far / 111_195.0), (0.0, -far / 111_195.0)] {
                let mut b = place("b", "x", "cafe", lat + dy, "", &k);
                b.lon += dx;
                let g = Grid::new(std::slice::from_ref(&b), lat.abs() + 0.01);
                assert_eq!(g.near(&a).count(), 1, "{lat} {dx} {dy}");
            }
        }
    }
}
