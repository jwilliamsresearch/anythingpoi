# AnythingPOI 1.0

{TOTAL} places in Australia, Canada, Germany, the Netherlands, Türkiye and the United Kingdom: shops, schools, restaurants,
parks, stations and more. It joins OpenStreetMap and Overture Maps, and records why each pair of records was joined. {BOTH} of
the places are in both maps.

| Country | Places | In both maps | Only in OpenStreetMap | Only in Overture |
|---|---|---|---|---|
{COUNTS}

Made from OpenStreetMap as it was on 30 December 2026 and Overture Maps release 2026-12-16.0.

## What changed from the first release

AnythingPOI first came out in May 2026 as six datasets, one for each country. We have changed our conflation approach to focus
more on bricks-and-mortar places, excluding data from sources that contain many sole traders. The program is new, and so are
the categories. Please use this version instead.

## Files

Each country has two files. They open in DuckDB, GeoPandas, QGIS, R and anything else that reads GeoParquet.

- `<country>-places.parquet`: one row for each place
- `<country>-joins.parquet`: one row for each pair of records that was joined, with the evidence
- `categories.txt`: the 15 groups and their kinds, and the OpenStreetMap tags and Overture categories each one covers
- `checks.json`: counts, the test results below in full, and checksums of the inputs
- `LICENCES.txt`: sources and licences
- `SHA256SUMS`: a checksum for every file

### Places

| Column | What it is |
|---|---|
{PLACES}

### Joins

| Column | What it is |
|---|---|
{JOINS}

## How places are joined

Two records are joined if they are close together and one of these holds. They are tried in this order.

1. **phone**: the same number, within 150 m, and names that have something in common
2. **website**: the same website of their own, within 150 m
3. **address**: the same address, within 150 m, and names that agree
4. **same_name**: the same name, within 100 m
5. **similar_name**: much the same name, within 50 m, and the same group

Each record is used once, and the strongest pairs go first. If both maps have a value, OpenStreetMap's is kept and Overture
fills the gaps. An Overture place that looks like a repeat of another is kept and marked in `possible_repeat_of`.

## How good it is

**Checked by hand.** The author checked a random sample of 200 joins from Australia, the Netherlands and Türkiye, without being
shown which pairs the program had joined. 96.4% of those that could be decided were the same place (189 of 196, likely range
93% to 98%). Of 50 close calls that the program had left apart, 30 of the 47 that could be decided were the same place. So it
is cautious: joins can mostly be trusted, but some places are listed twice, once from each map.

**Tested on all six countries.** In the first test, one map is moved 2 km, so every join that's still made is a mistake. In the
second, phone numbers are hidden, to see how many of the pairs known by phone are still found.

| Country | Joins when moved 2 km | Real joins | Known pairs found without phones |
|---|---|---|---|
{ACCURACY}

Every file also passed a separate set of checks, written in another language: no record used twice, no closed place, no contact
details typed into other fields, and distances and borders worked out again.

## Good to know

- **Overture-only places are the least certain.** Nobody has confirmed them against a second map. For the most reliable
  places, use those where `sources` is `both`.
- **`overture_confidence` isn't a probability**, and Overture says it can't be compared between suppliers.
- **Türkiye is the weakest.** Only a fifth of its joins rest on a phone number, website or address. The rest rest on names.
- **It isn't complete.** A place missing here may still exist, and one listed here may have closed.

## Personal information

- Mobile numbers are left out. In Canada they can't be told apart from other numbers, so only toll-free numbers are kept.
- Email addresses and social media pages are left out.
- People also type these into names, streets, postcodes and opening hours. They're taken out of names, and any other field
  with one in it is left blank. So are all other phone numbers there, business ones too.
- Places found only in BrightQuery's company records are left out, as a registered address is often somebody's home.
- Trades, offices, personal care, health, industry and farming places that only Overture lists are left out if they have no
  landline or freephone number and no website.

This can't catch everything. Some businesses are named after a person, and some people run one from home. To have a place removed, open an issue at https://github.com/jwilliamsresearch/anythingpoi.

## Licence

Open Database License 1.0 (ODbL). If you use it, credit "© OpenStreetMap contributors, Overture Maps Foundation" and cite this
dataset. If you share a database made from it, share it under the same licence.

| Overture's suppliers | Licence | Places here |
|---|---|---|
{SOURCES}

One place can have more than one supplier. Full terms are in `LICENCES.txt`.
