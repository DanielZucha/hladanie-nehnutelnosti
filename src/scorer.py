"""Weighted property scoring; weights live in config.yaml.

Scoring dimensions:
- Price attractiveness: inverse price/sqm + absolute cap penalty
- Transit: constant (every listing is in Prague)
- Room count: 4+ preferred
- Property type: apt with garden > apt without

Null handling: if a dimension is null, redistribute its weight proportionally.
"""

import logging
from typing import Optional

import numpy as np
import pandas as pd

from src.config import ScoringConfig, WishesConfig
from src.geo import distance_m

logger = logging.getLogger(__name__)


def score_price_attractiveness(
    price_total: Optional[int],
    price_per_sqm: Optional[float],
    all_prices_per_sqm: pd.Series,
    config: ScoringConfig,
) -> Optional[float]:
    """Score price on 0-100 scale.

    Two components:
    1. Inverse price/sqm relative to dataset (lower = better)
    2. Absolute cap penalty: -10 per 1M above 12M CZK
    """
    if price_total is None:
        return None

    # "Price on request" (sreality uses price=1 as placeholder)
    if price_total <= 1 or price_per_sqm is None:
        return 50.0

    # Min-max inverse normalize price/sqm
    valid = all_prices_per_sqm.dropna()
    if valid.empty or valid.nunique() < 2:
        relative_score = 50.0
    else:
        min_p = valid.min()
        max_p = valid.max()
        # Inverse: lower price = higher score
        if max_p == min_p:
            relative_score = 50.0
        else:
            relative_score = (1 - (price_per_sqm - min_p) / (max_p - min_p)) * 100
            relative_score = max(0.0, min(100.0, relative_score))

    # Absolute cap penalty
    cap = config.price_cap_czk
    penalty_rate = config.price_penalty_per_million_over
    if price_total > cap:
        over = price_total - cap
        millions_over = over / 1_000_000
        penalty = millions_over * penalty_rate
        relative_score = max(0.0, relative_score - penalty)

    return round(relative_score, 1)


def score_room_count(size_category: str, config: ScoringConfig) -> Optional[float]:
    """Score room count from config lookup."""
    if not size_category:
        return None
    return float(config.room_scores.get(size_category, 50))


def score_property_type(garden_present: Optional[bool], config: ScoringConfig) -> float:
    """Score apartment type: with garden > without."""
    if garden_present:
        return float(config.type_scores.get("apartment_with_garden", 70))
    return float(config.type_scores.get("apartment_without_garden", 40))


def compute_composite_score(
    dimension_scores: dict[str, Optional[float]],
    weights: dict[str, float],
) -> float:
    """Compute weighted composite score, redistributing null weights.

    If a dimension is None, its weight is redistributed proportionally
    to dimensions that have values.
    """
    available = {k: v for k, v in dimension_scores.items() if v is not None}

    if not available:
        return 0.0

    total_weight = sum(weights.get(k, 0) for k in available)
    if total_weight == 0:
        return 0.0

    score = 0.0
    for dim, val in available.items():
        w = weights.get(dim, 0)
        normalized_w = w / total_weight  # redistribute
        score += val * normalized_w

    return round(score, 1)


_BAD_CONDITIONS = ("před rekonstrukcí", "špatný", "k demolici")


def _f(val) -> Optional[float]:
    """Master CSV cell to float; '', 'nan', None become None."""
    v = pd.to_numeric(val, errors="coerce")
    return None if pd.isna(v) else float(v)


def score_wishes(row, w: WishesConfig) -> tuple[float, list[str], list[str]]:
    """Points for the soft criteria, plus what the listing misses and neutral notes (Czech).

    Unknown values give no points, no penalty and no miss.
    """
    points, misses, notes = 0.0, [], []

    price = _f(row.get("price_total"))
    if w.budget_czk and price and price > w.budget_czk:
        misses.append("nad rozpočet")

    lat, lon = _f(row.get("lat")), _f(row.get("lon"))
    if w.near_point and lat is not None and lon is not None:
        p = w.near_point
        d = distance_m(lat, lon, p.lat, p.lon)
        if d < p.zero_at_m:
            points += p.points * min(1.0, (p.zero_at_m - d) / (p.zero_at_m - p.full_within_m))
            notes.append(f"{p.name} {round(d / 50) * 50} m")

    condition = str(row.get("condition") or "").strip()
    if condition.lower() in _BAD_CONDITIONS:
        points -= w.bad_condition_penalty
        (misses if w.bad_condition_is_miss else notes).append(f"stav: {condition.lower()}")

    if "panel" in str(row.get("building_type") or "").lower():
        points -= w.panel_penalty
        misses.append("panelový dům")

    location = str(row.get("location") or "").lower()
    if w.neighbourhoods and location and not any(n.lower() in location for n in w.neighbourhoods):
        points -= w.other_neighbourhood_penalty
        misses.append("jiná čtvrť")

    if w.no_lift_penalty and str(row.get("elevator") or "").strip().lower() == "ne":
        points -= w.no_lift_penalty
        misses.append("bez výtahu")

    outdoor = str(row.get("outdoor") or "").strip()
    if w.outdoor_bonus and outdoor and outdoor.lower() != "nan":
        points += w.outdoor_bonus
        notes.append(outdoor)

    # The detail lists only the nearest stops, so a missing tram distance is unknown, not a miss.
    metro, tram = _f(row.get("metro_m")), _f(row.get("tram_m"))
    if (w.transit_penalty and metro is not None and tram is not None
            and min(metro, tram) > w.transit_within_m):
        points -= w.transit_penalty
        misses.append("tramvaj i metro dál než 10 min")

    park, shop = _f(row.get("park_m")), _f(row.get("shop_m"))
    if park is not None and park <= w.park_within_m:
        points += w.park_bonus
    if shop is not None and shop <= w.shop_within_m:
        points += w.shop_bonus

    # Agents enter the ground floor as 0 or 1 and a basement as -1. Floor never changes the score;
    # a basement is listed as a miss so it cannot appear under "matches everything".
    floor, total = _f(row.get("floor")), _f(row.get("floors_total"))
    if floor is not None and floor < 0:
        misses.append("suterén")
    elif floor is not None and floor <= 1:
        raised = str(row.get("raised_ground_floor")).lower() == "true"
        notes.append("zvýšené přízemí" if raised else "přízemí")
    elif floor is not None and total is not None and total > 1 and floor >= total:
        notes.append("poslední patro")

    return round(points, 1), misses, notes


