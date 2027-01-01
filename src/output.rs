//! Writes places.parquet (GeoParquet) and joins.parquet.

use crate::kinds::{KindId, Kinds};
use crate::matching::{Pair, Repeat};
use crate::place::Place;
use crate::text::{Country, clean_name, public_phone, safe_site, without_contact};
use anyhow::Result;
use arrow::array::{ArrayRef, BinaryArray, BooleanArray, Float32Array, Float64Array, RecordBatch, StringArray};
use parquet::arrow::ArrowWriter;
use parquet::basic::{Compression, ZstdLevel};
use parquet::file::metadata::KeyValue;
use parquet::file::properties::WriterProperties;
use std::collections::{HashMap, HashSet};
use std::fs::File;
use std::path::Path;
use std::sync::Arc;

/// A value and the source it came from.
type From = (Option<String>, Option<&'static str>);

pub struct Row {
    pub id: String,
    pub name: String,
    pub kind: KindId,
    pub lon: f64,
    pub lat: f64,
    pub sources: &'static str,
    pub osm_id: Option<String>,
    pub overture_id: Option<String>,
    pub joined_by: Option<&'static str>,
    pub phone: From,
    pub website: From,
    pub street: Option<String>,
    pub house_number: Option<String>,
    pub postcode: Option<String>,
    pub city: Option<String>,
    pub address_from: Option<&'static str>,
    pub wikidata: From,
    pub brand: Option<String>,
    pub operator: Option<String>,
    pub opening_hours: Option<String>,
    pub cuisine: Option<String>,
    pub wheelchair: Option<String>,
    pub overture_confidence: Option<f64>,
    pub overture_status: Option<String>,
    pub overture_datasets: Option<String>,
    pub repeat_of: Option<String>,
    pub osm_category: Option<String>,
    pub overture_category: Option<String>,
}

fn pick(a: Option<String>, b: Option<String>) -> From {
    match (a, b) {
        (Some(v), _) => (Some(v), Some("osm")),
        (None, Some(v)) => (Some(v), Some("overture")),
        _ => (None, None),
    }
}

#[derive(Default)]
struct Address {
    street: Option<String>,
    house_number: Option<String>,
    postcode: Option<String>,
    city: Option<String>,
}

/// OpenStreetMap is used first for every field. Overture fills the gaps. An address is never mixed from both.
pub fn merge(
    osm: Option<&Place>,
    ov: Option<&Place>,
    rule: Option<&'static str>,
    kinds: &Kinds,
    country: Country,
) -> Row {
    let base = osm.or(ov).expect("a row needs a source");
    // Phone numbers and email addresses turn up in every kind of text, so all of it is checked.
    let safe = |s: &Option<String>| without_contact(s.as_ref(), country);
    let name = |p: &Place| std::iter::once(&p.name).chain(&p.other_names).find_map(|n| clean_name(n, country));
    let brand = |p: &Place| p.brand.as_deref().and_then(|b| clean_name(b, country));
    let whole_address = |p: &Place| Address {
        street: safe(&p.street),
        house_number: safe(&p.house_number),
        postcode: safe(&p.postcode).filter(|s| !s.split(|c: char| !c.is_ascii_digit()).any(|n| n.len() >= 9)),
        city: safe(&p.city),
    };
    let (osm_address, ov_address) = (osm.map(whole_address), ov.map(whole_address));
    let has_address = |p: &Address| p.street.is_some() || p.postcode.is_some();
    let given = |p: &Place| p.street.is_some() || p.postcode.is_some();
    let (address, address_from) = match (osm_address.filter(has_address), ov_address.filter(has_address)) {
        (Some(p), _) => (p, Some("osm")),
        (None, Some(p)) => (p, Some("overture")),
        // All but the city had somebody's details in it.
        _ => match (osm.filter(|p| given(p)), ov.filter(|p| given(p))) {
            (Some(p), _) if safe(&p.city).is_some() => (whole_address(p), Some("osm")),
            (_, Some(p)) if safe(&p.city).is_some() => (whole_address(p), Some("overture")),
            _ => (Address::default(), None),
        },
    };
    // OpenStreetMap's kind, unless it only says "other" and Overture can be more exact.
    let vague = |k: KindId| k == 0 || kinds.names[k as usize].1.starts_with("other_");
    let kind = match (osm, ov) {
        (Some(a), Some(b)) if vague(a.kind) && !vague(b.kind) => b.kind,
        _ => base.kind,
    };
    let phone = |p: &Place| p.phones.iter().find_map(|s| public_phone(s, country));
    let site = |p: &Place| p.websites.iter().find_map(|s| safe_site(s, country));
    let sets = ov.map(|p| p.datasets.join(",")).filter(|s| !s.is_empty());
    Row {
        id: match osm {
            Some(p) => format!("osm:{}", p.id),
            None => format!("overture:{}", base.id),
        },
        // Empty if the name was only a phone number or an email address.
        name: osm.and_then(name).or_else(|| ov.and_then(name)).unwrap_or_default(),
        kind,
        lon: base.lon,
        lat: base.lat,
        sources: match (osm, ov) {
            (Some(_), Some(_)) => "both",
            (Some(_), None) => "osm",
            _ => "overture",
        },
        osm_id: osm.map(|p| p.id.clone()),
        overture_id: ov.map(|p| p.id.clone()),
        joined_by: rule,
        phone: pick(osm.and_then(phone), ov.and_then(phone)),
        website: pick(osm.and_then(site), ov.and_then(site)),
        street: address.street,
        house_number: address.house_number,
        postcode: address.postcode,
        city: address.city,
        address_from,
        wikidata: pick(osm.and_then(|p| p.wikidata.clone()), ov.and_then(|p| p.wikidata.clone())),
        brand: osm.and_then(brand).or_else(|| ov.and_then(brand)),
        // Useful for a cash machine or a school. For a small practice it's often a person's name.
        operator: osm
            .and_then(|p| safe(&p.operator))
            .filter(|s| !s.contains('@') && !OFTEN_AT_HOME.contains(&kinds.group(kind))),
        opening_hours: osm.and_then(|p| safe(&p.opening_hours)),
        cuisine: osm.and_then(|p| safe(&p.cuisine)),
        wheelchair: osm.and_then(|p| p.wheelchair.clone()),
        overture_confidence: ov.and_then(|p| p.confidence),
        overture_status: ov.and_then(|p| p.status.clone()),
        overture_datasets: sets,
        repeat_of: None,
        osm_category: osm.and_then(|p| safe(&p.raw_category)),
        overture_category: ov.and_then(|p| p.raw_category.clone()),
    }
}

pub fn rows(
    osm: &[Place],
    ov: &[Place],
    joins: &[Pair],
    repeats: &HashMap<usize, Repeat>,
    kinds: &Kinds,
    country: Country,
) -> (Vec<Row>, u64, u64) {
    let mut osm_left = vec![true; osm.len()];
    let mut personal: HashSet<String> = HashSet::new();
    let mut partner: HashMap<usize, usize> = HashMap::new();
    let mut out = Vec::with_capacity(osm.len() + ov.len());
    for j in joins {
        osm_left[j.osm] = false;
        partner.insert(j.overture, j.osm);
        out.push(merge(Some(&osm[j.osm]), Some(&ov[j.overture]), Some(j.rule.name()), kinds, country));
    }
    out.extend(osm.iter().zip(&osm_left).filter(|x| *x.1).map(|(p, _)| merge(Some(p), None, None, kinds, country)));
    for (i, p) in ov.iter().enumerate().filter(|(i, _)| !partner.contains_key(i)) {
        let mut r = merge(None, Some(p), None, kinds, country);
        if looks_personal(&r, kinds) {
            personal.insert(r.id);
            continue;
        }
        r.repeat_of = repeats.get(&i).map(|x| match x {
            Repeat::OfOsm(k) => format!("osm:{}", osm[*k].id),
            Repeat::OfOverture(k) => match partner.get(k) {
                Some(o) => format!("osm:{}", osm[*o].id),
                None => format!("overture:{}", ov[*k].id),
            },
        });
        out.push(r);
    }
    // Nothing but a phone number or an email address for a name.
    let mut nameless = 0;
    out.retain(|r| {
        let keep = !r.name.is_empty();
        if !keep {
            assert!(r.sources != "both", "{} is joined but has no name that can be published", r.id);
            nameless += 1;
            personal.insert(r.id.clone());
        }
        keep
    });
    // A repeat of something left out is no longer a repeat.
    for r in &mut out {
        if r.repeat_of.as_ref().is_some_and(|id| personal.contains(id)) {
            r.repeat_of = None;
        }
    }
    // Neighbours are kept together in the file, so reading one area is quick.
    out.sort_by_cached_key(|r| (curve(r.lon, r.lat), r.id.clone()));
    (out, personal.len() as u64 - nameless, nameless)
}

/// Kinds that one person often runs from home.
const OFTEN_AT_HOME: &[&str] = &["trades", "offices", "personal_care", "health", "industry_farming"];

/// Probably one person working from home: a trade, practice or office that only Overture lists, with no business phone
/// and no website. All that's left is a name and an address, which may be somebody's home. These are left out.
pub fn looks_personal(r: &Row, kinds: &Kinds) -> bool {
    r.sources == "overture"
        && OFTEN_AT_HOME.contains(&kinds.group(r.kind))
        && r.phone.0.is_none()
        && r.website.0.is_none()
}

/// Position along a Z-shaped curve that visits nearby places one after another.
fn curve(lon: f64, lat: f64) -> u64 {
    let spread = |v: f64| (0..32).fold(0u64, |a, b| a | (((v as u64) >> b) & 1) << (2 * b));
    spread((lon + 180.0) / 360.0 * 4_294_967_295.0) | spread((lat + 90.0) / 180.0 * 4_294_967_295.0) << 1
}

fn point(lon: f64, lat: f64) -> Vec<u8> {
    let mut b = vec![1, 1, 0, 0, 0];
    b.extend(lon.to_le_bytes());
    b.extend(lat.to_le_bytes());
    b
}

/// Rows written at a time. Each lot is one row group in the file.
const LOT: usize = 100_000;

fn save<T>(path: &Path, items: &[T], columns: impl Fn(&[T]) -> Vec<(&'static str, ArrayRef)>, geo: bool) -> Result<()> {
    let meta = geo.then(|| {
        let geo = r#"{"version":"1.1.0","primary_column":"geometry","columns":{"geometry":{"encoding":"WKB","geometry_types":["Point"]}}}"#;
        vec![KeyValue::new("geo".to_string(), geo.to_string())]
    });
    let props = WriterProperties::builder()
        .set_compression(Compression::ZSTD(ZstdLevel::try_new(9)?))
        .set_max_row_group_row_count(Some(LOT))
        .set_key_value_metadata(meta)
        .build();
    // The first lot sets the columns. Later ones may have gaps where it had none, so every column may have gaps.
    let batch =
        |lot: &[T]| RecordBatch::try_from_iter_with_nullable(columns(lot).into_iter().map(|(n, c)| (n, c, true)));
    let mut w = ArrowWriter::try_new(File::create(path)?, batch(&items[..0])?.schema(), Some(props))?;
    for lot in items.chunks(LOT) {
        w.write(&batch(lot)?)?;
    }
    w.close()?;
    Ok(())
}

pub fn write_places(path: &Path, all: &[Row], kinds: &Kinds) -> Result<()> {
    let columns = |rows: &[Row]| {
        macro_rules! text {
            ($f:expr) => {{
                let f: fn(&Row) -> Option<&str> = $f;
                Arc::new(rows.iter().map(f).collect::<StringArray>()) as ArrayRef
            }};
        }
        let name = |i: usize| {
            let c = rows.iter().map(|r| {
                let n = &kinds.names[r.kind as usize];
                Some(if i == 0 { n.0.as_str() } else { n.1.as_str() })
            });
            Arc::new(c.collect::<StringArray>()) as ArrayRef
        };
        let wkb: Vec<Vec<u8>> = rows.iter().map(|r| point(r.lon, r.lat)).collect();
        vec![
            ("id", text!(|r| Some(&r.id))),
            ("name", text!(|r| Some(&r.name))),
            ("group", name(0)),
            ("kind", name(1)),
            ("lon", Arc::new(rows.iter().map(|r| Some(r.lon)).collect::<Float64Array>())),
            ("lat", Arc::new(rows.iter().map(|r| Some(r.lat)).collect::<Float64Array>())),
            ("sources", text!(|r| Some(r.sources))),
            ("joined_by", text!(|r| r.joined_by)),
            ("possible_repeat_of", text!(|r| r.repeat_of.as_deref())),
            ("phone", text!(|r| r.phone.0.as_deref())),
            ("phone_from", text!(|r| r.phone.1)),
            ("website", text!(|r| r.website.0.as_deref())),
            ("website_from", text!(|r| r.website.1)),
            ("street", text!(|r| r.street.as_deref())),
            ("house_number", text!(|r| r.house_number.as_deref())),
            ("postcode", text!(|r| r.postcode.as_deref())),
            ("city", text!(|r| r.city.as_deref())),
            ("address_from", text!(|r| r.address_from)),
            ("opening_hours", text!(|r| r.opening_hours.as_deref())),
            ("cuisine", text!(|r| r.cuisine.as_deref())),
            ("wheelchair", text!(|r| r.wheelchair.as_deref())),
            ("brand", text!(|r| r.brand.as_deref())),
            ("operator", text!(|r| r.operator.as_deref())),
            ("wikidata", text!(|r| r.wikidata.0.as_deref())),
            ("wikidata_from", text!(|r| r.wikidata.1)),
            ("osm_id", text!(|r| r.osm_id.as_deref())),
            ("osm_category", text!(|r| r.osm_category.as_deref())),
            ("overture_id", text!(|r| r.overture_id.as_deref())),
            ("overture_category", text!(|r| r.overture_category.as_deref())),
            ("overture_confidence", Arc::new(rows.iter().map(|r| r.overture_confidence).collect::<Float64Array>())),
            ("overture_status", text!(|r| r.overture_status.as_deref())),
            ("overture_datasets", text!(|r| r.overture_datasets.as_deref())),
            ("geometry", Arc::new(wkb.iter().map(|b| Some(b.as_slice())).collect::<BinaryArray>())),
        ]
    };
    save(path, all, columns, true)
}

pub fn write_joins(
    path: &Path,
    joins: &[Pair],
    osm: &[Place],
    ov: &[Place],
    kinds: &Kinds,
    country: Country,
) -> Result<()> {
    let mut all: Vec<&Pair> = joins.iter().collect();
    all.sort_by(|a, b| osm[a.osm].id.cmp(&osm[b.osm].id));
    let kind = |k: KindId| Some(kinds.names[k as usize].1.as_str());
    let columns = |joins: &[&Pair]| {
        macro_rules! col {
            ($t:ty, $f:expr) => {
                Arc::new(joins.iter().map(|j| $f(*j)).collect::<$t>()) as ArrayRef
            };
        }
        vec![
            ("osm_id", col!(StringArray, |j: &Pair| Some(osm[j.osm].id.as_str()))),
            ("overture_id", col!(StringArray, |j: &Pair| Some(ov[j.overture].id.as_str()))),
            ("rule", col!(StringArray, |j: &Pair| Some(j.rule.name()))),
            ("metres", col!(Float32Array, |j: &Pair| Some(j.evidence.metres as f32))),
            ("names_alike", col!(Float32Array, |j: &Pair| Some(j.evidence.name.alike as f32))),
            ("name_inside", col!(Float32Array, |j: &Pair| Some(j.evidence.name.inside as f32))),
            ("same_phone", col!(BooleanArray, |j: &Pair| j.evidence.phone)),
            ("same_website", col!(BooleanArray, |j: &Pair| j.evidence.website)),
            ("same_address", col!(BooleanArray, |j: &Pair| j.evidence.address)),
            ("same_kind", col!(BooleanArray, |j: &Pair| Some(j.evidence.same_kind))),
            ("osm_name", col!(StringArray, |j: &Pair| clean_name(&osm[j.osm].name, country))),
            ("overture_name", col!(StringArray, |j: &Pair| clean_name(&ov[j.overture].name, country))),
            ("osm_kind", col!(StringArray, |j: &Pair| kind(osm[j.osm].kind))),
            ("overture_kind", col!(StringArray, |j: &Pair| kind(ov[j.overture].kind))),
        ]
    };
    save(path, &all, columns, false)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn one_person_at_home_is_left_out() {
        let k = Kinds::load().unwrap();
        let kind = |n: &str| k.names.iter().position(|x| x.1 == n).unwrap() as KindId;
        let gone = |n: &str, phone: &str, site: &str| {
            let p =
                Place { kind: kind(n), phones: vec![phone.into()], websites: vec![site.into()], ..Default::default() };
            looks_personal(&merge(None, Some(&p), None, &k, Country::Nl), &k)
        };
        assert!(gone("builder", "06 12345678", ""));
        assert!(gone("mental_health", "", ""));
        assert!(gone("hairdresser", "", "https://facebook.com/jan"));
        assert!(!gone("builder", "020 123 4567", ""));
        assert!(!gone("builder", "", "https://example.nl"));
        assert!(!gone("cafe", "06 12345678", ""));
    }

    #[test]
    fn gaps_are_filled_and_addresses_never_mixed() {
        // The old release lost Overture's details here, because blanks counted as filled in.
        let k = Kinds::load().unwrap();
        let osm =
            Place { id: "node/1".into(), name: "A".into(), postcode: Some("1000AA".into()), ..Default::default() };
        let ov = Place {
            id: "x".into(),
            name: "A bv".into(),
            phones: vec!["06 12345678".into(), "020 123 4567".into()],
            websites: vec!["a.nl".into()],
            street: Some("Dam 1".into()),
            ..Default::default()
        };
        let r = merge(Some(&osm), Some(&ov), Some("phone"), &k, Country::Nl);
        assert_eq!(r.phone, (Some("+31201234567".into()), Some("overture")));
        assert_eq!(r.website, (Some("https://a.nl".into()), Some("overture")));
        assert_eq!((r.street, r.postcode, r.address_from), (None, Some("1000AA".into()), Some("osm")));
        assert_eq!((r.id.as_str(), r.name.as_str()), ("osm:node/1", "A"));
    }
}
