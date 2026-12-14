"""Playlists that follow a rule instead of a moment.

A snapshot of "my top 50 of the last 30 days" is stale the next morning, and
after a fortnight there are five of them and none is right. So Rotation keeps
the rule and rewrites the playlist: the same list stays in place in every
client, and its contents move with the listening.

The playlist lives in Navidrome, written through the Subsonic API with the
user's own credentials. Rotation stores nothing but the rule, so removing it
leaves the playlist behind as an ordinary one.

Each playlist also gets a cover that says what it is (covers.py). Only
Navidrome's own API takes a picture, and that wants a sign-in with the
password - so the covers are given when somebody signs in, and to playlists
made afterwards for as long as that session lasts.
"""

from __future__ import annotations

import threading
import time
from zoneinfo import ZoneInfo

from .navidrome import Credentials, NativeSession, NavidromeUnavailable, Subsonic
from .periods import Range
from .stats import Stats
from .store import PlaylistRule, PlaylistRules
from .vault import CredentialVault

# How many songs a period is worth. A week does not hold fifty favourites;
# a month does, and a quarter or more deserves a proper hundred.
SIZES = {"7d": 25, "30d": 50, "90d": 100, "year": 100, "all": 100}
DEFAULT_SIZE = 50

# Every managed playlist carries this, so it is recognisable in Navidrome
# among the ones the user made themselves.
PREFIX = "Rotation"

# The playlist shows up in Navidrome, not in Rotation, so its name and note
# have to carry their own language – the client's, remembered with the rule.
PERIODS = {
    "de": {"7d": "7 Tage", "30d": "30 Tage", "90d": "90 Tage",
           "year": "Dieses Jahr", "all": "Gesamt"},
    "en": {"7d": "7 days", "30d": "30 days", "90d": "90 days",
           "year": "This year", "all": "All time"},
}
COMMENT = {
    "de": "Wird automatisch von Rotation gepflegt.",
    "en": "Kept up to date automatically by Rotation.",
}

# The recap's keepsake: one year's hundred songs, in order, written once.
#
# Everything else here follows a rule and is rewritten daily. This one must
# not be: a year's list is worth having precisely because it stops. It is
# stored as a rule all the same, so that pressing the button twice rewrites
# the same playlist instead of leaving a second one behind - but the daily
# pass skips it, and it stays out of the managed list in the interface.
WRAPPED_PREFIX = "wrapped:"
WRAPPED_SIZE = 100
WRAPPED_NAME = {
    "de": "Deine Top-Songs {year}",
    "en": "Your Top Songs {year}",
}
WRAPPED_COMMENT = {
    "de": "Deine meistgehörten Songs {year}, der Reihe nach – von Rotation.",
    "en": "Your most played songs of {year}, in order – by Rotation.",
}


def wrapped_key(year: int) -> str:
    return f"{WRAPPED_PREFIX}{year}"


def is_wrapped(range_key: str) -> bool:
    return range_key.startswith(WRAPPED_PREFIX)


def wrapped_year(range_key: str) -> int | None:
    if not is_wrapped(range_key):
        return None
    tail = range_key[len(WRAPPED_PREFIX):]
    return int(tail) if tail.isdigit() else None


def period_key(range_key: str) -> str:
    """The period a rule is about. A recap key carries its own year."""
    year = wrapped_year(range_key)
    return str(year) if year else range_key


def wrapped_name(year: int, lang: str = "en") -> str:
    return WRAPPED_NAME[language(lang)].format(year=year)


def wrapped_comment(year: int, lang: str = "en") -> str:
    return WRAPPED_COMMENT[language(lang)].format(year=year)


def display_name(range_key: str, size: int, lang: str = "en") -> str:
    year = wrapped_year(range_key)
    return wrapped_name(year, lang) if year else name_for(range_key, size, lang)


def display_comment(range_key: str, lang: str = "en") -> str:
    year = wrapped_year(range_key)
    return wrapped_comment(year, lang) if year else comment_for(lang)


def language(code: str | None) -> str:
    return "de" if (code or "").lower().startswith("de") else "en"


def size_for(range_key: str) -> int:
    return SIZES.get(range_key, DEFAULT_SIZE)


def name_for(range_key: str, size: int, lang: str = "en") -> str:
    lang = language(lang)
    period = PERIODS[lang].get(range_key, range_key)
    return f"{PREFIX} · Top {size} · {period}"


def comment_for(lang: str = "en") -> str:
    return COMMENT[language(lang)]


