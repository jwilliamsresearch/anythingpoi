"""Beacon (v0.2) enrichment layer.

The Aurora core dataset (output/<region>/geoparquet/) is NEVER modified.
All enrichments are separate parquet files keyed on the Aurora `id` field.

Storage layout
──────────────
  output/<region>/
    geoparquet/               ← Aurora core (read-only)
    enrichments/
      manifest.json           ← registry of available enrichments + coverage
      llm_descriptions.parquet    id, description, model, generated_at
      wikidata.parquet            id, wd_label, wd_description
      admin_hierarchy.parquet     id, country, region, district, locality
      transport.parquet           id, stop_name, stop_type, distance_m
      elevation.parquet           id, elevation_m
      embeddings.parquet          id, embedding (list[float])
      checkpoint.db               LLM generation progress (llm_describe only)

Query
─────
  from pipeline.enrich.query import EnrichmentStore
  store = EnrichmentStore("output/canada")
  df    = store.join(["wikidata", "llm_descriptions"])
  poi   = store.get("osm_NODE_12345")
"""
