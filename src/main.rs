//! AnythingPOI: joins OpenStreetMap and Overture Maps places, and records why each pair was joined.

mod border;
mod kinds;
mod matching;
mod osm;
mod output;
mod overture;
mod place;
mod text;

use anyhow::{Context, Result, bail};
use kinds::Kinds;
use matching::{Matcher, Pair};
use place::{Keys, Place};
use rayon::prelude::*;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs::File;
use std::path::{Path, PathBuf};
use std::time::Instant;

const USAGE: &str = "usage:
  anythingpoi build COUNTRY OSM.pbf OVERTURE.parquet BORDER.parquet OUT_DIR
  anythingpoi test  COUNTRY OSM.pbf OVERTURE.parquet BORDER.parquet OUT_DIR   (how often is it right?)";

fn sha256(path: &Path) -> Result<String> {
    let mut h = Sha256::new();
    std::io::copy(&mut File::open(path).with_context(|| format!("opening {}", path.display()))?, &mut h)?;
    Ok(h.finalize().iter().map(|b| format!("{b:02x}")).collect())
}

fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let [mode, country, osm, ov, border, out] = &args[..] else { bail!(USAGE) };
    let [osm, ov, border, out] = [osm, ov, border, out].map(PathBuf::from);
    let country = text::Country::from_code(country).context("COUNTRY is one of AU CA DE GB NL TR")?;
    std::fs::create_dir_all(&out)?;
    let start = Instant::now();
    let step = |what: &str| eprintln!("{:6.1}s  {what}", start.elapsed().as_secs_f64());

    let kinds = Kinds::load()?;
    let mut report = BTreeMap::new();
    let (hashes, (osm_places, ov_places)) = rayon::join(
        || [&osm, &ov, &border].into_par_iter().map(|p| sha256(p)).collect::<Result<Vec<_>>>(),
        || {
            let mut run = || -> Result<_> {
                let border = overture::border(&border)?;
                let mut b = overture::read(&ov, &kinds, &mut report)?;
                step("read Overture");
                let mut a = osm::read(&osm, &kinds, &mut report)?;
                step("read OpenStreetMap");
                for (list, name) in [(&mut a, "osm"), (&mut b, "overture")] {
                    let before = list.len();
                    *list = std::mem::take(list).into_par_iter().filter(|p| border.contains(p.lon, p.lat)).collect();
                    report.insert(format!("{name}_left_out_over_the_border"), (before - list.len()) as u64);
                    report.insert(format!("{name}_places_used"), list.len() as u64);
                }
                Ok((a, b))
            };
            match run() {
                Ok((a, b)) => (Ok(a), b),
                Err(e) => (Err(e), vec![]),
            }
        },
    );
    let (hashes, osm_places) = (hashes?, osm_places?);
    let osm_keys: Vec<Keys> = osm_places.par_iter().map(Keys::new).collect();
    let ov_keys: Vec<Keys> = ov_places.par_iter().map(Keys::new).collect();
    let matcher = Matcher::new(&kinds, &osm_keys, &ov_keys);
    step("cut to the border and cleaned the text");

    let value = match mode.as_str() {
        "build" => {
            let (mut joins, mut spare) = matcher.join((&osm_places, &osm_keys), (&ov_places, &ov_keys));
            step("joined");
            let mut joined = vec![false; ov_places.len()];
            joins.iter().for_each(|j| joined[j.overture] = true);
            let keep = |i: &usize| joined[*i] || !matching::register_only(&ov_places[*i]);
            let kept: Vec<usize> = (0..ov_places.len()).filter(keep).collect();
            report.insert("overture_left_out_company_register_only".into(), (ov_places.len() - kept.len()) as u64);
            let now_at: HashMap<usize, usize> = kept.iter().enumerate().map(|(new, old)| (*old, new)).collect();
            spare.retain(|p| now_at.contains_key(&p.overture));
            joins.iter_mut().chain(&mut spare).for_each(|p| p.overture = now_at[&p.overture]);
            // Moved, not copied: Germany only just fits in 32 GB.
            let mut all = ov_places.into_iter().enumerate();
            let ov_places: Vec<Place> = kept.iter().filter_map(|i| all.find(|x| x.0 == *i).map(|x| x.1)).collect();
            assert_eq!(ov_places.len(), kept.len());
            drop((all, kept, now_at, joined));
            let ov_keys: Vec<Keys> = ov_places.par_iter().map(Keys::new).collect();
            let repeats = matcher.repeats((&ov_places, &ov_keys), &joins, &spare);
            step("looked for repeats");
            drop((matcher, spare, ov_keys, osm_keys));
            // One thing at a time, and the inputs are let go before the big file is written.
            let (a, b) = (out.join("places.parquet"), out.join("joins.parquet"));
            output::write_joins(&b, &joins, &osm_places, &ov_places, &kinds, country)?;
            let (rows, personal, nameless) = output::rows(&osm_places, &ov_places, &joins, &repeats, &kinds, country);
            report.insert("overture_left_out_probably_one_person".into(), personal);
            report.insert("left_out_name_was_only_a_phone_or_email".into(), nameless);
            drop((osm_places, ov_places, joins, repeats));
            output::write_places(&a, &rows, &kinds)?;
            step("written");
            let mut by: BTreeMap<String, BTreeMap<String, u64>> = BTreeMap::new();
            let mut add = |t: &str, k: &str| *by.entry(t.into()).or_default().entry(k.into()).or_default() += 1;
            for r in &rows {
                add("places_by_source", r.sources);
                add("places_by_group", kinds.group(r.kind));
                if let Some(rule) = r.joined_by {
                    add("joins_by_rule", rule);
                }
                if r.repeat_of.is_some() {
                    add("flags", "possible_repeat");
                }
                if r.phone.0.is_some() {
                    add("flags", "has_phone");
                }
            }
            json!({
                "program": format!("anythingpoi {}", env!("CARGO_PKG_VERSION")),
                "inputs_sha256": { "osm": hashes[0], "overture": hashes[1], "border": hashes[2] },
                "outputs_sha256": { "places.parquet": sha256(&a)?, "joins.parquet": sha256(&b)? },
                "limits_metres": { "strong_evidence": matching::FAR_M, "same_name": matching::SAME_NAME_M, "similar_name": matching::SIMILAR_NAME_M },
                "places": rows.len(),
                "counts": by,
                "read": report,
            })
        }
        "test" => test(matcher, &osm_places, &osm_keys, &ov_places, &ov_keys),
        _ => bail!(USAGE),
    };
    let name = if mode == "build" { "report.json" } else { "accuracy.json" };
    std::fs::write(out.join(name), serde_json::to_string_pretty(&value)? + "\n")?;
    step("done");
    println!("{}", serde_json::to_string_pretty(&value)?);
    Ok(())
}

