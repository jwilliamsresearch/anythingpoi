"""Beacon enrichment runner — run any combination of enrichments for a region.

Usage
─────
  # Run all enrichments for Canada
  python -m pipeline.enrich_run --region-dir output/canada

  # Run specific enrichments
  python -m pipeline.enrich_run --region-dir output/canada --run wikidata transport

  # List what's already available
  python -m pipeline.enrich_run --region-dir output/canada --status

  # Force re-run even if parquet exists
  python -m pipeline.enrich_run --region-dir output/canada --run wikidata --force

  # LLM descriptions are run separately (they have their own checkpoint system):
  python -m pipeline.llm_describe --region-dir output/canada

Notes
─────
  - Wikidata:   fast (~minutes), no rate limits concern for typical dataset sizes
  - Transport:  fast (in-memory spatial join, no network)
  - Elevation:  slow for full dataset; use --sample 10000 to test first
  - Admin:      very slow on public Nominatim; use --sample or local instance
  - Embeddings: requires `ollama serve` with nomic-embed-text pulled
"""

import argparse
import logging
import sys
from pathlib import Path

from pipeline.enrich.admin        import AdminHierarchyEnrichment
from pipeline.enrich.density      import DensityEnrichment
from pipeline.enrich.elevation    import ElevationEnrichment
from pipeline.enrich.embeddings   import EmbeddingsEnrichment
from pipeline.enrich.hours        import OpeningHoursEnrichment
from pipeline.enrich.manifest     import Manifest
from pipeline.enrich.transport    import TransportEnrichment
from pipeline.enrich.wikidata     import WikidataEnrichment

log = logging.getLogger(__name__)

ALL_ENRICHMENTS = {
    "wikidata":      WikidataEnrichment,
    "transport":     TransportEnrichment,
    "density":       DensityEnrichment,
    "opening_hours": OpeningHoursEnrichment,
    "elevation":     ElevationEnrichment,
    "admin":         AdminHierarchyEnrichment,
    "embeddings":    EmbeddingsEnrichment,
}

# Recommended run order: fast/offline first, slow/network last
# density + opening_hours run in seconds; embeddings needs LLM descriptions first
RECOMMENDED_ORDER = ["wikidata", "transport", "density", "opening_hours",
                     "elevation", "admin", "embeddings"]


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run Beacon enrichments for a region.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--region-dir", required=True,
        help="Region output directory, e.g. output/canada",
    )
    parser.add_argument(
        "--run", nargs="*", choices=list(ALL_ENRICHMENTS) + ["all"],
        default=None,
        help="Enrichments to run. Default: all. Choices: " + " ".join(ALL_ENRICHMENTS),
    )
    parser.add_argument("--force",  action="store_true", help="Re-run even if parquet exists.")
    parser.add_argument("--status", action="store_true", help="Show manifest status and exit.")
    parser.add_argument("--sample", type=int, default=None,
                        help="Only process this many POIs (for elevation/admin).")
    parser.add_argument("--embed-model", default="nomic-embed-text",
                        help="Ollama model for embeddings (default: nomic-embed-text).")
    parser.add_argument("--pbf-path", default=None,
                        help="Explicit PBF path for admin enrichment (overrides auto-detect).")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)-7s  %(message)s",
        datefmt="%H:%M:%S",
    )

    region_dir = Path(args.region_dir)
    if not (region_dir / "geoparquet").exists():
        log.error(f"No geoparquet directory found at {region_dir / 'geoparquet'}")
        sys.exit(1)

    if args.status:
        manifest = Manifest(region_dir / "enrichments")
        print(f"\nBeacon enrichments for: {region_dir}\n")
        print(f"{'Name':<22} {'Rows':>10}  {'Coverage':>8}  {'Project':<8}  Generated")
        print("-" * 72)
        print(manifest.summary())
        return

    to_run = args.run or ["all"]
    if "all" in to_run:
        to_run = RECOMMENDED_ORDER

    # Instantiate enrichments with any relevant kwargs
    instances = []
    for name in to_run:
        cls = ALL_ENRICHMENTS[name]
        if name == "admin":
            instances.append(cls(sample=args.sample, pbf_path=args.pbf_path))
        elif name == "elevation":
            instances.append(cls(sample=args.sample))
        elif name == "embeddings":
            instances.append(cls(model=args.embed_model, sample=args.sample))
        else:
            instances.append(cls())

    for enrichment in instances:
        log.info(f"━━━ {enrichment.NAME} ━━━")
        try:
            enrichment.run(region_dir, force=args.force)
        except Exception as exc:
            log.error(f"[{enrichment.NAME}] Failed: {exc}", exc_info=True)

    log.info("All enrichments complete.")
    manifest = Manifest(region_dir / "enrichments")
    print("\nCurrent enrichment status:")
    print(manifest.summary())


if __name__ == "__main__":
    main()
