"""Beacon (v0.3) — batched LLM description generator.

Sends 6 POIs per Ollama call and parses a JSON dict response.
Every POI receives a description regardless of how much structured data it has.

Setup:
  $env:OLLAMA_NUM_PARALLEL      = "6"
  $env:OLLAMA_MAX_LOADED_MODELS = "1"
  ollama serve

Pull the model once:
  ollama pull llama3.2:3b

Usage:
  # Full run — recommended settings (6 slots, 8 GB VRAM)
  python -m pipeline.llm_describe --region-dir output/toronto --concurrency 6

  # Quick test
  python -m pipeline.llm_describe --region-dir output/toronto --limit 50 --concurrency 2

  # Custom batch size
  python -m pipeline.llm_describe --region-dir output/toronto --batch-size 4

Speedup estimate vs single-POI v0.2:
  batch=6, concurrency=6  →  ~14 POIs/s  (vs 1.9/s before)
  Toronto 220k:  ~4.5 h  (was 32 h)
  Canada  5.5M:  ~4.5 days (was 33 days)
"""

import argparse
import json
import logging
import queue
import re
import signal
import sqlite3
import sys
import threading
import time
import urllib.request
from pathlib import Path

import h3
import pandas as pd

# ── Defaults ──────────────────────────────────────────────────────────────────
OLLAMA_URL   = "http://localhost:11434/api/generate"
MODEL        = "llama3.2:3b"
CONCURRENCY  = 6
BATCH_SIZE   = 6      # POIs per LLM call
FLUSH_EVERY  = 5_000
H3_RING      = 2      # ~200 m radius at res 11
MAX_NEARBY   = 3
TIMEOUT_S    = 120
MAX_ATTEMPTS = 3

SYSTEM_PROMPT = """\
You write factual, information-dense POI descriptions for a geospatial search index.
For each POI given write exactly 2-3 sentences. Rules:
- Only use facts explicitly stated in the input. Never invent details.
- Describe: what it is, what it offers, who it serves, notable attributes.
- Include area type, transport access, or hours if provided.
- No marketing language. Do not start with the POI name or "This is a".
Return ONLY a valid JSON object mapping each id to its description string. No other text."""

log = logging.getLogger(__name__)


def _val(v) -> bool:
    return bool(v) and str(v).strip().lower() not in ("none", "nan", "null", "false", "")


# ── Prompt building ───────────────────────────────────────────────────────────

def _build_poi_block(id_: str, row: dict, nearby: list[str]) -> str:
    parts = [f"[id={id_}]", f"Name: {row.get('name', '')}",
             f"Category: {row.get('tier1','')} > {row.get('tier2','')}"]

    addr = ", ".join(str(p) for p in [
        row.get("addr_house"), row.get("addr_street"), row.get("addr_postcode")
    ] if _val(p))
    if addr:
        parts.append(f"Address: {addr}")

    # Overture categories (richer than tier2 alone)
    ov_cats = row.get("overture_categories")
    if _val(ov_cats) and str(ov_cats) != str(row.get("tier2", "")):
        parts.append(f"Tags: {ov_cats}")

    for field, label in [
        ("brand",            "Brand"),
        ("operator",         "Operator"),
        ("cuisine",          "Cuisine"),
        ("opens_at",         "Opens"),
        ("closes_at",        "Closes"),
        ("is_24h",           "Open 24/7"),
        ("open_days_count",  "Days open/week"),
        ("phone",            "Phone"),
        ("website",          "Website"),
        ("wheelchair",       "Wheelchair"),
        ("wd_label",         "Known as"),
        ("wd_description",   "Wikidata"),
        ("locality",         "Locality"),
        ("district",         "District"),
        ("area_type",        "Area"),
        ("stop_name",        "Nearest transit"),
        ("stop_distance_m",  "Transit distance (m)"),
        ("elevation_m",      "Elevation (m)"),
        ("sources",          "Sources"),
    ]:
        v = row.get(field)
        if _val(v):
            parts.append(f"{label}: {v}")

    if nearby:
        parts.append(f"Nearby: {', '.join(nearby)}")

    return "\n".join(parts)


