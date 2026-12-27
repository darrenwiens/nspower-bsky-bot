"""Unit tests for the NS Power Bluesky DM Outage Bot."""

from __future__ import annotations

import logging
import unittest
from datetime import datetime, timezone

from src.bot import run_once
from src.bsky_dm import IncomingDM
from src.geo import (
    decode_polyline,
    haversine_km,
    is_in_nova_scotia,
    parse_coordinates,
    point_in_polygon,
)
from src.nspower import Outage
from src.state_store import (
    EncryptedGistStateStore,
    InMemoryStateStore,
    generate_encryption_key,
)


class FakeNSPowerClient:
    def __init__(self, directory: str, outages: dict[str, Outage]) -> None:
        self.directory = directory
        self.outages = outages

    def get_current_directory(self) -> str:
        return self.directory

    def fetch_outages(self, directory: str | None = None) -> tuple[str, dict[str, Outage]]:
        return self.directory, self.outages


class FakeDMClient:
    def __init__(self, incoming: list[IncomingDM] | None = None) -> None:
        self.incoming = list(incoming or [])
        self.sent: list[tuple[str, str]] = []

    def fetch_new_messages(
        self, convo_cursors: dict[str, str]
    ) -> tuple[list[IncomingDM], dict[str, str]]:
        cursors = dict(convo_cursors)
        for dm in self.incoming:
            cursors[dm.convo_id] = dm.message_id
        msgs = list(self.incoming)
        self.incoming.clear()
        return msgs, cursors

    def send_dm(self, convo_id: str, text: str) -> None:
        self.sent.append((convo_id, text))


class TestGeo(unittest.TestCase):
    def test_decode_polyline_live_windsor_point(self) -> None:
        pts = decode_polyline("opirGnklfK")
        self.assertEqual(len(pts), 1)
        lat, lon = pts[0]
        self.assertTrue(is_in_nova_scotia(lat, lon))

    def test_point_in_polygon(self) -> None:
        square = [
            (44.60, -63.65),
            (44.60, -63.55),
            (44.70, -63.55),
            (44.70, -63.65),
        ]
        self.assertTrue(point_in_polygon(44.65, -63.60, square))
        self.assertFalse(point_in_polygon(44.80, -63.60, square))

    def test_parse_coordinates_variants(self) -> None:
        self.assertEqual(parse_coordinates("44.6488, -63.5752"), (44.6488, -63.5752, 2.0))
        self.assertEqual(parse_coordinates("44.6488 -63.5752 5km"), (44.6488, -63.5752, 5.0))
        self.assertEqual(
            parse_coordinates("https://www.google.com/maps/@44.6488,-63.5752,15z"),
            (44.6488, -63.5752, 2.0),
        )
        self.assertEqual(
            parse_coordinates("https://maps.apple.com/?ll=44.6488,-63.5752&q=Home"),
            (44.6488, -63.5752, 2.0),
        )
        self.assertIsNone(parse_coordinates("hello there"))

    def test_haversine(self) -> None:
        # Halifax to Dartmouth is roughly ~2-3 km
        d = haversine_km(44.6488, -63.5752, 44.6652, -63.5677)
        self.assertGreater(d, 1.0)
        self.assertLess(d, 3.0)


class TestEncryptionRoundTrip(unittest.TestCase):
    def test_fernet_encrypt_decrypt(self) -> None:
        key = generate_encryption_key()
        store = EncryptedGistStateStore("fake-gist", "fake-token", key)
        sample = {
            "version": 1,
            "last_directory": "2026_12_25_15_00_00",
            "convo_cursors": {"convo_secret_id": "m1"},
            "watches": {"convo_secret_id": {"lat": 44.6488, "lon": -63.5752, "radius_km": 2.0}},
        }
        ciphertext = store.encrypt_state(sample)
        self.assertNotIn("44.6488", ciphertext)
        self.assertNotIn("convo_secret_id", ciphertext)
        self.assertEqual(store.decrypt_state(ciphertext), sample)

    def test_wrong_key_raises(self) -> None:
        k1 = generate_encryption_key()
        k2 = generate_encryption_key()
        s1 = EncryptedGistStateStore("fake-gist", "fake-token", k1)
        s2 = EncryptedGistStateStore("fake-gist", "fake-token", k2)
        ct = s1.encrypt_state({"watches": {}})
        with self.assertRaises(RuntimeError):
            s2.decrypt_state(ct)


