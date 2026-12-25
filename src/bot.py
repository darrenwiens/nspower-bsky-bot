"""Core orchestration for the NS Power private-DM Bluesky outage bot.

IMPORTANT: This bot is designed to run on a public GitHub Actions repository.
NEVER log user handles, DIDs, conversation IDs, DM text, or coordinates.
Only aggregate counts and non-identifying status messages may be printed.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any, Protocol

from src.bsky_dm import IncomingDM
from src.geo import (
    DEFAULT_RADIUS_KM,
    haversine_km,
    is_in_nova_scotia,
    min_distance_to_outage_km,
    parse_coordinates,
    point_in_polygon,
)
from src.nspower import OUTAGE_MAP_URL, Outage, format_nsp_time

logger = logging.getLogger("nspower_bot")

# Require 2 consecutive missing snapshots before declaring an outage resolved
RESOLVE_AFTER_MISSED_POLLS = 2

# Minimum customer count delta before sending a customer-count-only update
CUSTOMER_DELTA_MIN = 10
CUSTOMER_DELTA_RATIO = 0.15

HELP_TEXT = (
    "NS Power Outage Watch Bot (Private DM)\n\n"
    "Commands:\n"
    "• Send coordinates (e.g. 44.6488, -63.5752) or paste a Google/Apple Maps link to watch a location.\n"
    "• Optional fallback radius: 44.6488, -63.5752 3km (default 2km).\n"
    "• Send 'status' to check your watched location right now.\n"
    "• Send 'stop' to unsubscribe and delete your saved coordinates.\n\n"
    "Privacy tip: Your coordinates are stored encrypted and never posted publicly."
)


class OutageFetcher(Protocol):
    def get_current_directory(self) -> str: ...
    def fetch_outages(self, directory: str | None = None) -> tuple[str, dict[str, Outage]]: ...


class DMTransport(Protocol):
    def fetch_new_messages(
        self, convo_cursors: dict[str, str]
    ) -> tuple[list[IncomingDM], dict[str, str]]: ...
    def send_dm(self, convo_id: str, text: str) -> None: ...


class StateStore(Protocol):
    def load(self) -> dict[str, Any]: ...
    def save(self, state: dict[str, Any]) -> None: ...


def match_outages_for_point(
    lat: float,
    lon: float,
    outages: dict[str, Outage],
    fallback_radius_km: float = DEFAULT_RADIUS_KM,
) -> list[tuple[Outage, bool, float]]:
    """Return matching outages as (outage, exact_polygon_hit, distance_km), best first."""
    matches: list[tuple[Outage, bool, float]] = []
    for outage in outages.values():
        in_poly = any(point_in_polygon(lat, lon, poly) for poly in outage.polygons)
        dist = min_distance_to_outage_km(lat, lon, outage.lat, outage.lon, outage.polygons)
        if in_poly or dist <= fallback_radius_km:
            matches.append((outage, in_poly, dist))

    matches.sort(key=lambda item: (not item[1], item[2]))
    return matches


def _find_previous_key(
    outage: Outage, active_tracked: dict[str, dict[str, Any]]
) -> str | None:
    """Match an outage against previously tracked outages, tolerating slight pin drift."""
    if outage.key in active_tracked:
        return outage.key

    if not outage.start:
        return None

    for prev_key, prev in active_tracked.items():
        if prev.get("start") == outage.start:
            plat = prev.get("lat")
            plon = prev.get("lon")
            if plat is not None and plon is not None:
                if haversine_km(outage.lat, outage.lon, float(plat), float(plon)) <= 0.75:
                    return prev_key
    return None


def _detect_changes(prev: dict[str, Any], curr: Outage) -> list[str]:
    """Return human-readable list of meaningful changes between snapshots."""
    changes: list[str] = []

    prev_etr = prev.get("etr") or ""
    if curr.etr != prev_etr:
        changes.append(
            f"ETR: {format_nsp_time(prev_etr)} → {format_nsp_time(curr.etr)}"
        )

    prev_cause = prev.get("cause") or ""
    if curr.cause and curr.cause != prev_cause:
        old_label = prev_cause or "Under investigation"
        changes.append(f"Cause: {old_label} → {curr.cause}")

    prev_crew = prev.get("crew_status") or ""
    if curr.crew_status and curr.crew_status != prev_crew:
        old_label = prev_crew or "Unassigned"
        changes.append(f"Crew status: {old_label} → {curr.crew_status}")

    prev_cust = int(prev.get("customers") or 0)
    prev_masked = bool(prev.get("customers_masked", False))
    delta = abs(curr.customers - prev_cust)
    if (prev_masked != curr.customers_masked) or (
        delta >= CUSTOMER_DELTA_MIN
        and (prev_cust == 0 or (delta / max(prev_cust, 1)) >= CUSTOMER_DELTA_RATIO)
    ):
        old_cust = f"<{prev_cust + 1}" if prev_masked else f"{prev_cust:,}"
        changes.append(f"Customers affected: {old_cust} → {curr.customers_label()}")

    return changes


def _format_outage_block(outage: Outage, in_poly: bool, dist_km: float) -> str:
    match_note = (
        "Inside outage area" if in_poly else f"~{dist_km:.1f} km from your pin"
    )
    lines = [
        f"• Customers affected: {outage.customers_label()}",
        f"• Cause: {outage.cause or 'Under investigation'}",
        f"• Started: {format_nsp_time(outage.start)}",
        f"• Est. restoration: {format_nsp_time(outage.etr)}",
    ]
    if outage.crew_status:
        lines.append(f"• Crew status: {outage.crew_status}")
    lines.append(f"• Match: {match_note}")
    return "\n".join(lines)


def _format_duration(start_raw: str, now_utc: datetime) -> str:
    if not start_raw:
        return ""
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M%z"):
        try:
            start_dt = datetime.strptime(start_raw.strip(), fmt).astimezone(timezone.utc)
            minutes = max(1, int((now_utc - start_dt).total_seconds() // 60))
            hours, rem = divmod(minutes, 60)
            if hours > 0:
                return f" (duration: ~{hours}h {rem}m)"
            return f" (duration: ~{rem}m)"
        except ValueError:
            continue
    return ""


def run_once(
    nsp_client: OutageFetcher,
    dm_client: DMTransport,
    store: StateStore,
    now_utc: datetime | None = None,
) -> dict[str, int]:
    """Execute one poll cycle: process DMs, check NS Power outages, send private updates."""
    now = now_utc or datetime.now(timezone.utc)
    state = store.load()
    original_snapshot = json.dumps(state, sort_keys=True)

    stats = {
        "dms_received": 0,
        "dms_sent": 0,
        "watches_active": 0,
        "outages_fetched": 0,
    }

    # 1. Poll incoming Bluesky DMs
    incoming_dms, updated_cursors = dm_client.fetch_new_messages(
        state.get("convo_cursors") or {}
    )
    state["convo_cursors"] = updated_cursors
    stats["dms_received"] = len(incoming_dms)

    # 2. Check NS Power metadata directory; fetch full tiles if directory changed or DMs arrived
    current_dir = nsp_client.get_current_directory()
    dir_changed = current_dir != state.get("last_directory")
    watches: dict[str, dict[str, Any]] = state.setdefault("watches", {})

    need_outages = bool(incoming_dms) or (dir_changed and bool(watches))
    outages: dict[str, Outage] = {}
    if need_outages:
        current_dir, outages = nsp_client.fetch_outages(directory=current_dir)
        stats["outages_fetched"] = len(outages)

    # Track convos that just got an immediate status reply so we don't double-notify in step 4
    replied_this_run: set[str] = set()

    # 3. Process incoming DM commands
    for dm in incoming_dms:
        lower = dm.text.strip().lower()
        convo_id = dm.convo_id

        if lower in ("stop", "unsubscribe", "cancel", "off", "remove"):
            if convo_id in watches:
                del watches[convo_id]
                dm_client.send_dm(
                    convo_id,
                    "🛑 Unsubscribed. Your saved coordinates have been deleted.",
                )
            else:
                dm_client.send_dm(
                    convo_id,
                    "You don't have an active location watch right now.",
                )
            stats["dms_sent"] += 1
            replied_this_run.add(convo_id)
            continue

        if lower in ("help", "?", "hi", "hello", "start"):
            dm_client.send_dm(convo_id, HELP_TEXT)
            stats["dms_sent"] += 1
            replied_this_run.add(convo_id)
            continue

        if lower == "status":
            watch = watches.get(convo_id)
            if not watch:
                dm_client.send_dm(
                    convo_id,
                    "No location saved yet. Send coordinates (e.g. 44.6488, -63.5752) to start watching.",
                )
            else:
                matches = match_outages_for_point(
                    watch["lat"],
                    watch["lon"],
                    outages,
                    watch.get("radius_km", DEFAULT_RADIUS_KM),
                )
                if matches:
                    blocks = [
                        _format_outage_block(o, in_p, d) for o, in_p, d in matches[:3]
                    ]
                    msg = (
                        f"⚡ {len(matches)} active outage(s) near your watched location:\n\n"
                        + "\n\n".join(blocks)
                        + f"\n\nMap: {OUTAGE_MAP_URL}"
                    )
                else:
                    msg = (
                        "✅ No active NS Power outages currently match your watched location.\n"
                        "I'll DM you if one appears. Reply 'stop' anytime to unsubscribe."
                    )
                dm_client.send_dm(convo_id, msg)
            stats["dms_sent"] += 1
            replied_this_run.add(convo_id)
            continue

        parsed = parse_coordinates(dm.text)
        if parsed is None:
            dm_client.send_dm(
                convo_id,
                "I couldn't find coordinates in that message.\n\n" + HELP_TEXT,
            )
            stats["dms_sent"] += 1
            replied_this_run.add(convo_id)
            continue

        lat, lon, radius_km = parsed
        if not is_in_nova_scotia(lat, lon):
            dm_client.send_dm(
                convo_id,
                "Those coordinates appear to be outside Nova Scotia. "
                "Please double-check the order (latitude, longitude — e.g. 44.6488, -63.5752).",
            )
            stats["dms_sent"] += 1
            replied_this_run.add(convo_id)
            continue

        matches = match_outages_for_point(lat, lon, outages, radius_km)
        active_tracked: dict[str, dict[str, Any]] = {}
        for o, _, _ in matches:
            summary = o.to_summary_dict()
            summary["missed_polls"] = 0
            active_tracked[o.key] = summary

        had_existing = convo_id in watches
        watches[convo_id] = {
            "lat": lat,
            "lon": lon,
            "radius_km": radius_km,
            "created_at": now.isoformat(),
            "active_outages": active_tracked,
        }

        header = (
            f"👀 New location watch started — your previous watch has been replaced (fallback radius {radius_km:g} km)."
            if had_existing
            else f"👀 Location watch saved (fallback radius {radius_km:g} km)."
        )

        if matches:
            blocks = [_format_outage_block(o, in_p, d) for o, in_p, d in matches[:3]]
            msg = (
                f"{header}\n\n"
                f"⚡ {len(matches)} active outage(s) right now:\n\n"
                + "\n\n".join(blocks)
                + "\n\nI'll DM you when the ETR/status changes or when power is restored. "
                "Reply 'stop' anytime to unsubscribe.\n"
                f"Map: {OUTAGE_MAP_URL}"
            )
        else:
            msg = (
                f"{header}\n\n"
                "✅ No active NS Power outages at your location right now. "
                "I'll DM you if an outage starts, updates, or resolves.\n"
                "Reply 'status' to check anytime, or 'stop' to unsubscribe."
            )
        dm_client.send_dm(convo_id, msg)
        stats["dms_sent"] += 1
        replied_this_run.add(convo_id)

    # 4. Diff active watches against the latest NS Power snapshot
    if dir_changed and watches:
        for convo_id, watch in watches.items():
            if convo_id in replied_this_run:
                continue

            matches = match_outages_for_point(
                watch["lat"],
                watch["lon"],
                outages,
                watch.get("radius_km", DEFAULT_RADIUS_KM),
            )
            tracked: dict[str, dict[str, Any]] = watch.setdefault("active_outages", {})
            seen_prev_keys: set[str] = set()
            next_tracked: dict[str, dict[str, Any]] = {}
            notifications: list[str] = []

            for outage, in_poly, dist_km in matches:
                prev_key = _find_previous_key(outage, tracked)
                summary = outage.to_summary_dict()
                summary["missed_polls"] = 0

                if prev_key is None:
                    notifications.append(
                        "⚡ New NS Power outage at your watched location:\n"
                        + _format_outage_block(outage, in_poly, dist_km)
                    )
                else:
                    seen_prev_keys.add(prev_key)
                    changes = _detect_changes(tracked[prev_key], outage)
                    if changes:
                        notifications.append(
                            "🔄 Outage update at your watched location:\n"
                            + "\n".join(f"• {c}" for c in changes)
                        )

                next_tracked[outage.key] = summary

            # Check previously active outages that were not matched in this snapshot
            for prev_key, prev in tracked.items():
                if prev_key in seen_prev_keys:
                    continue
                missed = int(prev.get("missed_polls", 0)) + 1
                if missed >= RESOLVE_AFTER_MISSED_POLLS:
                    dur = _format_duration(prev.get("start") or "", now)
                    notifications.append(
                        f"✅ Outage resolved at your watched location{dur}!"
                    )
                else:
                    carried = dict(prev)
                    carried["missed_polls"] = missed
                    next_tracked[prev_key] = carried

            watch["active_outages"] = next_tracked

            if notifications:
                body = "\n\n".join(notifications) + f"\n\nMap: {OUTAGE_MAP_URL}"
                dm_client.send_dm(convo_id, body)
                stats["dms_sent"] += 1

    state["last_directory"] = current_dir
    stats["watches_active"] = len(watches)

    # 5. Save encrypted state only if anything changed
    if json.dumps(state, sort_keys=True) != original_snapshot:
        store.save(state)

    logger.info(
        "Run complete | dir=%s | outages=%d | dms_in=%d | dms_out=%d | watches=%d",
        current_dir,
        stats["outages_fetched"],
        stats["dms_received"],
        stats["dms_sent"],
        stats["watches_active"],
    )
    return stats