def _build_batch_prompt(batch: list[tuple[str, dict, list[str]]]) -> str:
    blocks = "\n\n".join(_build_poi_block(id_, row, nearby)
                         for id_, row, nearby in batch)
    ids = [id_ for id_, _, _ in batch]
    return (f"{blocks}\n\n"
            f"Return JSON with exactly these keys: {json.dumps(ids)}")


# ── JSON parsing — robust against common LLM formatting noise ─────────────────

_JSON_RE = re.compile(r'\{[^{}]*\}', re.DOTALL)

def _parse_batch_response(text: str, expected_ids: list[str]) -> dict[str, str]:
    text = text.strip()
    # Try direct parse
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return {k: str(v).strip() for k, v in data.items() if k in expected_ids}
    except json.JSONDecodeError:
        pass
    # Extract first JSON-like block
    m = _JSON_RE.search(text)
    if m:
        try:
            data = json.loads(m.group())
            if isinstance(data, dict):
                return {k: str(v).strip() for k, v in data.items() if k in expected_ids}
        except json.JSONDecodeError:
            pass
    # Last resort: look for "id": "description" patterns
    results = {}
    for id_ in expected_ids:
        pattern = re.search(
            rf'"{re.escape(id_)}"\s*:\s*"((?:[^"\\]|\\.)*)"', text
        )
        if pattern:
            results[id_] = pattern.group(1).replace('\\"', '"').strip()
    return results


# ── Ollama call ───────────────────────────────────────────────────────────────

def call_ollama_batch(prompt: str, model: str, url: str = OLLAMA_URL) -> str:
    payload = json.dumps({
        "model":   model,
        "prompt":  prompt,
        "system":  SYSTEM_PROMPT,
        "stream":  False,
        "format":  "json",
        "options": {"temperature": 0.1, "num_predict": 150 * 6, "num_ctx": 512},
    }).encode()
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
        return json.loads(resp.read())["response"].strip()


# ── H3 neighbour index ────────────────────────────────────────────────────────

def build_h3_index(df: pd.DataFrame) -> dict[str, list[str]]:
    idx: dict[str, list[str]] = {}
    # Prefer meaningful anchors: landmarks, parks, transit, not generic chains
    ANCHOR_TIER2 = {
        "Museum", "Art Gallery", "Historic Site", "Park", "National Park",
        "Train Station", "Underground Station", "Airport", "Library",
        "University", "Hospital", "Stadium", "Theatre",
    }
    for row in df[["h3_index", "name", "tier2"]].itertuples(index=False):
        if row.h3_index:
            # Anchors get priority prefix so they sort first
            prefix = "!" if row.tier2 in ANCHOR_TIER2 else ""
            idx.setdefault(row.h3_index, []).append(
                f"{prefix}{row.name} ({row.tier2})"
            )
    return idx

def get_nearby(h3_cell: str, h3_idx: dict, exclude_name: str) -> list[str]:
    if not h3_cell:
        return []
    candidates: list[str] = []
    for cell in h3.grid_disk(h3_cell, H3_RING):
        for entry in h3_idx.get(cell, []):
            name_part = entry.lstrip("!").split(" (")[0]
            if exclude_name not in name_part:
                candidates.append(entry)
    # Sort: anchors (!) first, then alphabetical; deduplicate
    seen, out = set(), []
    for c in sorted(candidates, key=lambda x: (0 if x.startswith("!") else 1, x)):
        clean = c.lstrip("!")
        if clean not in seen:
            seen.add(clean)
            out.append(clean)
        if len(out) >= MAX_NEARBY:
            break
    return out


# ── SQLite checkpoint ─────────────────────────────────────────────────────────