class TestBotLifecycle(unittest.TestCase):
    def _sample_outage(
        self,
        etr: str = "2026-12-25T18:00:00-0400",
        cause: str = "High Winds",
        customers: int = 120,
    ) -> Outage:
        poly = [
            (44.64, -63.59),
            (44.64, -63.56),
            (44.66, -63.56),
            (44.66, -63.59),
        ]
        return Outage(
            key="2026-12-25T14:00:00-0400|44.649|-63.575",
            lat=44.649,
            lon=-63.575,
            polygons=[poly],
            start="2026-12-25T14:00:00-0400",
            etr=etr,
            cause=cause,
            customers=customers,
            customers_masked=False,
        )

    def test_full_watch_new_update_resolve_and_stop(self) -> None:
        store = InMemoryStateStore()
        now = datetime(2026, 12, 25, 19, 30, tzinfo=timezone.utc)

        # 1. User subscribes when no outage is active
        nsp = FakeNSPowerClient("2026_12_25_15_00_00", {})
        dm = FakeDMClient(
            [IncomingDM("convo-1", "msg-1", "did:plc:user1", "44.6488, -63.5752", "")]
        )
        with self.assertLogs("nspower_bot", level=logging.INFO) as cm:
            run_once(nsp, dm, store, now_utc=now)
        # Ensure zero PII in logs
        joined_logs = "\n".join(cm.output)
        self.assertNotIn("44.6488", joined_logs)
        self.assertNotIn("convo-1", joined_logs)
        self.assertNotIn("did:plc:user1", joined_logs)
        self.assertEqual(len(dm.sent), 1)
        self.assertIn("Location watch saved", dm.sent[0][1])

        # 2. New outage appears covering the watched point
        dm.sent.clear()
        o1 = self._sample_outage()
        nsp = FakeNSPowerClient("2026_12_25_15_10_00", {o1.key: o1})
        run_once(nsp, dm, store, now_utc=now)
        self.assertEqual(len(dm.sent), 1)
        self.assertIn("New NS Power outage", dm.sent[0][1])

        # 3. ETR changes -> update DM sent
        dm.sent.clear()
        o2 = self._sample_outage(etr="2026-12-25T20:00:00-0400")
        nsp = FakeNSPowerClient("2026_12_25_15_20_00", {o2.key: o2})
        run_once(nsp, dm, store, now_utc=now)
        self.assertEqual(len(dm.sent), 1)
        self.assertIn("Outage update", dm.sent[0][1])
        self.assertIn("ETR:", dm.sent[0][1])

        # 4. Outage disappears for 1st snapshot -> should NOT resolve yet
        dm.sent.clear()
        nsp = FakeNSPowerClient("2026_12_25_15_30_00", {})
        run_once(nsp, dm, store, now_utc=now)
        self.assertEqual(len(dm.sent), 0)

        # 5. Outage still gone on 2nd consecutive snapshot -> resolved DM sent
        nsp = FakeNSPowerClient("2026_12_25_15_40_00", {})
        run_once(nsp, dm, store, now_utc=now)
        self.assertEqual(len(dm.sent), 1)
        self.assertIn("Outage resolved", dm.sent[0][1])

        # 6. User sends 'stop' -> watch removed from state
        dm.sent.clear()
        dm.incoming.append(IncomingDM("convo-1", "msg-2", "did:plc:user1", "stop", ""))
        run_once(nsp, dm, store, now_utc=now)
        self.assertEqual(len(dm.sent), 1)
        self.assertIn("Unsubscribed", dm.sent[0][1])
        self.assertEqual(store.load()["watches"], {})


if __name__ == "__main__":
    unittest.main()
