//! Reads the local copy of Overture's places and border.

use crate::border::Border;
use crate::kinds::Kinds;
use crate::place::Place;
use crate::text::{name_from_site, present};
use anyhow::{Context, Result};
use arrow::array::{Array, AsArray, RecordBatch};
use arrow::datatypes::Float64Type;
use parquet::arrow::arrow_reader::ParquetRecordBatchReaderBuilder;
use std::collections::{BTreeMap, HashSet};
use std::fs::File;
use std::path::Path;

fn batches(path: &Path) -> Result<Vec<RecordBatch>> {
    let f = File::open(path).with_context(|| format!("opening {}", path.display()))?;
    Ok(ParquetRecordBatchReaderBuilder::try_new(f)?.with_batch_size(65536).build()?.collect::<Result<_, _>>()?)
}

pub fn border(path: &Path) -> Result<Border> {
    let mut shapes = vec![];
    for b in batches(path)? {
        let c = b.column_by_name("wkb").context("no wkb column")?.as_binary::<i32>();
        shapes.extend(c.iter().flatten().map(<[u8]>::to_vec));
    }
    Border::from_wkb(&shapes)
}

pub fn read(path: &Path, kinds: &Kinds, report: &mut BTreeMap<String, u64>) -> Result<Vec<Place>> {
    let (mut out, mut closed, mut nameless, mut total) = (vec![], 0, 0, 0);
    let mut seen: HashSet<String> = HashSet::new();
    for b in batches(path)? {
        let col = |n: &str| b.column_by_name(n).with_context(|| format!("no {n} column"));
        let text = |n: &str| -> Result<_> { Ok(col(n)?.as_string::<i32>().clone()) };
        let list = |n: &str| -> Result<_> { Ok(col(n)?.as_list::<i32>().clone()) };
        let num = |n: &str| -> Result<_> { Ok(col(n)?.as_primitive::<Float64Type>().clone()) };
        let (id, name, status) = (text("id")?, text("name")?, text("operating_status")?);
        let (lon, lat, confidence) = (num("lon")?, num("lat")?, num("confidence")?);
        let (category, paths) = (text("category")?, list("category_path")?);
        let (phones, sites, common) = (list("phones")?, list("websites")?, list("names_common")?);
        let (line, city, postcode) = (text("addr_line")?, text("addr_city")?, text("addr_postcode")?);
        let (wikidata, brand, datasets) = (text("brand_wikidata")?, text("brand_name")?, list("datasets")?);
        for i in 0..b.num_rows() {
            total += 1;
            let get = |c: &arrow::array::StringArray| present(c.is_valid(i).then(|| c.value(i)));
            let many = |c: &arrow::array::ListArray| -> Vec<String> {
                if c.is_null(i) {
                    return vec![];
                }
                c.value(i).as_string::<i32>().iter().filter_map(present).collect()
            };
            let path = many(&paths);
            seen.extend(path.iter().cloned());
            // Only a record that says it's closed is left out. No status means not known, not closed.
            if get(&status).as_deref() == Some("permanently_closed") {
                closed += 1;
                continue;
            }
            let websites = many(&sites);
            let own = || name.is_valid(i).then(|| name_from_site(name.value(i), &websites)).flatten();
            let Some(name) = get(&name).or_else(own).or(get(&brand)) else {
                nameless += 1;
                continue;
            };
            let mut other_names = many(&common);
            other_names.extend(get(&brand));
            other_names.retain(|n| *n != name);
            out.push(Place {
                id: id.value(i).to_string(),
                lon: lon.value(i),
                lat: lat.value(i),
                name,
                other_names,
                kind: kinds.overture(&path),
                raw_category: get(&category),
                phones: many(&phones),
                websites,
                street: get(&line),
                postcode: get(&postcode),
                city: get(&city),
                wikidata: get(&wikidata),
                brand: get(&brand),
                confidence: confidence.is_valid(i).then(|| confidence.value(i)),
                status: get(&status),
                datasets: many(&datasets).into_iter().filter(|d| d != "Overture").collect(),
                ..Default::default()
            });
        }
    }
    out.sort_by(|a, b| a.id.cmp(&b.id));
    let mut note = |k: &str, v: u64| report.insert(format!("overture_{k}"), v);
    note("records_read", total);
    note("left_out_permanently_closed", closed);
    note("left_out_no_name", nameless);
    let unknown = kinds.overture_unknown(&seen);
    if !unknown.is_empty() {
        eprintln!("  note: categories.txt lists names this file doesn't use: {}", unknown.join(" "));
    }
    Ok(out)
}
