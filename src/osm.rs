//! Reads places from an OpenStreetMap .pbf file: points, outlines and multi-part shapes.

use crate::kinds::{Kinds, Sorted};
use crate::place::Place;
use crate::text::present;
use anyhow::Result;
use geo::{Centroid, Contains, Coord, InteriorPoint, LineString, Polygon};
use osmpbf::{Element, ElementReader, RelMemberType};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::Path;

type Tags = Vec<(String, String)>;

#[derive(Default)]
struct Found {
    nodes: Vec<(i64, f64, f64, Tags)>,
    ways: Vec<(i64, Tags, Vec<i64>)>,
    rels: Vec<(i64, Tags, Vec<i64>)>,
    way_refs: HashMap<i64, Vec<i64>>,
    coords: HashMap<i64, (f64, f64)>,
    skipped: u64,
    closed: u64,
}

impl Found {
    fn join(mut self, mut o: Self) -> Self {
        self.nodes.append(&mut o.nodes);
        self.ways.append(&mut o.ways);
        self.rels.append(&mut o.rels);
        // Move the smaller map into the larger one.
        if o.way_refs.len() > self.way_refs.len() {
            std::mem::swap(&mut self.way_refs, &mut o.way_refs);
        }
        self.way_refs.extend(o.way_refs);
        if o.coords.len() > self.coords.len() {
            std::mem::swap(&mut self.coords, &mut o.coords);
        }
        self.coords.extend(o.coords);
        self.skipped += o.skipped;
        self.closed += o.closed;
        self
    }
}

/// The tags, if this is a named place that is still in use.
fn wanted<'a>(tags: impl Iterator<Item = (&'a str, &'a str)>, kinds: &Kinds, f: &mut Found) -> Option<Tags> {
    let tags: Tags = tags.map(|(k, v)| (k.to_string(), v.to_string())).collect();
    let get = |key: &str| tags.iter().find(|(k, _)| k == key).map(|(_, v)| v.as_str());
    present(get("name").or(get("brand")))?;
    match kinds.osm(&tags) {
        Sorted::NotAPlace => return None,
        Sorted::Skip => {
            f.skipped += 1;
            return None;
        }
        Sorted::Kind(_) => {}
    }
    let gone = ["disused", "abandoned", "demolished"].iter().any(|k| get(k) == Some("yes"));
    if gone || matches!(get("opening_hours"), Some("closed" | "off")) {
        f.closed += 1;
        return None;
    }
    Some(tags)
}

fn point<'a>(
    id: i64,
    lon: f64,
    lat: f64,
    tags: impl Iterator<Item = (&'a str, &'a str)>,
    needed: &HashSet<i64>,
    kinds: &Kinds,
    f: &mut Found,
) {
    if needed.contains(&id) {
        f.coords.insert(id, (lon, lat));
    }
    if let Some(tags) = wanted(tags, kinds, f) {
        f.nodes.push((id, lon, lat, tags));
    }
}

fn place(id: String, lon: f64, lat: f64, tags: &Tags, kinds: &Kinds) -> Place {
    let get = |key: &str| present(tags.iter().find(|(k, _)| k == key).map(|(_, v)| v.as_str()));
    let list = |keys: &[&str]| -> Vec<String> {
        let mut out: Vec<String> = vec![];
        for v in keys.iter().filter_map(|k| get(k)) {
            for one in v.split(';').filter_map(|s| present(Some(s))) {
                if !out.contains(&one) {
                    out.push(one);
                }
            }
        }
        out
    };
    let Sorted::Kind(kind) = kinds.osm(tags) else { unreachable!("checked when it was read") };
    let name = get("name").or(get("brand")).unwrap_or_default();
    let mut other_names = list(&["brand", "alt_name", "official_name", "short_name", "name:en"]);
    other_names.retain(|n| *n != name);
    const MAIN: &[&str] = &[
        "amenity", "shop", "healthcare", "tourism", "leisure", "office", "craft", "club", "historic", "railway",
        "aeroway", "highway", "landuse", "man_made", "emergency", "military",
    ];
    Place {
        id,
        lon,
        lat,
        name,
        other_names,
        kind,
        raw_category: MAIN.iter().find_map(|k| get(k).map(|v| format!("{k}={v}"))),
        phones: list(&["phone", "contact:phone", "contact:mobile", "mobile"]),
        websites: list(&["website", "contact:website", "url"]),
        street: get("addr:street").or(get("addr:place")),
        house_number: get("addr:housenumber"),
        postcode: get("addr:postcode"),
        city: get("addr:city"),
        wikidata: get("wikidata").or(get("brand:wikidata")),
        brand: get("brand"),
        operator: get("operator"),
        opening_hours: get("opening_hours"),
        cuisine: get("cuisine"),
        wheelchair: get("wheelchair"),
        ..Default::default()
    }
}

/// The middle of a shape, moved inside it if the middle falls outside (an L-shaped building).
fn middle(ring: Vec<Coord>) -> Option<(f64, f64)> {
    if ring.len() >= 4 && ring.first() == ring.last() {
        let p = Polygon::new(LineString(ring), vec![]);
        let c = p.centroid()?;
        let c = if p.contains(&c) { c } else { p.interior_point().unwrap_or(c) };
        return Some((c.x(), c.y()));
    }
    LineString(ring).centroid().map(|c| (c.x(), c.y()))
}

