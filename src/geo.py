"""Straight-line distances: to a point of interest and to the nearest park on a hand-made list."""

import csv
import math
from pathlib import Path
from typing import Optional


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in metres."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6_371_000 * math.asin(math.sqrt(a))


def load_parks(path: str | Path) -> list[tuple[float, float, float]]:
    """(lat, lon, radius_m) per park; a missing file means no park data."""
    path = Path(path)
    if not path.exists():
        return []
    with open(path, newline="") as f:
        return [(float(r["lat"]), float(r["lon"]), float(r["radius_m"])) for r in csv.DictReader(f)]


def nearest_park_m(lat: Optional[float], lon: Optional[float], parks: list[tuple[float, float, float]]) -> Optional[float]:
    """Metres to the edge of the nearest park (0 inside one); None without coordinates or parks."""
    if lat is None or lon is None or not parks:
        return None
    return round(min(max(0.0, distance_m(lat, lon, p[0], p[1]) - p[2]) for p in parks))
