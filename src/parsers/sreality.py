"""Sreality.cz v1 search API client (the v2 /estates API returns 404 since mid-2026).

robots.txt disallows bots; we keep volume low (one filtered apartment query, a
few pages per run) and raise SrealityBlockedError on any non-JSON answer so a
block shows up as a failed GitHub run instead of an empty report.
"""

import logging
import random
import re
import time
from datetime import date, datetime
from typing import Optional

import requests

from src.config import SearchConfig
from src.parsers._shared import normalize_price, parse_size_category, parse_size_sqm
from src.storage import PropertyRecord, generate_property_id

logger = logging.getLogger(__name__)

SREALITY_API_BASE = "https://www.sreality.cz/api/v1"
SREALITY_WEB_BASE = "https://www.sreality.cz"

_MAIN_SEO = {1: "byt", 2: "dum"}
_HOUSE_SUB_SEO = {37: "rodinny", 39: "vila", 54: "vicegeneracni"}


class SrealityBlockedError(RuntimeError):
    """Sreality answered with an error status or non-JSON (block, captcha, API change)."""


def search_params(cfg: SearchConfig) -> dict:
    """Server-side filter params: apartments for sale in Praha."""
    params = {
        "category_type_cb": 1,  # sale
        "category_main_cb": 1,  # apartment
        "category_sub_cb": cfg.apartment_sub_cbs,
        "locality_region_id": cfg.sreality_region_id,
        "price_to": cfg.price_ceiling,
    }
    optional = {
        "building_type": cfg.building_types,
        "price_from": cfg.price_min_czk,
        "usable_area_from": int(cfg.min_area_sqm),
        "usable_area_to": int(cfg.max_area_sqm or 0),
        "locality_district_id": cfg.sreality_district_ids,
        "ownership": cfg.ownership,
    }
    params.update({k: v for k, v in optional.items() if v})
    return params


def fetch_all(
    session: requests.Session,
    params: dict,
    limit: int = 100,
    delay_range: tuple[float, float] = (1.0, 2.0),
) -> list[dict]:
    """Page through /estates/search with offset/limit; raise on block."""
    results: list[dict] = []
    offset = 0
    while True:
        resp = session.get(
            f"{SREALITY_API_BASE}/estates/search",
            params={**params, "limit": limit, "offset": offset},
            timeout=30,
        )
        try:
            if resp.status_code != 200:
                raise ValueError(f"HTTP {resp.status_code}")
            data = resp.json()
            page = data["results"]
            total = data["pagination"]["total"]
            if not isinstance(page, list) or not isinstance(total, int):
                raise ValueError("unexpected payload shape")
        except (ValueError, KeyError, TypeError) as exc:
            raise SrealityBlockedError(f"sreality search failed at offset {offset}: {exc}") from exc

        results.extend(page)
        if not page or len(results) >= total:
            return results
        offset += len(page)
        time.sleep(random.uniform(*delay_range))


def _location(loc: dict) -> str:
    """'Street, Citypart, City' without empty or repeated parts."""
    parts: list[str] = []
    for key in ("street", "citypart", "city"):
        val = (loc.get(key) or "").strip()
        if val and val not in parts:
            parts.append(val)
    return ", ".join(parts)


def _first_image(estate: dict) -> str:
    """First photo as an https link, or "" when the listing has none."""
    images = estate.get("advert_images") or []
    first = images[0] if images and isinstance(images[0], str) else ""
    return f"https:{first}" if first.startswith("//") else first


def _detail_url(estate: dict, main_cb: int) -> str:
    """Detail URL; sreality redirects any locality slug to the canonical one."""
    sub = estate.get("category_sub_cb") or {}
    sub_seo = sub.get("name", "x") if main_cb == 1 else _HOUSE_SUB_SEO.get(sub.get("value"), "x")
    loc = estate.get("locality") or {}
    slug = "-".join(s for s in (loc.get("city_seo_name"), loc.get("citypart_seo_name")) if s) or "x"
    return f"{SREALITY_WEB_BASE}/detail/prodej/{_MAIN_SEO.get(main_cb, 'byt')}/{sub_seo}/{slug}/{estate.get('hash_id')}"


