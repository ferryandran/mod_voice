"""
challenge.py
------------
Replay protection for the VoiceDoor lock.

Speaker verification alone answers "does this sound like the owner?" - it cannot tell
a live person from a loudspeaker playing a recording of that person. In Minecraft,
capturing someone's voice is trivial: proximity chat broadcasts it to everyone nearby.
Without the checks in this module, an attacker records the owner once and replays it
forever.

Two layers, cheapest first:

1. **Challenge nonce** (always on, offline). The door asks for a challenge before it
   will accept audio. Each challenge is single-use and expires, so audio cannot be
   submitted out of band or reused.

2. **Passphrase** (optional, off by default, needs internet for speech-to-text). The
   challenge carries a short random number (e.g. "4 7 2 9") that the player must
   actually say. A recording of the owner saying something else fails, so an attacker
   needs a recording of the owner speaking that exact number - and it is random per
   attempt. It can be switched on/off at runtime (`/voicedoor passphrase on|off`).

Layer 1 also keeps a fingerprint of recently accepted audio, so a byte-identical
resend is rejected even if it arrives with a fresh challenge.

Note on what this does NOT stop: an attacker who can make the owner say the phrase on
demand, or a high-quality voice clone. Those are outside what a Minecraft mod can
reasonably defend against; the goal here is to defeat the realistic attack, which is
replaying captured proximity chat.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import time
import unicodedata
from dataclasses import dataclass, field
from threading import Lock

# Challenge lifetime. Long enough for a player to read the phrase and speak it,
# short enough that a captured challenge id is not useful later.
CHALLENGE_TTL_SECONDS = 45.0

# How long an accepted recording's fingerprint is remembered.
REPLAY_MEMORY_SECONDS = 900.0  # 15 minutes

# Upper bound on tracked state, so a flood of requests cannot grow memory without limit.
MAX_CHALLENGES = 512
MAX_FINGERPRINTS = 4096

# Matching is exact: every digit must be right, in order, with nothing extra.

# Longest numeric password accepted - it has to fit in one recording.
MAX_PASSWORD_DIGITS = 16

# Number of digits in a passphrase. 4 digits = 10,000 combinations per attempt.
PASSPHRASE_DIGIT_COUNT = 4

# Spoken digit words -> digit. Speech-to-text usually returns numerals ("4729" or
# "4 7 2 9"), but sometimes spells them out, so both languages are accepted no matter
# which language the server transcribes in.
DIGIT_WORDS = {
    # Indonesian
    "nol": "0", "kosong": "0", "satu": "1", "dua": "2", "tiga": "3", "empat": "4",
    "lima": "5", "enam": "6", "tujuh": "7", "delapan": "8", "sembilan": "9",
    # English
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
}


class ChallengeError(Exception):
    """Raised when a challenge is unknown, expired, already used, or for another member."""


class ReplayDetectedError(Exception):
    """Raised when the submitted audio was already used for a successful unlock."""


def _normalize_words(text: str) -> list[str]:
    """Lowercase, strip accents and punctuation, split into words.

    Speech-to-text returns things like "Merah, gunung kucing." - we only care which
    words are present, not casing or punctuation.
    """
    decomposed = unicodedata.normalize("NFKD", text.lower())
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return [w for w in re.split(r"[^a-z0-9]+", stripped) if w]


def spoken_digits(text: str) -> str:
    """Pull the digit sequence out of a transcript.

    "4729", "4 7 2 9", "empat tujuh dua sembilan" and "Four, seven... two nine!" all
    become "4729". Words that are neither numerals nor digit words are ignored, so
    filler ("eh", "ya") does not break the sequence. Scale words are skipped the same
    way, so "empat ribu tujuh ratus dua puluh sembilan" still reads as "4729".
    """
    digits: list[str] = []
    for word in _normalize_words(text):
        if word.isdigit():
            digits.append(word)
        elif word in DIGIT_WORDS:
            digits.append(DIGIT_WORDS[word])
    return "".join(digits)


def normalize_password(raw: str) -> str | None:
    """Numeric password -> its digits ("1 2 3 4 5" -> "12345"); "" means off.

    Returns None when the input is not a number (letters, too long), so callers can
    reject it instead of silently dropping the non-digit part.
    """
    text = (raw or "").strip()
    if not text:
        return ""
    if not re.fullmatch(r"[0-9][0-9\s.,-]*", text):
        return None
    digits = re.sub(r"[^0-9]", "", text)
    if not digits or len(digits) > MAX_PASSWORD_DIGITS:
        return None
    return digits


@dataclass
class NumberCheck:
    """Result of checking the spoken digits against the password and/or passphrase."""

    heard: str             # digits pulled from the transcript
    accepted: bool         # exactly what was required - nothing missing, nothing extra
    password_ok: bool
    passphrase_ok: bool


def check_spoken_numbers(transcript: str, password: str, passphrase: str) -> NumberCheck:
    """Exact check of the spoken digits.

    With only one of the two set, the digits heard must equal it exactly
    ("1 2 3 4 5", "12345" and "satu dua tiga empat lima" are all "12345").

    With both set, the player says both in one recording, in either order:
    password then passphrase, or passphrase then password. Nothing else may be
    added - "12345" + "4729" accepts "123454729" or "472912345" and nothing else.

    `password_ok` / `passphrase_ok` say which part was heard (at the start or end of
    the digits), so the player can be told which one was wrong. They do not mean
    acceptance on their own: only `accepted` does.
    """
    heard = spoken_digits(transcript or "")
    if password and passphrase:
        accepted = heard in (password + passphrase, passphrase + password)
        if accepted:
            return NumberCheck(heard, True, True, True)
        if (password + passphrase) in heard or (passphrase + password) in heard:
            # Both were said correctly, but with extra digits around them. Neither part
            # is "wrong", so report both as heard; `accepted` stays False.
            return NumberCheck(heard, False, True, True)
        pw_ok = heard.startswith(password) or heard.endswith(password)
        pp_ok = heard.startswith(passphrase) or heard.endswith(passphrase)
        return NumberCheck(heard, False, pw_ok, pp_ok)
    if password:
        ok = heard == password
        return NumberCheck(heard, ok, ok, True)
    if passphrase:
        ok = heard == passphrase
        return NumberCheck(heard, ok, True, ok)
    return NumberCheck(heard, True, True, True)


def fingerprint(audio_bytes: bytes) -> str:
    """Stable fingerprint of a recording (used for exact-replay detection)."""
    return hashlib.sha256(audio_bytes).hexdigest()


@dataclass
class Challenge:
    """One outstanding unlock attempt."""

    challenge_id: str
    member: str
    words: list[str]
    created_at: float
    language: str = "id-ID"
    used: bool = False

    @property
    def phrase(self) -> str:
        return " ".join(self.words)

    def is_expired(self, now: float | None = None) -> bool:
        return (now or time.monotonic()) - self.created_at > CHALLENGE_TTL_SECONDS

    def as_dict(self) -> dict:
        return {
            "challenge_id": self.challenge_id,
            "member": self.member,
            "phrase": self.phrase,
            "words": list(self.words),
            "language": self.language,
            "expires_in": round(CHALLENGE_TTL_SECONDS, 1),
        }


@dataclass
class ChallengeManager:
    """Thread-safe store of outstanding challenges and recent audio fingerprints.

    A single instance is shared by all Flask worker threads, so every mutation happens
    under `_lock`.
    """

    require_passphrase: bool = False
    language: str = "id-ID"
    _challenges: dict[str, Challenge] = field(default_factory=dict)
    _fingerprints: dict[str, float] = field(default_factory=dict)
    _lock: Lock = field(default_factory=Lock)

    # -- housekeeping ------------------------------------------------------
    def _prune(self, now: float) -> None:
        """Drop expired challenges and stale fingerprints. Caller must hold the lock."""
        for key in [k for k, c in self._challenges.items() if c.used or c.is_expired(now)]:
            del self._challenges[key]
        for key in [k for k, t in self._fingerprints.items() if now - t > REPLAY_MEMORY_SECONDS]:
            del self._fingerprints[key]

        # Hard caps: if something is hammering the endpoint, discard the oldest entries
        # rather than letting the dicts grow forever.
        if len(self._challenges) > MAX_CHALLENGES:
            for key, _ in sorted(self._challenges.items(), key=lambda kv: kv[1].created_at)[
                : len(self._challenges) - MAX_CHALLENGES
            ]:
                del self._challenges[key]
        if len(self._fingerprints) > MAX_FINGERPRINTS:
            for key, _ in sorted(self._fingerprints.items(), key=lambda kv: kv[1])[
                : len(self._fingerprints) - MAX_FINGERPRINTS
            ]:
                del self._fingerprints[key]

    # -- issuing -----------------------------------------------------------
    def issue(self, member: str, digit_count: int = PASSPHRASE_DIGIT_COUNT) -> Challenge:
        """Create a single-use challenge for `member`.

        With the passphrase on, `words` holds one digit per entry, so `phrase` reads
        "4 7 2 9" - spaced so the player says the digits one by one.
        """
        words: list[str] = []
        if self.require_passphrase:
            words = [str(secrets.randbelow(10)) for _ in range(max(1, digit_count))]
        now = time.monotonic()
        challenge = Challenge(
            challenge_id=secrets.token_urlsafe(16),
            member=member,
            words=words,
            created_at=now,
            language=self.language,
        )
        with self._lock:
            # Insert first, then prune: pruning before the insert would let the dict
            # reach MAX + 1. The new entry has the newest timestamp, so the cap never
            # evicts the challenge we are about to return.
            self._challenges[challenge.challenge_id] = challenge
            self._prune(now)
        return challenge

    # -- redeeming ---------------------------------------------------------
    def take(self, challenge_id: str, member: str) -> Challenge:
        """Consume a challenge, marking it used so it cannot be replayed.

        Raises:
            ChallengeError: unknown, expired, already used, or issued for another member.
        """
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            challenge = self._challenges.get(challenge_id)
            if challenge is None:
                raise ChallengeError("Challenge tidak dikenal atau sudah kedaluwarsa.")
            if challenge.used:
                raise ChallengeError("Challenge sudah dipakai.")
            if challenge.is_expired(now):
                del self._challenges[challenge_id]
                raise ChallengeError("Challenge kedaluwarsa, coba lagi.")
            if challenge.member.lower() != member.strip().lower():
                raise ChallengeError("Challenge diterbitkan untuk member lain.")
            challenge.used = True
            del self._challenges[challenge_id]
        return challenge

    # -- replay ------------------------------------------------------------
    def check_not_replayed(self, audio_bytes: bytes) -> str:
        """Raise if this exact recording was already accepted. Returns its fingerprint.

        Call this *before* verifying; call `remember` only after a successful unlock so
        a failed attempt does not burn the fingerprint.
        """
        digest = fingerprint(audio_bytes)
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            if digest in self._fingerprints:
                raise ReplayDetectedError(
                    "Rekaman ini sudah pernah dipakai untuk membuka pintu (indikasi replay)."
                )
        return digest

    def remember(self, digest: str) -> None:
        """Record a fingerprint as spent."""
        now = time.monotonic()
        with self._lock:
            self._fingerprints[digest] = now
            self._prune(now)   # after the insert, so the cap is a real upper bound

    # -- passphrase --------------------------------------------------------
    def passphrase_matches(self, challenge: Challenge, transcript: str) -> bool:
        """True only if the digits heard are exactly the challenge number."""
        if not challenge.words:
            return True
        return spoken_digits(transcript) == "".join(challenge.words)

    # -- diagnostics -------------------------------------------------------
    def stats(self) -> dict:
        with self._lock:
            return {
                "require_passphrase": self.require_passphrase,
                "language": self.language,
                "outstanding_challenges": len(self._challenges),
                "remembered_recordings": len(self._fingerprints),
                "challenge_ttl_seconds": CHALLENGE_TTL_SECONDS,
                "replay_memory_seconds": REPLAY_MEMORY_SECONDS,
            }
