"""Embeddings enrichment — semantic vector per POI via Ollama.

Generates embeddings from the Beacon LLM description (preferred) or
a fallback string of name + category. Used for semantic search and RAG.

Requires:
  ollama pull nomic-embed-text   (or mxbai-embed-large for higher quality)

Embeddings are stored as a list[float] column. For vector search, load
with numpy and use cosine similarity or feed into a vector DB (FAISS, Qdrant).
"""

from __future__ import annotations

import json
import logging
import time
import urllib.request
from pathlib import Path

import pandas as pd

from pipeline.enrich.base import EnrichmentBase

log = logging.getLogger(__name__)

OLLAMA_URL   = "http://localhost:11434/api/embeddings"
DEFAULT_MODEL = "nomic-embed-text"
RATE_DELAY   = 0.05  # embeddings are fast; small delay to avoid overwhelming Ollama


def _embed(text: str, model: str) -> list[float] | None:
    payload = json.dumps({"model": model, "prompt": text}).encode()
    req = urllib.request.Request(
        OLLAMA_URL,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read())
    return data.get("embedding")


def _make_text(row: pd.Series, has_descriptions: bool) -> str:
    """Build the text to embed: prefer LLM description, fall back to structured fields."""
    if has_descriptions and pd.notna(row.get("description")) and row["description"]:
        return str(row["description"])
    parts = [str(row.get("name") or "")]
    if row.get("tier1"):
        parts.append(str(row["tier1"]))
    if row.get("tier2"):
        parts.append(str(row["tier2"]))
    if row.get("addr_street"):
        parts.append(str(row["addr_street"]))
    return " | ".join(p for p in parts if p)


class EmbeddingsEnrichment(EnrichmentBase):
    NAME        = "embeddings"
    DESCRIPTION = "Semantic vector embeddings via Ollama (nomic-embed-text). Join to Beacon descriptions if available."
    COLUMNS     = ["embedding"]

    def __init__(self, model: str = DEFAULT_MODEL, sample: int | None = None) -> None:
        self._model  = model
        self._sample = sample

    def enrich(self, core_df: pd.DataFrame, enrich_dir: Path) -> pd.DataFrame:
        # Optionally join descriptions to use as embedding input
        desc_path = enrich_dir / "llm_descriptions.parquet"
        if desc_path.exists():
            desc_df = pd.read_parquet(desc_path)[["id", "description"]]
            work_df = core_df.merge(desc_df, on="id", how="left")
            has_desc = True
            log.info("  Using LLM descriptions as embedding input where available.")
        else:
            work_df  = core_df.copy()
            has_desc = False
            log.info("  No LLM descriptions found — embedding name+category fallback.")

        if self._sample:
            work_df = work_df.head(self._sample)

        log.info(f"  Generating embeddings for {len(work_df):,} POIs (model: {self._model})…")
        rows: list[dict] = []
        report_every = max(1, len(work_df) // 20)

        for i, (_, row) in enumerate(work_df.iterrows()):
            text = _make_text(row, has_desc)
            try:
                emb = _embed(text, self._model)
                if emb:
                    rows.append({"id": row["id"], "embedding": emb})
            except Exception as exc:
                log.debug(f"  Embedding failed [{row['id']}]: {exc}")
            time.sleep(RATE_DELAY)
            if i % report_every == 0 and i > 0:
                log.info(f"  … {i:,}/{len(work_df):,} embedded")

        log.info(f"  {len(rows):,} embeddings generated.")
        return pd.DataFrame(rows, columns=["id"] + self.COLUMNS)