def estate_to_record(estate: dict) -> PropertyRecord:
    """Convert one v1 search result to a PropertyRecord."""
    main_cb = (estate.get("category_main_cb") or {}).get("value", 1)
    name = estate.get("advert_name", "")
    loc = estate.get("locality") or {}
    url = _detail_url(estate, main_cb)

    price = normalize_price(estate.get("price_czk") or 0)
    if price is not None and price <= 1:
        price = None  # sreality uses 0/1 for "price on request"
    size_sqm = parse_size_sqm(name)
    train_m = estate.get("poi_train_distance")

    return PropertyRecord(
        property_id=generate_property_id("sreality", str(estate.get("hash_id"))),  # URL slug can change
        source="sreality",
        url=url,
        property_type="house" if main_cb == 2 else "apartment",
        size_category=(parse_size_category(name) or "") if main_cb == 1 else "",
        size_sqm=size_sqm,
        price_total=price,
        price_per_sqm=round(price / size_sqm, 2) if price and size_sqm else None,
        location=_location(loc),
        district=loc.get("district", ""),
        lat=loc.get("gps_lat"),
        lon=loc.get("gps_lon"),
        distance_to_train_km=round(train_m / 1000, 3) if train_m is not None else None,
        scrape_date=date.today().isoformat(),
        last_updated=datetime.now().isoformat(),
        enrichment_status="done",
        metro_m=estate.get("poi_metro_distance"),
        shop_m=min(shops) if (shops := [d for k in ("poi_shop_distance", "poi_small_shop_distance")
                                        if (d := estate.get(k)) is not None]) else None,
        image_url=_first_image(estate),
    )


_RAISED_RE = re.compile(r"zvýšen\w*\s+přízem", re.IGNORECASE)


def parse_detail(result: dict) -> dict:
    """Fields the search answer lacks, from one /estates/{hash_id} result."""
    def name(key: str) -> str:
        return ((result.get(key) or {}).get("name") or "").strip()

    transport = ((result.get("labels_extended") or {}).get("transport") or {}).get("data") or []
    trams = [t["distance"] for t in transport
             if str(t.get("name", "")).startswith("tram") and t.get("distance") is not None]
    lift = name("elevator").lower()
    outdoor = [cz for key, cz in (("balcony", "balkon"), ("terrace", "terasa"), ("loggia", "lodžie"))
               if result.get(key) is True]
    return {
        "elevator": lift if lift in ("ano", "ne") else "",
        "outdoor": ", ".join(outdoor),
        "floor": result.get("floor_number"),
        "floors_total": result.get("floors"),
        "condition": name("building_condition"),
        "ownership": name("ownership"),
        "building_type": name("building_type"),
        "tram_m": min(trams) if trams else None,
        "raised_ground_floor": bool(_RAISED_RE.search(result.get("advert_description") or "")),
    }


def fetch_detail(session: requests.Session, hash_id: str) -> Optional[dict]:
    """Parsed detail for one listing, or None when it cannot be read."""
    try:
        resp = session.get(f"{SREALITY_API_BASE}/estates/{hash_id}", timeout=30)
        if resp.status_code != 200:
            return None
        return parse_detail(resp.json()["result"])
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return None


def add_details(
    session: requests.Session,
    records: list[PropertyRecord],
    delay_range: tuple[float, float] = (2.0, 4.0),
    max_failures: int = 3,
) -> int:
    """Fill detail fields in place; unread listings keep empty (unknown) values. Returns how many were filled.

    Stops after max_failures unreadable answers in a row: that looks like a block, and the
    search results are still worth keeping.
    """
    filled = failures = 0
    for i, rec in enumerate(records):
        if i:
            time.sleep(random.uniform(*delay_range))
        detail = fetch_detail(session, rec.url.rsplit("/", 1)[-1])
        if detail is None:
            failures += 1
            if failures >= max_failures:
                logger.warning("sreality details: stopping after %d failures in a row", failures)
                break
            continue
        failures = 0
        filled += 1
        for key, val in detail.items():
            setattr(rec, key, val)
    logger.info("sreality details: %d of %d filled", filled, len(records))
    return filled


def scrape_listings(
    session: requests.Session,
    cfg: SearchConfig,
    delay_range: tuple[float, float] = (1.0, 2.0),
) -> list[PropertyRecord]:
    """Fetch the full filtered apartment inventory, deduplicated by hash_id."""
    estates = fetch_all(session, search_params(cfg), delay_range=delay_range)
    logger.info("sreality apartment: %d listings", len(estates))
    if not estates:
        raise SrealityBlockedError("0 apartments in Praha: filter params likely broken")
    seen: set = set()
    records: list[PropertyRecord] = []
    for est in estates:
        if est.get("hash_id") in seen:
            continue
        seen.add(est.get("hash_id"))
        records.append(estate_to_record(est))
    return records
