"""Hard listing rules: every source passes through here before it reaches the master CSV.

Rules: Prague city (text match on location/district); apartment; 79+ m2;
3+kk or larger; 9.0-13.5M CZK; not panel.
"""

import logging
import re
from typing import Optional

import pandas as pd

from src.config import SearchConfig
from src.storage import PropertyRecord

logger = logging.getLogger(__name__)

# "Praha", "Praha 8", "Praha 9 - Kyje"; not "Praha-východ" / "okres Praha-západ".
_PRAHA_RE = re.compile(r"\bPraha(?![-\s]*(?:východ|západ))\b", re.IGNORECASE)
_ROOMS_RE = re.compile(r"^(\d+)\s*\+")


def is_prague(location: str, district: str) -> bool:
    """True for listings inside Prague city limits."""
    return bool(_PRAHA_RE.search(f"{district} | {location}"))


def _fail_reason(rec: PropertyRecord, cfg: SearchConfig) -> str:
    """Return why a record breaks a rule, or "" when it passes all of them."""
    if rec.property_type != "apartment":
        return "type"
    if rec.size_sqm is None or rec.size_sqm < cfg.min_area_sqm:
        return "area"
    if cfg.max_area_sqm and rec.size_sqm > cfg.max_area_sqm:
        return "area"
    rooms = _ROOMS_RE.match(rec.size_category or "")
    if rooms and int(rooms.group(1)) < cfg.min_rooms:
        return "disposition"
    # Price on request (None) is kept: it cannot be judged, and the agent may still fit.
    if rec.price_total is not None and not (cfg.price_min_czk <= rec.price_total <= cfg.price_ceiling):
        return "price"
    if not cfg.allow_panel and "panel" in (rec.building_type or "").lower():
        return "panel"
    if cfg.districts and (rec.district or "").strip() not in cfg.districts:
        return "region"
    return "" if is_prague(rec.location, rec.district) else "region"


def passes_rules(rec: PropertyRecord, cfg: SearchConfig) -> bool:
    """True when the record satisfies every hard rule."""
    return _fail_reason(rec, cfg) == ""


def filter_records(
    records: list[PropertyRecord], cfg: SearchConfig, log_drops: bool = False,
) -> list[PropertyRecord]:
    """Keep records passing all hard rules; log drop counts, and with log_drops each location drop."""
    kept, dropped = [], {}
    for rec in records:
        reason = _fail_reason(rec, cfg)
        if reason == "region" and log_drops:
            logger.info("Dropped region: %s", rec.location)
        if reason:
            dropped[reason] = dropped.get(reason, 0) + 1
        else:
            kept.append(rec)
    if dropped:
        logger.info("Rules: kept %d, dropped %s", len(kept), dropped)
    return kept


def _num(val) -> Optional[float]:
    """CSV string to float; '', 'nan', 'None' become None."""
    v = pd.to_numeric(val, errors="coerce")
    return None if pd.isna(v) else float(v)


def filter_master(df: pd.DataFrame, cfg: SearchConfig) -> pd.DataFrame:
    """Keep master rows that pass the hard rules; the rules stay in _fail_reason."""
    if df.empty:  # df[[]] would select columns, not rows
        return df
    keep = [passes_rules(PropertyRecord(
        property_type=str(r["property_type"]), size_category=str(r["size_category"]),
        size_sqm=_num(r["size_sqm"]), price_total=_num(r["price_total"]),
        building_type=str(r["building_type"]), location=str(r["location"]), district=str(r["district"]),
    ), cfg) for r in df.to_dict("records")]
    logger.info("Master: kept %d of %d rows", sum(keep), len(keep))
    return df[keep].reset_index(drop=True)
