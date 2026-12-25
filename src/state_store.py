"""Encrypted Secret GitHub Gist state store using Fernet authenticated encryption."""

from __future__ import annotations

import copy
import json
from typing import Any

import requests
from cryptography.fernet import Fernet, InvalidToken

DEFAULT_STATE_FILENAME = "state.enc"
GITHUB_API_BASE = "https://api.github.com"


def default_state() -> dict[str, Any]:
    return {
        "version": 1,
        "last_directory": "",
        "convo_cursors": {},
        "watches": {},
    }


def generate_encryption_key() -> str:
    """Generate a new URL-safe base64 Fernet encryption key."""
    return Fernet.generate_key().decode("ascii")


class EncryptedGistStateStore:
    """Reads and writes AES-encrypted JSON state to a secret GitHub Gist."""

    def __init__(
        self,
        gist_id: str,
        github_token: str,
        encryption_key: str,
        filename: str = DEFAULT_STATE_FILENAME,
        timeout: int = 20,
    ) -> None:
        self.gist_id = gist_id.strip()
        self.filename = filename
        self.timeout = timeout
        self.fernet = Fernet(encryption_key.strip().encode("ascii"))
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {github_token.strip()}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "nspower-bsky-dm-bot/1.0",
            }
        )

    def encrypt_state(self, state: dict[str, Any]) -> str:
        raw = json.dumps(state, separators=(",", ":"), sort_keys=True).encode("utf-8")
        return self.fernet.encrypt(raw).decode("ascii")

    def decrypt_state(self, token_text: str) -> dict[str, Any]:
        cleaned = token_text.strip()
        if not cleaned or cleaned in ("{}", "init", "placeholder"):
            return default_state()
        try:
            plaintext = self.fernet.decrypt(cleaned.encode("ascii"))
        except InvalidToken as exc:
            raise RuntimeError(
                "Failed to decrypt state from Gist. Verify STATE_ENCRYPTION_KEY."
            ) from exc
        data = json.loads(plaintext.decode("utf-8"))
        base = default_state()
        base.update(data)
        return base

    def load(self) -> dict[str, Any]:
        url = f"{GITHUB_API_BASE}/gists/{self.gist_id}"
        resp = self.session.get(url, timeout=self.timeout)
        resp.raise_for_status()
        files = resp.json().get("files") or {}
        file_obj = files.get(self.filename)
        if not file_obj:
            return default_state()

        if file_obj.get("truncated") and file_obj.get("raw_url"):
            raw_resp = self.session.get(file_obj["raw_url"], timeout=self.timeout)
            raw_resp.raise_for_status()
            content = raw_resp.text
        else:
            content = file_obj.get("content") or ""

        return self.decrypt_state(content)

    def save(self, state: dict[str, Any]) -> None:
        encrypted = self.encrypt_state(state)
        url = f"{GITHUB_API_BASE}/gists/{self.gist_id}"
        payload = {"files": {self.filename: {"content": encrypted}}}
        resp = self.session.patch(url, json=payload, timeout=self.timeout)
        resp.raise_for_status()


class InMemoryStateStore:
    """In-memory state store for local testing."""

    def __init__(self, initial: dict[str, Any] | None = None) -> None:
        self._state = copy.deepcopy(initial) if initial is not None else default_state()

    def load(self) -> dict[str, Any]:
        return copy.deepcopy(self._state)

    def save(self, state: dict[str, Any]) -> None:
        self._state = copy.deepcopy(state)
