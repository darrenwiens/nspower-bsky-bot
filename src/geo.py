"""Geospatial helpers: polyline decoding, point-in-polygon, distance, and coordinate parsing."""

from __future__ import annotations

import math
import re
from typing import Iterable, Optional, Sequence, Tuple

# Approximate bounding box for Nova Scotia (including Cape Breton & Sable Island margin)
NS_MIN_LAT = 43.2
NS_MAX_LAT = 47.2
NS_MIN_LON = -66.6
NS_MAX_LON = -59.5

DEFAULT_RADIUS_KM = 2.0
MIN_RADIUS_KM = 0.5
MAX_RADIUS_KM = 25.0

# Matches optional radius like "3km" or "2.5 km"
_RADIUS_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s*km\b", re.IGNORECASE)

# Matches Google/Apple Maps URL coordinate patterns first
_URL_COORD_PATTERNS = [
    re.compile(r"@(-?\d{1,2}\.\d+),\s*(-?\d{1,3}\.\d+)"),
    re.compile(r"[?&](?:q|ll|query|coordinate)=(-?\d{1,2}\.\d+)(?:,|%2C)\s*(-?\d{1,3}\.\d+)", re.IGNORECASE),
]

# Matches plain "44.6488, -63.5752" or "44.6488 -63.5752"
_PLAIN_COORD_RE = re.compile(r"(-?\d{1,2}\.\d+)\s*[,\s]\s*(-?\d{1,3}\.\d+)")


def decode_polyline(encoded: str, precision: int = 5) -> list[tuple[float, float]]:
    """Decode a Google-encoded polyline string into a list of (lat, lon) tuples."""
    if not encoded:
        return []

    coords: list[tuple[float, float]] = []
    index = 0
    lat = 0
    lon = 0
    factor = 10**precision
    length = len(encoded)

    while index < length:
        for is_lon in (False, True):
            shift = 0
            result = 0
            while index < length:
                b = ord(encoded[index]) - 63
                index += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            delta = ~(result >> 1) if (result & 1) else (result >> 1)
            if is_lon:
                lon += delta
            else:
                lat += delta
        coords.append((lat / factor, lon / factor))

    return coords


def point_in_polygon(lat: float, lon: float, polygon: Sequence[tuple[float, float]]) -> bool:
    """Return True if (lat, lon) lies inside the polygon using ray casting."""
    n = len(polygon)
    if n < 3:
        return False

    inside = False
    j = n - 1
    for i in range(n):
        yi, xi = polygon[i]
        yj, xj = polygon[j]
        intersects = ((yi > lat) != (yj > lat)) and (
            lon < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi
        )
        if intersects:
            inside = not inside
        j = i
    return inside


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance between two (lat, lon) points in kilometers."""
    r = 6371.0088
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def is_in_nova_scotia(lat: float, lon: float) -> bool:
    """Validate that coordinates fall within Nova Scotia's bounding box."""
    return NS_MIN_LAT <= lat <= NS_MAX_LAT and NS_MIN_LON <= lon <= NS_MAX_LON


def parse_coordinates(text: str) -> Optional[Tuple[float, float, float]]:
    """Extract (lat, lon, radius_km) from plain text or a Google/Apple Maps URL.

    Returns None if no valid coordinate pair is found.
    """
    if not text:
        return None

    lat = lon = None
    for pattern in _URL_COORD_PATTERNS:
        m = pattern.search(text)
        if m:
            lat, lon = float(m.group(1)), float(m.group(2))
            break

    if lat is None:
        m = _PLAIN_COORD_RE.search(text)
        if not m:
            return None
        lat, lon = float(m.group(1)), float(m.group(2))

    # Reject impossible coordinates
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None

    radius_km = DEFAULT_RADIUS_KM
    rm = _RADIUS_RE.search(text)
    if rm:
        radius_km = max(MIN_RADIUS_KM, min(MAX_RADIUS_KM, float(rm.group(1))))

    return lat, lon, radius_km


def min_distance_to_outage_km(
    lat: float,
    lon: float,
    outage_lat: float,
    outage_lon: float,
    polygons: Iterable[Sequence[tuple[float, float]]],
) -> float:
    """Compute minimum distance from (lat, lon) to an outage's pin or polygon vertices."""
    best = haversine_km(lat, lon, outage_lat, outage_lon)
    for poly in polygons:
        for plat, plon in poly:
            d = haversine_km(lat, lon, plat, plon)
            if d < best:
                best = d
    return best