/// Joins ways end to end into closed rings. None if a piece is missing.
fn rings(mut ways: Vec<Vec<i64>>) -> Option<Vec<Vec<i64>>> {
    let mut out = vec![];
    while let Some(mut ring) = ways.pop() {
        while ring.first() != ring.last() {
            let end = *ring.last()?;
            let i = ways.iter().position(|w| w.first() == Some(&end) || w.last() == Some(&end))?;
            let mut next = ways.swap_remove(i);
            if next.first() != Some(&end) {
                next.reverse();
            }
            ring.extend(&next[1..]);
        }
        out.push(ring);
    }
    Some(out)
}

pub fn read(path: &Path, kinds: &Kinds, report: &mut BTreeMap<String, u64>) -> Result<Vec<Place>> {
    let pass = |f: &(dyn Fn(Element, &mut Found) + Sync)| {
        ElementReader::from_path(path)?.par_map_reduce(
            |e| {
                let mut found = Found::default();
                f(e, &mut found);
                found
            },
            Found::default,
            Found::join,
        )
    };

    // 1. Multi-part shapes, so we know which outlines they need.
    let a = pass(&|e, f| {
        if let Element::Relation(r) = e {
            if !r.tags().any(|(k, v)| k == "type" && matches!(v, "multipolygon" | "boundary")) {
                return;
            }
            if let Some(tags) = wanted(r.tags(), kinds, f) {
                let outer = r
                    .members()
                    .filter(|m| m.member_type == RelMemberType::Way && m.role().is_ok_and(|r| r != "inner"))
                    .map(|m| m.member_id)
                    .collect();
                f.rels.push((r.id(), tags, outer));
            }
        }
    })?;
    let need_ways: HashSet<i64> = a.rels.iter().flat_map(|r| r.2.iter().copied()).collect();

    // 2. Outlines.
    let b = pass(&|e, f| {
        if let Element::Way(w) = e {
            if need_ways.contains(&w.id()) {
                f.way_refs.insert(w.id(), w.refs().collect());
            }
            if let Some(tags) = wanted(w.tags(), kinds, f) {
                f.ways.push((w.id(), tags, w.refs().collect()));
            }
        }
    })?;
    let mut need_nodes: HashSet<i64> = b.ways.iter().flat_map(|w| w.2.iter().copied()).collect();
    need_nodes.extend(b.way_refs.values().flatten());

    // 3. Points, and the corners of the outlines.
    let c = pass(&|e, f| match e {
        Element::Node(n) => point(n.id(), n.lon(), n.lat(), n.tags(), &need_nodes, kinds, f),
        Element::DenseNode(n) => point(n.id(), n.lon(), n.lat(), n.tags(), &need_nodes, kinds, f),
        _ => {}
    })?;

    let line = |refs: &[i64]| -> Option<Vec<Coord>> {
        refs.iter().map(|r| c.coords.get(r).map(|&(x, y)| Coord { x, y })).collect()
    };
    let mut out: Vec<Place> =
        c.nodes.iter().map(|(id, lon, lat, tags)| place(format!("node/{id}"), *lon, *lat, tags, kinds)).collect();
    let mut incomplete = 0;
    for (id, tags, refs) in &b.ways {
        match line(refs).and_then(middle) {
            Some((lon, lat)) => out.push(place(format!("way/{id}"), lon, lat, tags, kinds)),
            None => incomplete += 1,
        }
    }
    for (id, tags, members) in &a.rels {
        // The middle of its largest part.
        let spot = (|| {
            let ways: Option<Vec<_>> = members.iter().map(|w| b.way_refs.get(w).cloned()).collect();
            let all: Option<Vec<Vec<Coord>>> = rings(ways?)?.iter().map(|r| line(r)).collect();
            let size = |r: &Vec<Coord>| {
                r.windows(2).map(|w| w[0].x * w[1].y - w[1].x * w[0].y).sum::<f64>().abs()
            };
            middle(all?.into_iter().max_by(|a, b| size(a).total_cmp(&size(b)))?)
        })();
        match spot {
            Some((lon, lat)) => out.push(place(format!("relation/{id}"), lon, lat, tags, kinds)),
            None => incomplete += 1,
        }
    }
    out.sort_by(|a, b| a.id.cmp(&b.id));
    let mut note = |k: &str, v: u64| report.insert(format!("osm_{k}"), v);
    note("named_places_read", out.len() as u64);
    note("left_out_not_a_place_to_visit", a.skipped + b.skipped + c.skipped);
    note("left_out_marked_closed", a.closed + b.closed + c.closed);
    note("left_out_shape_incomplete", incomplete);
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn joins_pieces_into_rings() {
        let r = rings(vec![vec![1, 2, 3], vec![5, 4, 3], vec![5, 1]]).unwrap();
        assert_eq!(r.len(), 1);
        assert_eq!(r[0].first(), r[0].last());
        assert_eq!(r[0].len(), 6);
        assert!(rings(vec![vec![1, 2, 3]]).is_none(), "a gap");
    }

    #[test]
    fn middle_stays_inside() {
        let xy = [(0., 0.), (10., 0.), (10., 1.), (1., 1.), (1., 10.), (0., 10.), (0., 0.)];
        let ring: Vec<Coord> = xy.iter().map(|&(x, y)| Coord { x, y }).collect();
        let (x, y) = middle(ring.clone()).unwrap();
        assert!(Polygon::new(LineString(ring), vec![]).contains(&geo::point!(x: x, y: y)), "{x} {y}");
    }
}
