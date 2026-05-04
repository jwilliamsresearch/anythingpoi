"""
generate_taxonomy.py
--------------------
Reads pipeline/taxonomy/crosswalk.py and emits a canonical taxonomy JSON.

Output: taxonomy.json (project root)

Structure
---------
{
  "generated": "<ISO timestamp>",
  "stats": {
    "osm_rules":       <int>,   # entries in OSM_CROSSWALK
    "overture_rules":  <int>,   # entries in OVERTURE_CROSSWALK
    "tier1_count":     <int>,
    "tier2_count":     <int>,   # total unique tier2 values across all tier1
    "discrepancies":   [...]    # (tier1, tier2) pairs that differ by source
  },
  "taxonomy": {
    "<Tier1>": {
      "tier2": {
        "<Tier2>": {
          "sources":        ["osm"] | ["overture"] | ["osm", "overture"],
          "osm_rules":      <int>,      # how many OSM tag rules map here
          "overture_rules": <int>       # how many Overture rules map here
        },
        ...
      }
    },
    ...
  }
}
"""

import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

# ── locate project root ───────────────────────────────────────
ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT))

from pipeline.taxonomy.crosswalk import OSM_CROSSWALK, OVERTURE_CROSSWALK

# ── tier1 display colours ─────────────────────────────────────
TIER1_COLORS: dict[str, str] = {
    'Food & Beverage':          '#cc2200',
    'Retail':                   '#0055aa',
    'Healthcare':               '#cc7700',
    'Services':                 '#009955',
    'Transportation':           '#445566',
    'Infrastructure':           '#334455',
    'Education':                '#007777',
    'Finance':                  '#007744',
    'Government':               '#4444bb',
    'Community':                '#6633aa',
    'Culture & History':        '#885500',
    'Tourism & Recreation':     '#9911cc',
    'Parks & Nature':           '#228833',
    'Sports & Fitness':         '#aa2266',
    'Entertainment':            '#cc1133',
    'Professional & Business':  '#113388',
    'Accommodation':            '#cc5500',
    'Other / Uncategorized':    '#888888',
}

# ── accumulate (tier1, tier2) counts per source ───────────────
# key: (tier1, tier2)  value: {"osm": int, "overture": int}
counts: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: {"osm": 0, "overture": 0})

for _key, (t1, t2) in OSM_CROSSWALK.items():
    counts[(t1, t2)]["osm"] += 1

for _key, (t1, t2) in OVERTURE_CROSSWALK.items():
    # skip any accidentally-included tuple keys (copy-paste drift in the file)
    if isinstance(_key, tuple):
        continue
    counts[(t1, t2)]["overture"] += 1

# ── build tier1 → tier2 tree ──────────────────────────────────
tree: dict[str, dict] = defaultdict(lambda: {"tier2": {}})

for (t1, t2), srcs in sorted(counts.items(), key=lambda x: (x[0][0], x[0][1])):
    sources = []
    if srcs["osm"] > 0:
        sources.append("osm")
    if srcs["overture"] > 0:
        sources.append("overture")

    tree[t1]["color"] = TIER1_COLORS.get(t1, "#888888")
    tree[t1]["tier2"][t2] = {
        "sources":        sources,
        "osm_rules":      srcs["osm"],
        "overture_rules": srcs["overture"],
    }

# ── detect discrepancies: same concept, different tier1 by source ─
# A discrepancy exists when the same tier2 label appears under *different*
# tier1 parents depending on whether the entry came from OSM or Overture.
tier2_by_source: dict[str, dict[str, set]] = defaultdict(lambda: {"osm": set(), "overture": set()})

for _key, (t1, t2) in OSM_CROSSWALK.items():
    tier2_by_source[t2]["osm"].add(t1)

for _key, (t1, t2) in OVERTURE_CROSSWALK.items():
    if isinstance(_key, tuple):
        continue
    tier2_by_source[t2]["overture"].add(t1)

discrepancies = []
for t2, by_src in sorted(tier2_by_source.items()):
    osm_t1s      = by_src["osm"]
    overture_t1s = by_src["overture"]
    if not osm_t1s or not overture_t1s:
        continue                            # only in one source, no conflict
    if osm_t1s != overture_t1s:
        discrepancies.append({
            "tier2":          t2,
            "osm_tier1":      sorted(osm_t1s),
            "overture_tier1": sorted(overture_t1s),
        })

# ── stats ─────────────────────────────────────────────────────
all_tier2 = set(t2 for (_, t2) in counts)

output = {
    "generated": datetime.now(timezone.utc).isoformat(),
    "stats": {
        "osm_rules":      len(OSM_CROSSWALK),
        "overture_rules": sum(1 for k in OVERTURE_CROSSWALK if not isinstance(k, tuple)),
        "tier1_count":    len(tree),
        "tier2_count":    len(all_tier2),
        "discrepancies":  discrepancies,
    },
    "taxonomy": dict(tree),
}

# ── write ─────────────────────────────────────────────────────
out_path = ROOT / "taxonomy.json"
out_path.write_text(json.dumps(output, indent=2, ensure_ascii=False), encoding="utf-8")

print(f"Written -> {out_path}")
print(f"  tier1 categories : {output['stats']['tier1_count']}")
print(f"  unique tier2     : {output['stats']['tier2_count']}")
print(f"  OSM rules        : {output['stats']['osm_rules']}")
print(f"  Overture rules   : {output['stats']['overture_rules']}")
print(f"  Discrepancies    : {len(discrepancies)}")
if discrepancies:
    print()
    print("  Tier2 values whose tier1 parent differs between OSM and Overture:")
    for d in discrepancies:
        osm_str  = ", ".join(d["osm_tier1"])
        ov_str   = ", ".join(d["overture_tier1"])
        print(f"    {d['tier2']!r:30s}  OSM: {osm_str}  |  Overture: {ov_str}")
