<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/img/logo-dark.png">
    <img src="docs/img/logo.png" alt="AnythingPOI: two open maps of places, joined into one" width="480">
  </picture>
</p>

# AnythingPOI

15.5 million places in six countries, made by joining OpenStreetMap and Overture Maps. It records why each pair of records was joined.

**[Website](https://jwilliamsresearch.github.io/anythingpoi/)** · [Map](https://jwilliamsresearch.github.io/anythingpoi/explore.html) · [Method](https://jwilliamsresearch.github.io/anythingpoi/methods.html) · [About the project](https://jameswil.com/work/anythingpoi/)

> **This is the final update.** AnythingPOI was built at the University of Nottingham, which James Williams has since left. This was a brief return to the project, to fix some issues and release the final dataset. Version 1.0 is its last release. The data won't be updated, so it will slowly go out of date. The code is open, and anyone is welcome to build on it.
>
> Thank you to everybody who used AnythingPOI, and to the OpenStreetMap volunteers and the Overture Maps community, whose work it rests on.

## Get the data

The files are available upon request. Go to the record on Zenodo, [10.5281/zenodo.25855846](https://doi.org/10.5281/zenodo.25855846), and choose "Request access". Please say who you are, what you plan to use the data for, and which countries you need.

| Country | Places | In both maps | Only in OpenStreetMap | Only in Overture |
|---|---|---|---|---|
| Germany | 4,827,567 | 910,632 | 1,407,192 | 2,509,743 |
| United Kingdom | 4,072,203 | 536,544 | 732,368 | 2,803,291 |
| Canada | 2,078,138 | 257,509 | 313,483 | 1,507,146 |
| Türkiye | 1,978,427 | 92,585 | 237,415 | 1,648,427 |
| Australia | 1,772,188 | 173,584 | 291,812 | 1,306,792 |
| Netherlands | 761,707 | 158,788 | 162,603 | 440,316 |

Version 1.0 was released on 31 December 2026. It was made from OpenStreetMap as it was on 30 December 2026 and Overture Maps release 2026-12-16.0. It replaces the six datasets of May 2026.

## How it works

The program is written in Rust. It reads both maps, cuts them to the country's border, and joins two records if they are close together and share a phone number, a website, an address or a name. The reason is kept with each join. In a sample checked by hand, 96.4% of joins were right. [The full method](https://jwilliamsresearch.github.io/anythingpoi/methods.html) says what it gets wrong.

## Run it

You need [Rust](https://rustup.rs/) and [uv](https://docs.astral.sh/uv/). For example, for the Netherlands:

```sh
cargo build --release
scripts/fetch.sh netherlands NL europe/netherlands 261230 2026-12-16.0
d=data/netherlands
./target/release/anythingpoi build NL $d/osm.pbf $d/overture.parquet $d/border.parquet $d/out
uv run --with duckdb==1.5.4 --with shapely==2.1.2 python scripts/check.py $d $d/out
```

It knows six countries: `AU`, `CA`, `DE`, `GB`, `NL` and `TR`. On six cores a country takes 1 to 10 minutes. The Netherlands needs about 5 GB of memory, and Germany about 20 GB. Geofabrik and Overture remove old files after a while, so you may need newer dates.

## In this repository

- `src/` is the program, and `categories.txt` is its list of categories.
- `scripts/` downloads the maps and checks the results. The checks are in Python and SQL, written separately from the program, so that a mistake in one is unlikely to be repeated in the other.
- `judge/` is the page used to check joins by hand, and `accuracy/` has the result.
- `release/` puts a release together.
- `docs/` is the website, and `website/` makes its map data and pictures.

## Licences

**Code:** [MIT](LICENSE).

**Data**, including the map's: [Open Database Licence 1.0](docs/licences/ODbL-1.0.txt). It contains data from:

- © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), ODbL 1.0
- © [Overture Maps Foundation](https://docs.overturemaps.org/attribution/), [CDLA Permissive 2.0](docs/licences/CDLA-Permissive-2.0.txt)
- © Foursquare Labs, Inc., through Overture, [Apache 2.0](docs/licences/Apache-2.0.txt)
- [AllThePlaces](https://www.alltheplaces.xyz/), through Overture, CC0

The full notice is in [docs/licences/NOTICE.txt](docs/licences/NOTICE.txt). Please keep it with the data.

The icons are [Phosphor](https://phosphoricons.com/) (MIT), and the fonts are Hanken Grotesk and JetBrains Mono (SIL Open Font License 1.1).
