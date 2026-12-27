"""Geospatial helpers: polyline decoding, point-in-polygon, distance, and coordinate parsing."""

from __future__ import annotations

import math
import re
from typing import Iterable, Optional, Sequence, Tuple
from urllib.parse import urlparse

import requests

# Approximate bounding box for Nova Scotia (including Cape Breton & Sable Island margin)
NS_MIN_LAT = 43.2
NS_MAX_LAT = 47.2
NS_MIN_LON = -66.6
NS_MAX_LON = -59.5

DEFAULT_RADIUS_KM = 2.0
MIN_RADIUS_KM = 0.5
MAX_RADIUS_KM = 25.0

# Allowlisted map URL shorteners safe to follow via HTTP redirect
_SHORT_MAP_HOSTS = frozenset({"maps.app.goo.gl", "goo.gl", "g.co", "maps.apple"})
_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)

# Matches optional radius like "3km" or "2.5 km"
_RADIUS_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s*km\b", re.IGNORECASE)

# Matches Google/Apple Maps URL coordinate patterns first.
# Note: !3d<lat>!4d<lon> is the exact place pin; @<lat>,<lon> is the map viewport center.
_URL_COORD_PATTERNS = [
    re.compile(r"!3d(-?\d{1,2}\.\d+)!4d(-?\d{1,3}\.\d+)"),
    re.compile(r"@(-?\d{1,2}\.\d+),\s*(-?\d{1,3}\.\d+)"),
    re.compile(
        r"[?&](?:q|ll|query|coordinate)=(-?\d{1,2}\.\d+)(?:,|%2C)\s*(-?\d{1,3}\.\d+)",
        re.IGNORECASE,
    ),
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


def _expand_short_map_urls(text: str, timeout: int = 10) -> str:
    """Resolve allowlisted short map links (e.g. maps.app.goo.gl) via HTTP redirect."""
    expanded_parts: list[str] = []
    for match in _URL_RE.finditer(text):
        url = match.group(0).rstrip(".,);]")
        host = (urlparse(url).hostname or "").lower()
        if host not in _SHORT_MAP_HOSTS:
            continue
        try:
            with requests.get(
                url,
                allow_redirects=True,
                timeout=timeout,
                stream=True,
                headers={"User-Agent": "nspower-bsky-dm-bot/1.0"},
            ) as resp:
                if resp.url and resp.url != url:
                    expanded_parts.append(resp.url)
        except requests.RequestException:
            continue
    return f"{text} {' '.join(expanded_parts)}".strip() if expanded_parts else text


def _extract_lat_lon(text: str) -> Optional[Tuple[float, float]]:
    for pattern in _URL_COORD_PATTERNS:
        m = pattern.search(text)
        if m:
            return float(m.group(1)), float(m.group(2))

    m = _PLAIN_COORD_RE.search(text)
    if m:
        return float(m.group(1)), float(m.group(2))
    return None


def parse_coordinates(text: str) -> Optional[Tuple[float, float, float]]:
    """Extract (lat, lon, radius_km) from plain text or a Google/Apple Maps URL.

    Supports full Google/Apple Maps links (including !3d/!4d pin coords) and
    shortened share links like maps.app.goo.gl.
    Returns None if no valid coordinate pair is found.
    """
    if not text:
        return None

    coords = _extract_lat_lon(text)
    if coords is None:
        expanded = _expand_short_map_urls(text)
        if expanded != text:
            coords = _extract_lat_lon(expanded)
    if coords is None:
        return None

    lat, lon = coords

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