def score_dataframe(df: pd.DataFrame, config: ScoringConfig) -> pd.DataFrame:
    """Score all properties in the DataFrame.

    Adds/updates columns: price_score, transit_dim,
    room_dim, type_dim, composite_score.
    """
    df = df.copy()

    # Convert numeric columns
    for col in ["price_total", "price_per_sqm", "size_sqm"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    df["garden_present"] = df["garden_present"].map(
        {"True": True, "False": False, "": None, True: True, False: False}
    )

    all_prices_per_sqm = df["price_per_sqm"].dropna()

    scores = []
    for _, row in df.iterrows():
        price_s = score_price_attractiveness(
            price_total=row["price_total"] if pd.notna(row["price_total"]) else None,
            price_per_sqm=row["price_per_sqm"] if pd.notna(row["price_per_sqm"]) else None,
            all_prices_per_sqm=all_prices_per_sqm,
            config=config,
        )

        transit_s = float(config.transit.prague_score)  # every listing is in Prague

        room_s = score_room_count(str(row.get("size_category", "")), config)

        type_s = score_property_type(row.get("garden_present"), config)

        dims = {
            "price_attractiveness": price_s,
            "transit": transit_s,
            "room_count": room_s,
            "property_type": type_s,
        }

        composite = compute_composite_score(dims, config.weights)

        entry = {
            "price_score": price_s,
            "transit_dim": transit_s,
            "room_dim": room_s,
            "type_dim": type_s,
            "composite_score": composite,
        }
        if config.wishes:  # price score plus wish points replaces the weighted model
            points, misses, notes = score_wishes(row, config.wishes)
            entry.update(
                composite_score=round(max(0.0, (50.0 if price_s is None else price_s) + points), 1),
                wish_points=points, wish_misses="; ".join(misses), wish_notes="; ".join(notes),
                miss_count=len(misses),
            )
        scores.append(entry)

    score_df = pd.DataFrame(scores)
    for col in score_df.columns:
        df[col] = score_df[col].values

    return df


def identify_outliers(df: pd.DataFrame, top_n: int = 10) -> pd.DataFrame:
    """Identify top outlier properties by composite score.

    Returns top N properties sorted by composite score descending.
    """
    scored = df[pd.to_numeric(df["composite_score"], errors="coerce").notna()].copy()
    scored["composite_score"] = pd.to_numeric(scored["composite_score"])
    scored = scored.sort_values("composite_score", ascending=False)
    return scored.head(top_n)


def identify_categorized_picks(
    df: pd.DataFrame,
    top_n: int = 10,
    per_category: int = 5,
) -> dict[str, pd.DataFrame]:
    """Pick listings for the three report sections; each listing appears once.

    - "top_composite": top N by composite score
    - "best_value": top per_category by price score (cheapest per m2)
    - "largest": top per_category by usable area
    """
    scored = df.copy()
    for col in ["composite_score", "price_score", "size_sqm"]:
        scored[col] = pd.to_numeric(scored[col], errors="coerce") if col in scored else pd.Series(dtype=float)
    scored = scored[scored["composite_score"].notna()]
    # Same property posted by several agents differs only in URL/ID.
    scored = scored.drop_duplicates(subset=["location", "price_total", "size_sqm"])

    top = scored.sort_values("composite_score", ascending=False).head(top_n)
    seen = set(top["property_id"])

    val = scored[~scored["property_id"].isin(seen)].sort_values("price_score", ascending=False).head(per_category)
    seen.update(val["property_id"])

    big = scored[~scored["property_id"].isin(seen)].sort_values("size_sqm", ascending=False).head(per_category)

    return {"top_composite": top, "best_value": val, "largest": big}


def identify_wish_picks(
    df: pd.DataFrame, max_misses: int = 2, top_n: int = 10, near_n: int = 5,
) -> dict[str, pd.DataFrame]:
    """Report sections for profiles with wishes.

    - "matches_all": top N by score among listings that miss nothing
    - "worth_considering": top near_n by score among listings missing 1..max_misses wishes
    """
    scored = df.copy()
    for col in ["composite_score", "miss_count", "size_sqm"]:
        scored[col] = pd.to_numeric(scored[col], errors="coerce") if col in scored else pd.Series(dtype=float)
    scored = scored[scored["composite_score"].notna()]
    scored = scored.drop_duplicates(subset=["location", "price_total", "size_sqm"])
    scored = scored.sort_values("composite_score", ascending=False)
    misses = scored["miss_count"].fillna(0)
    return {
        "matches_all": scored[misses == 0].head(top_n),
        "worth_considering": scored[(misses >= 1) & (misses <= max_misses)].head(near_n),
    }
