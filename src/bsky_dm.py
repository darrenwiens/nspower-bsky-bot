"""Bluesky Direct Messages client using the official atproto chat proxy."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

MAX_DM_CHARS = 950


@dataclass
class IncomingDM:
    convo_id: str
    message_id: str
    sender_did: str
    text: str
    sent_at: str


class BlueskyDMClient:
    """Polls incoming Bluesky DMs and sends private replies via chat.bsky.convo."""

    def __init__(self, handle: str, app_password: str) -> None:
        from atproto import Client, models

        self._models: Any = models
        self._client = Client()
        self._client.login(handle.strip(), app_password.strip())
        self.bot_did: str = self._client.me.did
        self._dm_client = self._client.with_bsky_chat_proxy()
        self._convo = self._dm_client.chat.bsky.convo

    def fetch_new_messages(
        self, convo_cursors: dict[str, str]
    ) -> tuple[list[IncomingDM], dict[str, str]]:
        """Fetch unread/unseen user messages across all conversations.

        Returns (messages_in_chronological_order, updated_convo_cursors).
        """
        new_cursors = dict(convo_cursors)
        collected: list[IncomingDM] = []

        cursor: Optional[str] = None
        while True:
            params = self._models.ChatBskyConvoListConvos.Params(limit=50, cursor=cursor)
            resp = self._convo.list_convos(params)
            convos = resp.convos or []

            for convo in convos:
                convo_id = convo.id
                last_msg = getattr(convo, "last_message", None)
                last_msg_id = getattr(last_msg, "id", None) if last_msg else None
                seen_id = convo_cursors.get(convo_id)

                # Accept incoming message requests automatically so new users get replies
                if getattr(convo, "status", None) == "request":
                    try:
                        self._convo.accept_convo(
                            self._models.ChatBskyConvoAcceptConvo.Data(convo_id=convo_id)
                        )
                    except Exception:
                        pass

                # Fast path: nothing new in this conversation
                if not last_msg_id or last_msg_id == seen_id:
                    continue

                # Fetch recent messages (newest first) until we hit seen_id
                msg_resp = self._convo.get_messages(
                    self._models.ChatBskyConvoGetMessages.Params(convo_id=convo_id, limit=25)
                )
                msgs = msg_resp.messages or []
                unseen_for_convo: list[IncomingDM] = []
                newest_id: Optional[str] = None

                for msg in msgs:
                    msg_id = getattr(msg, "id", None)
                    if not msg_id:
                        continue
                    if newest_id is None:
                        newest_id = msg_id
                    if msg_id == seen_id:
                        break

                    # Skip deleted messages and messages sent by the bot itself
                    text = getattr(msg, "text", None)
                    sender = getattr(msg, "sender", None)
                    sender_did = getattr(sender, "did", "") if sender else ""
                    if text is None or sender_did == self.bot_did:
                        continue

                    # Bluesky clients truncate long URLs in msg.text ("..."),
                    # storing the full URL in msg.facets -> features -> uri.
                    full_text = text.strip()
                    for facet in getattr(msg, "facets", None) or []:
                        for feat in getattr(facet, "features", None) or []:
                            uri = getattr(feat, "uri", None)
                            if uri and uri not in full_text:
                                full_text = f"{full_text} {uri}".strip()

                    unseen_for_convo.append(
                        IncomingDM(
                            convo_id=convo_id,
                            message_id=msg_id,
                            sender_did=sender_did,
                            text=full_text,
                            sent_at=str(getattr(msg, "sent_at", "") or ""),
                        )
                    )

                if newest_id:
                    new_cursors[convo_id] = newest_id

                # Reverse so commands in the same conversation execute oldest -> newest
                unseen_for_convo.reverse()
                collected.extend(unseen_for_convo)

            cursor = getattr(resp, "cursor", None)
            if not cursor or not convos:
                break

        return collected, new_cursors

    def send_dm(self, convo_id: str, text: str) -> None:
        """Send a text DM to a conversation, truncating safely to Bluesky's limit."""
        body = text.strip()
        if len(body) > MAX_DM_CHARS:
            body = body[: MAX_DM_CHARS - 3].rstrip() + "..."
        self._convo.send_message(
            self._models.ChatBskyConvoSendMessage.Data(
                convo_id=convo_id,
                message=self._models.ChatBskyConvoDefs.MessageInput(text=body),
            )
        )
