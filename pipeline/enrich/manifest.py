"""Read and query the enrichment manifest.json."""

from __future__ import annotations

import json
from pathlib import Path


class Manifest:
    def __init__(self, enrich_dir: Path) -> None:
        self._path = enrich_dir / "manifest.json"
        self._data: dict = {}
        if self._path.exists():
            with open(self._path) as f:
                self._data = json.load(f)

    @property
    def enrichments(self) -> dict[str, dict]:
        return self._data.get("enrichments", {})

    def available(self) -> list[str]:
        return list(self.enrichments.keys())

    def info(self, name: str) -> dict:
        return self.enrichments.get(name, {})

    def parquet_path(self, name: str, enrich_dir: Path) -> Path | None:
        info = self.info(name)
        if not info:
            return None
        p = enrich_dir / info["file"]
        return p if p.exists() else None

    def summary(self) -> str:
        lines = []
        for name, meta in self.enrichments.items():
            lines.append(
                f"  {name:<22} {meta.get('row_count',0):>10,} rows  "
                f"{meta.get('coverage_pct',0):>5.1f}%  "
                f"[{meta.get('project','?')}]  {meta.get('generated_at','')}"
            )
        return "\n".join(lines) if lines else "  (no enrichments yet)"