def init_db(db_path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(str(db_path))
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("""
        CREATE TABLE IF NOT EXISTS descriptions (
            id          TEXT PRIMARY KEY,
            status      TEXT DEFAULT 'pending',
            description TEXT,
            attempts    INTEGER DEFAULT 0,
            updated_at  REAL
        )
    """)
    con.commit()
    return con

def bulk_insert_pending(con: sqlite3.Connection, ids: list[str]) -> None:
    now = time.time()
    con.executemany(
        "INSERT OR IGNORE INTO descriptions (id, status, updated_at) VALUES (?, 'pending', ?)",
        [(i, now) for i in ids],
    )
    con.commit()

def load_pending_ids(con: sqlite3.Connection) -> list[str]:
    rows = con.execute(
        "SELECT id FROM descriptions "
        "WHERE status='pending' OR (status='failed' AND attempts < ?)",
        (MAX_ATTEMPTS,),
    ).fetchall()
    return [r[0] for r in rows]

def count_status(con: sqlite3.Connection) -> dict[str, int]:
    return {r[0]: r[1] for r in
            con.execute("SELECT status, COUNT(*) FROM descriptions GROUP BY status")}


# ── Parquet flush ─────────────────────────────────────────────────────────────

def flush_to_parquet(pq_path: Path, con: sqlite3.Connection, model: str) -> None:
    rows = con.execute(
        "SELECT id, description, updated_at FROM descriptions WHERE status='done'"
    ).fetchall()
    if not rows:
        return
    df = pd.DataFrame(rows, columns=["id", "description", "generated_at"])
    df["model"] = model
    df["generated_at"] = df["generated_at"].apply(
        lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)) if t else None
    )
    df[["id", "description", "model", "generated_at"]].to_parquet(pq_path, index=False)
    log.info(f"  Flushed {len(df):,} descriptions -> {pq_path.name}")


# ── Worker ────────────────────────────────────────────────────────────────────

def worker(
    work_q:   "queue.Queue[list | None]",
    result_q: "queue.Queue[list]",
    stop_ev:  threading.Event,
    model:    str,
    url:      str = OLLAMA_URL,
) -> None:
    while not stop_ev.is_set():
        try:
            batch = work_q.get(timeout=1)
        except queue.Empty:
            continue
        if batch is None:
            break

        ids     = [id_ for id_, _, _ in batch]
        prompt  = _build_batch_prompt(batch)
        results: dict[str, str | None] = {id_: None for id_ in ids}

        try:
            raw  = call_ollama_batch(prompt, model, url=url)
            parsed = _parse_batch_response(raw, ids)
            results.update(parsed)
        except Exception as exc:
            log.debug(f"Batch error: {exc}")

        result_q.put([(id_, results[id_]) for id_ in ids])
        work_q.task_done()


# ── Main ──────────────────────────────────────────────────────────────────────

def _load_enrichment(enrich_dir: Path, name: str) -> pd.DataFrame | None:
    path = enrich_dir / f"{name}.parquet"
    return pd.read_parquet(path) if path.exists() else None


