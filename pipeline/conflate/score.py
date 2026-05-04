import pandas as pd
import h3
import numpy as np
import multiprocessing
from functools import partial

def _score_logic(row, cluster_counts, cat_cell_counts, brand_cell_counts, cell_density) -> float:
    sources_str = str(row.get("sources", ""))
    source_list = [s.strip() for s in sources_str.split(",") if s.strip()]
    source_count = len(source_list)
    is_dual = source_count >= 2
    name = str(row.get("name", "")).strip()
    tier2 = str(row.get("tier2", ""))
    h3_idx = row.get("h3_index")
    brand = row.get("brand")
    website = str(row.get("website", ""))
    phone = str(row.get("phone", ""))
    hours = str(row.get("opening_hours", ""))
    
    # 1. BASE ANCHOR (Much lower floor)
    score = 0.05 + (min(source_count, 5) * 0.05)
    
    # 2. POSITIVE FACTORS
    if website:
        score += 0.04
        if website.startswith("https"): score += 0.02
        if ".com" in website or ".ca" in website: score += 0.01
    if phone:
        score += 0.03
        if len(phone) > 8: score += 0.01
    if hours:
        score += 0.02
        if ";" in hours: score += 0.02
    
    if row.get("wiki_match"): score += 0.15
    if row.get("web_match"): score += 0.05
    if row.get("phone_match"): score += 0.05
    if row.get("st_match"): score += 0.02
    if row.get("house_match"): score += 0.02
    if row.get("pc_match"): score += 0.02
    
    if brand: score += 0.05
    if row.get("operator"): score += 0.03
    if row.get("wikidata"): score += 0.05
    if row.get("wikipedia"): score += 0.03
    if any(x in name for x in ["Inc.", "Ltd.", "Corp.", "LLC"]): score += 0.03
    
    if row.get("social"): score += 0.03
    if row.get("wheelchair"): score += 0.02
    if row.get("cuisine"): score += 0.02
    if row.get("geom_type") == "way": score += 0.03
    if row.get("geom_type") == "rel": score += 0.05
    
    if h3_idx in cell_density:
        if cell_density[h3_idx] == 1: score += 0.05
        if cat_cell_counts.get((h3_idx, tier2), 0) == 1: score += 0.04
        if brand and brand_cell_counts.get((h3_idx, brand), 0) > 1: score += 0.03

    # 3. NEGATIVE FACTORS
    if name.isupper(): score -= 0.05
    if name.islower(): score -= 0.03
    if len(name) < 3: score -= 0.10
    if len(name) > 60: score -= 0.05
    if name.isdigit(): score -= 0.15
    
    if website and any(x in website for x in ["facebook.com", "instagram.com", "yelp.com"]):
        score -= 0.02
    if hours == "24/7": score -= 0.03
    
    if not tier2 or "Other" in tier2: score -= 0.15
    if tier2 == "Construction": score -= 0.05
    
    if source_count == 1:
        if "osm" in sources_str: score -= 0.02
        if "overture" in sources_str: score -= 0.02
        
    if h3_idx in cell_density and cell_density[h3_idx] > 50:
        score -= 0.05
        
    if cluster_counts.get(row.get("cluster_key"), 0) > 1:
        score -= 0.20

    # 4. MATCH QUALITY
    if is_dual:
        name_score = float(row.get("match_score", 0.0))
        score += (name_score - 0.75) * 0.15
        dist = float(row.get("match_dist", 50))
        score += max(0, (20 - dist) / 20) * 0.10

    return round(max(0.01, min(score, 0.99)), 3)

def _score_chunk(chunk, cluster_counts, cat_cell_counts, brand_cell_counts, cell_density):
    return chunk.apply(_score_logic, axis=1, args=(cluster_counts, cat_cell_counts, brand_cell_counts, cell_density))

def compute_confidence(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    
    if "h3_index" in df.columns:
        cell_density = df["h3_index"].value_counts().to_dict()
        cat_cell_counts = df.groupby(["h3_index", "tier2"]).size().to_dict()
        brand_cell_counts = df[df["brand"].notnull()].groupby(["h3_index", "brand"]).size().to_dict()
        df["cluster_key"] = df["h3_index"].astype(str) + "_" + df["name"].str.lower() + "_" + df["tier2"].astype(str)
        cluster_counts = df["cluster_key"].value_counts().to_dict()
    else:
        cell_density, cat_cell_counts, brand_cell_counts, cluster_counts = {}, {}, {}, {}

    # Parallelize scoring
    num_cores = multiprocessing.cpu_count()
    if len(df) < 1000: # Small datasets don't need parallelization
        df["confidence_score"] = df.apply(_score_logic, axis=1, args=(cluster_counts, cat_cell_counts, brand_cell_counts, cell_density))
    else:
        num_chunks = min(num_cores * 2, len(df))
        chunks = [df.iloc[i:i + len(df)//num_chunks + 1] for i in range(0, len(df), len(df)//num_chunks + 1)]
        chunks = [c for c in chunks if not c.empty]
        
        pool = multiprocessing.Pool(num_cores)
        score_func = partial(_score_chunk, 
                             cluster_counts=cluster_counts, 
                             cat_cell_counts=cat_cell_counts, 
                             brand_cell_counts=brand_cell_counts,
                             cell_density=cell_density)
        
        results = pool.map(score_func, chunks)
        pool.close()
        pool.join()
        
        df["confidence_score"] = pd.concat(results)

    if "cluster_key" in df.columns:
        df = df.drop(columns=["cluster_key"])
        
    return df
