"""Sign-in tokens for the daily playlist pass, kept across restarts.

The pass writes each playlist as its owner, so it needs the Subsonic token
that owner signed in with. Held in memory only, every restart - an update, a
crash, a power cut - quietly stopped the pass until that person happened to
sign in again: "Top 50 · 30 days" stood still from 4 to 7 December 2026.

The tokens are stored encrypted with the server's secret key, so the file on
its own gives nothing away. The password itself is still never stored.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from .navidrome import Credentials


class CredentialVault:
    def __init__(self, path: Path, secret: str):
        self.path = path
        key = hashlib.sha256(b"rotation-vault:" + secret.encode("utf-8")).digest()
        self._fernet = Fernet(base64.urlsafe_b64encode(key))

    def load(self) -> dict[str, Credentials]:
        try:
            stored = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        found: dict[str, Credentials] = {}
        for user_id, sealed in stored.items():
            try:
                fields = json.loads(self._fernet.decrypt(sealed.encode("ascii")))
                found[user_id] = Credentials(fields["u"], fields["s"], fields["t"])
            except (InvalidToken, ValueError, KeyError, TypeError):
                # Sealed with another key (ROTATION_SECRET_KEY changed): that
                # person simply signs in once more.
                continue
        return found

    def save(self, credentials: dict[str, Credentials]) -> None:
        sealed = {
            user_id: self._fernet.encrypt(json.dumps(
                {"u": c.user_name, "s": c.salt, "t": c.token}).encode("utf-8")).decode("ascii")
            for user_id, c in credentials.items()
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w",
                  encoding="utf-8") as handle:
            json.dump(sealed, handle)
        os.replace(tmp, self.path)