/// Two checks that don't rely on anybody's opinion of the rules.
fn test(mut m: Matcher, osm: &[Place], osm_keys: &[Keys], ov: &[Place], ov_keys: &[Keys]) -> Value {
    let by_rule = |joins: &[Pair]| {
        let mut c: BTreeMap<&str, u64> = BTreeMap::new();
        joins.iter().for_each(|j| *c.entry(j.rule.name()).or_default() += 1);
        c
    };
    let (real, _) = m.join((osm, osm_keys), (ov, ov_keys));

    // 1. Move every Overture place about 2 km away. Nothing can be the same place now, so every join is a mistake.
    let moved: Vec<Place> = ov.iter().map(|p| Place { lat: p.lat + 0.018, ..p.clone() }).collect();
    let (wrong, _) = m.join((osm, osm_keys), (&moved, ov_keys));

    // 2. Hide the phone numbers, join again, then look at them. A phone number is close to proof, and the rules
    //    couldn't see it.
    m.hide_phone = true;
    let (blind, _) = m.join((osm, osm_keys), (ov, ov_keys));
    let mut agree: BTreeMap<&str, [u64; 2]> = BTreeMap::new();
    for j in &blind {
        let (a, b) = (&osm_keys[j.osm].phones, &ov_keys[j.overture].phones);
        if !a.is_empty() && !b.is_empty() {
            let c = agree.entry(j.rule.name()).or_default();
            c[0] += u64::from(a.iter().any(|p| b.contains(p)));
            c[1] += 1;
        }
    }
    // How many did it find? Take phone numbers held by exactly one place in each source, close together.
    let single = |keys: &[Keys]| {
        let mut at: HashMap<u64, Option<usize>> = HashMap::new();
        for (i, k) in keys.iter().enumerate() {
            for p in k.phones.iter().collect::<HashSet<_>>() {
                at.entry(*p).and_modify(|v| *v = None).or_insert(Some(i));
            }
        }
        at
    };
    let (a, b) = (single(osm_keys), single(ov_keys));
    let found: HashSet<(usize, usize)> = blind.iter().map(|j| (j.osm, j.overture)).collect();
    let (mut known, mut hit) = (HashSet::new(), 0);
    for (phone, i) in &a {
        let (Some(i), Some(Some(j))) = (i, b.get(phone)) else {
            continue;
        };
        let d = matching::metres((osm[*i].lon, osm[*i].lat), (ov[*j].lon, ov[*j].lat));
        if d <= matching::FAR_M && known.insert((*i, *j)) {
            hit += u64::from(found.contains(&(*i, *j)));
        }
    }
    json!({
        "joins": { "total": real.len(), "by_rule": by_rule(&real) },
        "moved_2km_all_of_these_are_mistakes": { "total": wrong.len(), "by_rule": by_rule(&wrong) },
        "phones_hidden": {
            "joins": blind.len(),
            "same_phone_of_joins_with_both_phones": agree,
            "known_pairs_by_phone": known.len(),
            "known_pairs_found": hit,
        },
    })
}
