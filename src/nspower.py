"""Client for the Nova Scotia Power StormCenter outage map JSON feeds."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional
from zoneinfo import ZoneInfo

import requests

from src.geo import decode_polyline

BASE_URL = "https://outagemap.nspower.ca/resources/data/external/interval_generation_data"
OUTAGE_MAP_URL = "https://outagemap.nspower.ca/external/default.html"
ROOT_TILES = ("030231", "030233", "030320", "030321", "030322", "030323")
MAX_QUADKEY_DEPTH = 16
HALIFAX_TZ = ZoneInfo("America/Halifax")


@dataclass
class Outage:
    key: str
    lat: float
    lon: float
    polygons: list[list[tuple[float, float]]] = field(default_factory=list)
    start: str = ""
    etr: str = ""
    cause: str = ""
    crew_status: str = ""
    customers: int = 0
    customers_masked: bool = False
    title: str = "Outage"

    def customers_label(self) -> str:
        if self.customers_masked:
            return f"<{self.customers + 1}"
        return f"{self.customers:,}"

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "lat": round(self.lat, 5),
            "lon": round(self.lon, 5),
            "start": self.start,
            "etr": self.etr,
            "cause": self.cause,
            "crew_status": self.crew_status,
            "customers": self.customers,
            "customers_masked": self.customers_masked,
            "title": self.title,
        }


def format_nsp_time(raw: str) -> str:
    """Format an NS Power ISO timestamp (e.g. 2026-12-25T14:30:00-0400) in Halifax local time."""
    if not raw:
        return "Not yet available"
    cleaned = raw.strip()
    # Handle "+0000" / "-0400" offsets cleanly on all Python 3.10+ versions
    for fmt in (
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M%z",
        "%Y-%m-%d %H:%M:%S%z",
    ):
        try:
            dt = datetime.strptime(cleaned, fmt).astimezone(HALIFAX_TZ)
            return dt.strftime("%b %d, %-I:%M %p %Z")
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone(HALIFAX_TZ)
        return dt.strftime("%b %d, %-I:%M %p %Z").strip()
    except ValueError:
        return cleaned


def _parse_outage_item(item: dict[str, Any]) -> Optional[Outage]:
    desc = item.get("desc") or {}
    if desc.get("cluster"):
        return None

    geom = item.get("geom") or {}
    points = geom.get("p") or []
    areas = geom.get("a") or []

    polygons = [poly for poly in (decode_polyline(a) for a in areas) if len(poly) >= 3]

    if points:
        decoded_pts = decode_polyline(points[0])
        lat, lon = decoded_pts[0] if decoded_pts else (0.0, 0.0)
    elif polygons:
        ring = polygons[0]
        lat = sum(p[0] for p in ring) / len(ring)
        lon = sum(p[1] for p in ring) / len(ring)
    else:
        return None

    cust_a = desc.get("cust_a") or {}
    customers = int(cust_a.get("val") or 0)
    customers_masked = bool(cust_a.get("masked", False))

    start = str(desc.get("start") or "").strip()
    etr = str(desc.get("etr") or "").strip()
    cause = str(desc.get("cause") or "").strip()
    crew_status = str(desc.get("crew_status") or desc.get("status") or "").strip()
    title = str(item.get("title") or "Outage").strip()

    key = f"{start}|{round(lat, 3):.3f}|{round(lon, 3):.3f}"
    return Outage(
        key=key,
        lat=lat,
        lon=lon,
        polygons=polygons,
        start=start,
        etr=etr,
        cause=cause,
        crew_status=crew_status,
        customers=customers,
        customers_masked=customers_masked,
        title=title,
    )


class NSPowerClient:
    """Fetches active outages from NS Power's StormCenter JSON tiles."""

    def __init__(self, base_url: str = BASE_URL, timeout: int = 15) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "nspower-bsky-dm-bot/1.0"})

    def get_current_directory(self) -> str:
        resp = self.session.get(f"{self.base_url}/metadata.json", timeout=self.timeout)
        resp.raise_for_status()
        directory = resp.json().get("directory")
        if not directory:
            raise ValueError("metadata.json missing 'directory' field")
        return str(directory)

    def fetch_outages(self, directory: Optional[str] = None) -> tuple[str, dict[str, Outage]]:
        if directory is None:
            directory = self.get_current_directory()

        queue = list(ROOT_TILES)
        tiles: dict[str, list[dict[str, Any]]] = {}

        while queue:
            qk = queue.pop(0)
            url = f"{self.base_url}/{directory}/outages/{qk}.json"
            resp = self.session.get(url, timeout=self.timeout)
            if resp.status_code in (403, 404) or not resp.content:
                continue
            resp.raise_for_status()
            items = resp.json().get("file_data") or []
            if not items:
                continue

            # Deeper tiles supersede their parent cluster tile
            if len(qk) > len(ROOT_TILES[0]):
                tiles.pop(qk[:-1], None)

            tiles[qk] = items

            has_cluster = any((it.get("desc") or {}).get("cluster") for it in items)
            if has_cluster and len(qk) < MAX_QUADKEY_DEPTH:
                queue.extend(f"{qk}{i}" for i in range(4))

        outages: dict[str, Outage] = {}
        for items in tiles.values():
            for item in items:
                outage = _parse_outage_item(item)
                if outage is not None:
                    outages[outage.key] = outage

        return directory, outages