def _enrich_row(row: dict, wikidata_map: dict, transport_map: dict,
                admin_map: dict, elevation_map: dict,
                density_map: dict, hours_map: dict) -> dict:
    id_ = row.get("id", "")
    if id_ in wikidata_map:  row.update(wikidata_map[id_])
    if id_ in transport_map: row["nearest_transport"] = transport_map[id_]
    if id_ in admin_map:     row.update(admin_map[id_])
    if id_ in elevation_map: row["elevation_m"] = elevation_map[id_]
    if id_ in density_map:   row.update(density_map[id_])
    if id_ in hours_map:     row.update(hours_map[id_])
    return row


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--region-dir", default=None)
    parser.add_argument("--input",       default=None)
    parser.add_argument("--out",         default=None)
    parser.add_argument("--concurrency", type=int, default=CONCURRENCY)
    parser.add_argument("--batch-size",  type=int, default=BATCH_SIZE,
                        help=f"POIs per LLM call (default {BATCH_SIZE})")
    parser.add_argument("--model",       default=MODEL)
    parser.add_argument("--flush-every", type=int, default=FLUSH_EVERY)
    parser.add_argument("--limit",       type=int, default=None)
    parser.add_argument("--ollama-urls", nargs="+",
                        default=["http://localhost:11434/api/generate"],
                        help="One or more Ollama /api/generate URLs to round-robin across")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)-7s  %(message)s",
        datefmt="%H:%M:%S",
    )

    if args.region_dir:
        region_dir = Path(args.region_dir)
        in_dir     = region_dir / "geoparquet"
        out_dir    = region_dir / "enrichments"
    else:
        in_dir  = Path(args.input  or "output/geoparquet")
        out_dir = Path(args.out    or "output/enrichments")
    out_dir.mkdir(parents=True, exist_ok=True)

    db_path = out_dir / "checkpoint.db"
    pq_path = out_dir / "llm_descriptions.parquet"

    # ── Load core ─────────────────────────────────────────────────────────────
    pq_files = list(in_dir.glob("*.parquet"))
    if not pq_files:
        log.error(f"No parquet files in {in_dir}")
        sys.exit(1)

    log.info(f"Loading {len(pq_files)} Aurora core file(s)...")
    from shapely import wkb as shapely_wkb
    frames = []
    for f in pq_files:
        df_f = pd.read_parquet(f)
        if "geometry" in df_f.columns:
            geoms = df_f["geometry"].apply(
                lambda g: shapely_wkb.loads(g) if (g is not None and g == g) else None
            )
            df_f["lon"] = geoms.apply(lambda g: g.x if g else None)
            df_f["lat"] = geoms.apply(lambda g: g.y if g else None)
            df_f = df_f.drop(columns="geometry")
        frames.append(df_f)
    df = pd.concat(frames, ignore_index=True)

    if "h3_index" not in df.columns:
        log.info("  Computing H3 indices...")
        df["h3_index"] = df.apply(
            lambda r: h3.latlng_to_cell(r["lat"], r["lon"], 11)
            if (r.get("lat") and r.get("lon")) else None, axis=1)

    df = df.drop_duplicates(subset="id", keep="first")
    log.info(f"  {len(df):,} POIs loaded.")

    # ── Load enrichments ──────────────────────────────────────────────────────
    wikidata_map:  dict[str, dict]  = {}
    transport_map: dict[str, str]   = {}
    admin_map:     dict[str, dict]  = {}
    elevation_map: dict[str, float] = {}
    density_map:   dict[str, dict]  = {}
    hours_map:     dict[str, dict]  = {}

    wd = _load_enrichment(out_dir, "wikidata")
    if wd is not None:
        wikidata_map = {r["id"]: {"wd_label": r.get("wd_label"),
                                   "wd_description": r.get("wd_description")}
                        for _, r in wd.iterrows()}
        log.info(f"  Wikidata: {len(wikidata_map):,}")

    tr = _load_enrichment(out_dir, "transport")
    if tr is not None:
        transport_map = {
            r["id"]: f"{r.get('stop_name')} ({r.get('stop_type')}, {r.get('distance_m',0):.0f}m)"
            if _val(r.get("stop_name")) else None
            for _, r in tr.iterrows()
        }
        transport_map = {k: v for k, v in transport_map.items() if v}
        log.info(f"  Transport: {len(transport_map):,}")

    ad = _load_enrichment(out_dir, "admin_hierarchy")
    if ad is not None:
        admin_map = {r["id"]: {"locality": r.get("locality"), "district": r.get("district")}
                     for _, r in ad.iterrows()}
        log.info(f"  Admin: {len(admin_map):,}")

    el = _load_enrichment(out_dir, "elevation")
    if el is not None:
        elevation_map = {r["id"]: r.get("elevation_m") for _, r in el.iterrows()}
        log.info(f"  Elevation: {len(elevation_map):,}")

    dn = _load_enrichment(out_dir, "density")
    if dn is not None:
        density_map = {r["id"]: {"area_type": r.get("area_type")} for _, r in dn.iterrows()}
        log.info(f"  Density: {len(density_map):,}")

    oh = _load_enrichment(out_dir, "opening_hours")
    if oh is not None:
        hours_map = {
            r["id"]: {"opens_at": r.get("opens_at"), "closes_at": r.get("closes_at"),
                      "is_24h": r.get("is_24h"), "open_days_count": r.get("open_days_count")}
            for _, r in oh.iterrows()
        }
        log.info(f"  Opening hours: {len(hours_map):,}")

    # ── H3 index + row lookup ─────────────────────────────────────────────────
    log.info("Building H3 neighbour index...")
    h3_idx    = build_h3_index(df)
    df        = df.set_index("id")
    id_to_row = df.to_dict(orient="index")

    # ── Enrich all rows ───────────────────────────────────────────────────────
    log.info("Enriching rows...")
    enriched: dict[str, dict] = {}
    for id_, row in id_to_row.items():
        row = dict(row)
        row["id"] = id_
        enriched[id_] = _enrich_row(row, wikidata_map, transport_map, admin_map,
                                    elevation_map, density_map, hours_map)
    log.info(f"  {len(enriched):,} POIs to describe.")

    # ── Checkpoint ────────────────────────────────────────────────────────────
    con = init_db(db_path)
    bulk_insert_pending(con, list(enriched.keys()))
    already_done = count_status(con).get("done", 0)
    pending_ids  = load_pending_ids(con)
    pending_ids  = [p for p in pending_ids if p in enriched]  # only describable
    log.info(f"  Already done: {already_done:,}  To process: {len(pending_ids):,}")

    if args.limit:
        pending_ids = pending_ids[:args.limit]
        log.info(f"  --limit: {len(pending_ids):,}")
    if not pending_ids:
        log.info("Nothing to do.")
        flush_to_parquet(pq_path, con, args.model)
        con.close()
        return

    # ── Workers ───────────────────────────────────────────────────────────────
    stop_ev  = threading.Event()
    work_q   = queue.Queue(maxsize=args.concurrency * 4)
    result_q = queue.Queue()

    signal.signal(signal.SIGINT,  lambda *_: stop_ev.set())
    signal.signal(signal.SIGTERM, lambda *_: stop_ev.set())

    urls = args.ollama_urls
    log.info(f"  Ollama endpoints: {urls}")
    threads = [
        threading.Thread(target=worker,
                         args=(work_q, result_q, stop_ev, args.model,
                               urls[i % len(urls)]),
                         daemon=True, name=f"llm-{i}")
        for i in range(args.concurrency)
    ]
    for t in threads:
        t.start()

    # ── Producer / consumer ───────────────────────────────────────────────────
    completed = failed = since_flush = 0
    t_start   = time.perf_counter()
    total     = len(enriched)
    last_log  = time.time()
    BS        = args.batch_size

    def _drain():
        nonlocal completed, failed, since_flush
        while True:
            try:
                pairs = result_q.get_nowait()
            except queue.Empty:
                break
            for id_, desc in pairs:
                if desc and len(desc) > 20:
                    con.execute(
                        "UPDATE descriptions SET status='done', description=?, updated_at=? WHERE id=?",
                        (desc, time.time(), id_),
                    )
                    completed += 1; since_flush += 1
                else:
                    con.execute(
                        "UPDATE descriptions SET status='failed', attempts=attempts+1, updated_at=? WHERE id=?",
                        (time.time(), id_),
                    )
                    failed += 1
            con.commit()

    def _log_progress():
        elapsed = time.perf_counter() - t_start
        rate    = completed / elapsed if elapsed > 0 else 0
        remain  = total - already_done - completed
        eta_h   = (remain / rate / 3600) if rate > 0 else float("inf")
        log.info(f"  {already_done+completed:,}/{total:,}  "
                 f"rate={rate:.1f}/s  ETA={eta_h:.1f}h  failed={failed}")

    try:
        # Build batches and enqueue
        batch: list[tuple[str, dict, list[str]]] = []
        for id_ in pending_ids:
            if stop_ev.is_set():
                break
            row    = enriched[id_]
            nearby = get_nearby(row.get("h3_index") or "", h3_idx, row.get("name") or "")
            batch.append((id_, row, nearby))
            if len(batch) >= BS:
                work_q.put(batch)
                batch = []
                _drain()
                if since_flush >= args.flush_every:
                    flush_to_parquet(pq_path, con, args.model)
                    since_flush = 0
                if time.time() - last_log >= 60:
                    _log_progress()
                    last_log = time.time()
        # Flush remaining partial batch
        if batch and not stop_ev.is_set():
            work_q.put(batch)
    finally:
        for _ in threads:
            work_q.put(None)
        for t in threads:
            t.join(timeout=TIMEOUT_S + 10)
        _drain()
        _log_progress()
        flush_to_parquet(pq_path, con, args.model)
        final = count_status(con)
        log.info(f"Done. Described: {final.get('done',0):,}  "
                 f"Failed: {final.get('failed',0):,}")
        con.close()


if __name__ == "__main__":
    main()
