"""CLI entrypoint for the NS Power Bluesky DM Outage Bot."""

from __future__ import annotations

import argparse
import logging
import os
import sys

from src.bot import run_once
from src.bsky_dm import BlueskyDMClient
from src.nspower import NSPowerClient
from src.state_store import EncryptedGistStateStore, generate_encryption_key


def _require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description="NS Power Bluesky Private DM Outage Bot")
    parser.add_argument(
        "--generate-key",
        action="store_true",
        help="Generate a new Fernet STATE_ENCRYPTION_KEY and exit.",
    )
    args = parser.parse_args()

    if args.generate_key:
        print(generate_encryption_key())
        return 0

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    handle = _require_env("BSKY_HANDLE")
    app_password = _require_env("BSKY_APP_PASSWORD")
    gist_id = _require_env("STATE_GIST_ID")
    gist_token = _require_env("STATE_GIST_TOKEN")
    encryption_key = _require_env("STATE_ENCRYPTION_KEY")

    nsp_client = NSPowerClient()
    dm_client = BlueskyDMClient(handle=handle, app_password=app_password)
    store = EncryptedGistStateStore(
        gist_id=gist_id,
        github_token=gist_token,
        encryption_key=encryption_key,
    )

    run_once(nsp_client=nsp_client, dm_client=dm_client, store=store)
    return 0


if __name__ == "__main__":
    sys.exit(main())