class PlaylistKeeper:
    """Writes the playlists, and comes back to them once a day."""

    # How often a session for pictures is renewed between two daily passes.
    KEEP_SECONDS = 6 * 3600

    def __init__(self, rules: PlaylistRules, stats: Stats, subsonic: Subsonic,
                 tz: ZoneInfo, resolve, log=print,
                 vault: CredentialVault | None = None):
        self.rules = rules
        self.stats = stats
        self.subsonic = subsonic
        self.tz = tz
        # `resolve` turns a range key into a Range for a given user; app.py
        # owns that logic because "all" depends on the first play.
        self.resolve = resolve
        self.log = log
        self.vault = vault
        self._credentials: dict[str, Credentials] = vault.load() if vault else {}
        # Sessions with Navidrome's own API, for the covers. In memory only.
        self._sessions: dict[str, NativeSession] = {}
        self._lock = threading.Lock()

    # -- credentials ------------------------------------------------------
    #
    # A nightly refresh needs to talk to Navidrome without anyone being
    # logged in. The token the user signed in with is kept for exactly that:
    # in memory, and sealed in the vault so a restart does not lose it.

    def remember(self, user_id: str, credentials: Credentials) -> None:
        with self._lock:
            if self._credentials.get(user_id) == credentials:
                return
            self._credentials[user_id] = credentials
            self._seal()
        # Whatever stood still while this sign-in was missing catches up now
        # rather than a day later.
        threading.Thread(target=self.catch_up, args=(user_id,),
                         name="playlists-catch-up", daemon=True).start()

    def forget(self, user_id: str) -> None:
        with self._lock:
            self._sessions.pop(user_id, None)
            if self._credentials.pop(user_id, None) is not None:
                self._seal()

    def _seal(self) -> None:
        if self.vault is None:
            return
        try:
            self.vault.save(dict(self._credentials))
        except OSError as exc:
            self.log(f"playlists: could not store sign-ins – {exc}")

    def credentials(self, user_id: str) -> Credentials | None:
        with self._lock:
            return self._credentials.get(user_id)

    # -- writing ----------------------------------------------------------

    def refresh(self, rule: PlaylistRule,
                credentials: Credentials | None = None) -> int | None:
        """Rewrites one playlist. Returns how many songs it now holds."""
        creds = credentials or self.credentials(rule.user_id)
        if creds is None:
            return None
        rng: Range = self.resolve(rule.user_id, period_key(rule.range_key))
        tracks = self.stats.top_tracks(rule.user_id, rng, rule.size)
        if not tracks:
            return 0
        ids = [track["id"] for track in tracks]
        name = display_name(rule.range_key, rule.size, rule.lang)
        try:
            target = self.target(creds, rule)
            playlist_id = self.subsonic.write_playlist(
                creds, name, ids, target,
                display_comment(rule.range_key, rule.lang))
        except NavidromeUnavailable as exc:
            self.log(f"playlist: Navidrome unreachable – {exc}")
            return None
        if not playlist_id:
            self.log(f"playlist {rule.id}: Navidrome refused the write")
            return None
        self.rules.mark(rule.id, playlist_id, len(ids))
        # Its cover, if a session allows: new, or the name on it has changed.
        self.cover_soon(rule.user_id, rule.id)
        return len(ids)

    # -- covers -----------------------------------------------------------

    def signed_in(self, user_id: str, user_name: str, password: str) -> None:
        """Somebody signed in: the one moment the password is here.

        It buys a session with Navidrome's own API, which is what a playlist
        picture needs, and is then let go of - never stored, like before.
        Runs beside the sign-in, which does not wait for it.
        """
        def work() -> None:
            session = NativeSession.sign_in(
                self.subsonic.base_url, user_name, password,
                verify_tls=self.subsonic.verify_tls, timeout=self.subsonic.timeout)
            if session is None:
                return
            with self._lock:
                self._sessions[user_id] = session
            self.give_covers(user_id)

        threading.Thread(target=work, name="playlist-covers", daemon=True).start()

    def cover_soon(self, user_id: str, rule_id: int) -> None:
        with self._lock:
            if user_id not in self._sessions:
                return

        def work() -> None:
            rule = next((r for r in self.rules.of(user_id) if r.id == rule_id), None)
            if rule is not None:
                self.give_cover(rule)

        threading.Thread(target=work, name="playlist-cover", daemon=True).start()

    def give_covers(self, user_id: str) -> None:
        for rule in self.rules.of(user_id):
            try:
                self.give_cover(rule)
            except Exception as exc:                       # noqa: BLE001
                self.log(f"playlist {rule.id}: cover failed – {exc}")

    def give_cover(self, rule: PlaylistRule) -> bool:
        """Draws the playlist's cover and hands it to Navidrome.

        A picture somebody uploaded themselves stays: ours is known by the
        hash Navidrome gave it, and only a playlist without a picture or
        still carrying ours gets one - and that only when what is drawn on
        it (the name, the drawing's version) has changed.
        """
        with self._lock:
            session = self._sessions.get(rule.user_id)
        if session is None or not rule.playlist_id:
            return False
        found = session.playlist(rule.playlist_id)
        if found is None:
            self._drop_dead(rule.user_id, session)
            return False
        from . import covers
        name = display_name(rule.range_key, rule.size, rule.lang)
        key = f"{covers.DESIGN}|{name}"
        before = found.get("imageHash") or ""
        if found.get("uploadedImage"):
            if not rule.cover_hash or before != rule.cover_hash:
                return False                       # somebody's own
            if rule.cover_key == key:
                return True
        year = wrapped_year(rule.range_key)
        if year:
            image = covers.year(year, language(rule.lang))
        else:
            label = PERIODS[language(rule.lang)].get(rule.range_key, rule.range_key)
            image = covers.chart(rule.size, rule.range_key, label)
        if not session.set_image(rule.playlist_id, covers.jpeg(image)):
            self._drop_dead(rule.user_id, session)
            self.log(f"playlist {rule.id}: Navidrome did not take the cover")
            return False
        # Navidrome measures the picture a moment after taking it.
        after = ""
        for _ in range(8):
            now = session.playlist(rule.playlist_id) or {}
            after = now.get("imageHash") or ""
            if now.get("uploadedImage") and after and after != before:
                break
            time.sleep(1)
        if not after:
            return False
        self.rules.cover(rule.id, after, key)
        self.log(f"playlist {rule.id}: cover set")
        return True

    def keep_sessions(self) -> None:
        with self._lock:
            sessions = dict(self._sessions)
        for user_id, session in sessions.items():
            session.touch()
            self._drop_dead(user_id, session)

    def _drop_dead(self, user_id: str, session: NativeSession) -> None:
        if session.alive:
            return
        with self._lock:
            if self._sessions.get(user_id) is session:
                del self._sessions[user_id]

    def target(self, creds: Credentials, rule: PlaylistRule) -> str:
        """The playlist to overwrite, or "" for a new one.

        Usually the rule's own. When Navidrome no longer knows that id, every
        write was refused and the playlist silently stood still - "Top 25 ·
        7 days" from 13 September 2026 on. Then the one that is plainly this
        rule's is taken over: the owner's, with Rotation's note and this
        rule's name, and only if there is exactly one.
        """
        mine = self.subsonic.playlists(creds)
        if mine is None:
            return rule.playlist_id
        if rule.playlist_id and any(p["id"] == rule.playlist_id for p in mine):
            return rule.playlist_id
        year = wrapped_year(rule.range_key)
        names = {rule.name}
        notes = set()
        for lang in ("de", "en"):
            names.add(display_name(rule.range_key, rule.size, lang))
            notes.add(display_comment(rule.range_key, lang))
        found = [p for p in mine
                 if p.get("owner") == creds.user_name and p.get("comment") in notes
                 and (p.get("name") in names
                      or (year is None and (p.get("name") or "").startswith(f"{PREFIX} · Top {rule.size} · ")
                          and (p.get("name") or "").removeprefix(f"{PREFIX} · Top {rule.size} · ")
                          in {PERIODS[lang].get(rule.range_key) for lang in PERIODS}))]
        if len(found) == 1:
            self.log(f"playlist {rule.id}: {rule.playlist_id or '–'} is gone, "
                     f"taking over {found[0]['id']} ({found[0]['name']})")
            return found[0]["id"]
        return ""

    def refresh_all(self) -> None:
        for rule in self.rules.all():
            # A recap playlist is a snapshot of a year that is over. Rewriting
            # it daily would quietly rearrange a keepsake.
            if is_wrapped(rule.range_key):
                continue
            if self.credentials(rule.user_id) is None:
                continue
            try:
                count = self.refresh(rule)
            except Exception as exc:                       # noqa: BLE001
                self.log(f"playlist {rule.id}: {exc}")
                continue
            if count is not None:
                self.log(f"playlist {rule.id}: {count} tracks")

    def catch_up(self, user_id: str, older_than: int = 20 * 3600) -> None:
        """Rewrites this user's playlists that missed their daily pass."""
        due = time.time() - older_than
        for rule in self.rules.all():
            if rule.user_id != user_id or is_wrapped(rule.range_key) or rule.updated_at > due:
                continue
            try:
                count = self.refresh(rule)
            except Exception as exc:                       # noqa: BLE001
                self.log(f"playlist {rule.id}: {exc}")
                continue
            if count is not None:
                self.log(f"playlist {rule.id}: {count} tracks (caught up)")

    def start(self, every_seconds: int = 24 * 3600, first_after: int = 300) -> None:
        """A daily pass, in the background, for as long as Rotation runs.

        The first one comes a few minutes after the start: waiting a full day
        meant a server restarted more often than daily never got there.
        """
        def loop() -> None:
            time.sleep(first_after)
            naps = max(round(every_seconds / self.KEEP_SECONDS), 1)
            while True:
                self.refresh_all()
                for _ in range(naps):
                    time.sleep(every_seconds / naps)
                    self.keep_sessions()

        thread = threading.Thread(target=loop, name="playlists", daemon=True)
        thread.start()
