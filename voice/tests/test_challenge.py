"""Tests for replay protection - the layer that stops a recorded voice being reused."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import challenge as ch  # noqa: E402
from src.challenge import ChallengeError, ChallengeManager, ReplayDetectedError  # noqa: E402


def test_challenge_is_single_use():
    mgr = ChallengeManager()
    issued = mgr.issue("Budi")

    taken = mgr.take(issued.challenge_id, "Budi")
    assert taken.challenge_id == issued.challenge_id

    with pytest.raises(ChallengeError):
        mgr.take(issued.challenge_id, "Budi")


def test_challenge_is_bound_to_its_member():
    mgr = ChallengeManager()
    issued = mgr.issue("Budi")
    with pytest.raises(ChallengeError, match="member lain"):
        mgr.take(issued.challenge_id, "Ani")


def test_challenge_member_match_ignores_case_and_padding():
    mgr = ChallengeManager()
    issued = mgr.issue("Budi")
    assert mgr.take(issued.challenge_id, "  budi ").member == "Budi"


def test_unknown_challenge_is_rejected():
    mgr = ChallengeManager()
    with pytest.raises(ChallengeError):
        mgr.take("not-a-real-id", "Budi")


def test_expired_challenge_is_rejected(monkeypatch):
    monkeypatch.setattr(ch, "CHALLENGE_TTL_SECONDS", 0.05)
    mgr = ChallengeManager()
    issued = mgr.issue("Budi")
    time.sleep(0.08)
    with pytest.raises(ChallengeError, match="kedaluwarsa"):
        mgr.take(issued.challenge_id, "Budi")


def test_identical_audio_is_rejected_after_being_remembered():
    mgr = ChallengeManager()
    audio = b"RIFF....fake wav payload...."

    digest = mgr.check_not_replayed(audio)   # first time: fine
    mgr.remember(digest)

    with pytest.raises(ReplayDetectedError):
        mgr.check_not_replayed(audio)


def test_failed_attempt_does_not_burn_the_fingerprint():
    """A rejected attempt must stay replayable, or one failed try would lock the
    owner out of ever using that recording again."""
    mgr = ChallengeManager()
    audio = b"some audio"
    mgr.check_not_replayed(audio)           # verification would fail here...
    mgr.check_not_replayed(audio)           # ...so the same bytes are still allowed


def test_different_audio_is_not_confused():
    mgr = ChallengeManager()
    mgr.remember(mgr.check_not_replayed(b"audio one"))
    assert mgr.check_not_replayed(b"audio two")  # no exception


def test_passphrase_is_skipped_when_not_required():
    mgr = ChallengeManager(require_passphrase=False)
    issued = mgr.issue("Budi")
    assert issued.words == []
    assert mgr.passphrase_matches(issued, "apa saja")


def test_passphrase_is_off_by_default():
    assert ChallengeManager().issue("Budi").words == []


def test_passphrase_digits_are_issued_when_required():
    mgr = ChallengeManager(require_passphrase=True)
    issued = mgr.issue("Budi")
    assert len(issued.words) == ch.PASSPHRASE_DIGIT_COUNT
    assert all(len(w) == 1 and w.isdigit() for w in issued.words)
    assert issued.phrase == " ".join(issued.words)


def test_passphrase_can_be_toggled_at_runtime():
    mgr = ChallengeManager()
    mgr.require_passphrase = True
    assert mgr.issue("Budi").words
    mgr.require_passphrase = False
    assert mgr.issue("Budi").words == []


def _fixed(words: list[str]) -> ch.Challenge:
    return ch.Challenge(challenge_id="x", member="Budi", words=words, created_at=0.0)


@pytest.mark.parametrize("transcript", [
    "4 7 2 9",
    "4729",
    "4.729",
    "47 29",
    "empat tujuh dua sembilan",
    "Four, seven... two nine!",
    "eh, 4 7 2 9 ya",
    "empat ribu tujuh ratus dua puluh sembilan",
])
def test_passphrase_accepts_the_number_however_it_is_transcribed(transcript):
    mgr = ChallengeManager(require_passphrase=True)
    assert mgr.passphrase_matches(_fixed(["4", "7", "2", "9"]), transcript)


def test_passphrase_accepts_exact_transcript_of_issued_phrase():
    mgr = ChallengeManager(require_passphrase=True)
    issued = mgr.issue("Budi")
    assert mgr.passphrase_matches(issued, issued.phrase)


@pytest.mark.parametrize("transcript", [
    "selamat pagi semuanya",   # no digits at all
    "1 3 5 8",                 # different number
    "9 2 7 4",                 # right digits, wrong order
    "4 7 3 9",                 # one digit wrong
    "7 2 9",                   # one digit missing
    "4 7 2 9 9",               # one digit extra
    "0 1 2 3 4 7 2 9 5 6",     # buried in a long run
])
def test_passphrase_must_be_exactly_right(transcript):
    mgr = ChallengeManager(require_passphrase=True)
    assert not mgr.passphrase_matches(_fixed(["4", "7", "2", "9"]), transcript)


def test_spoken_digits_ignores_non_number_words():
    assert ch.spoken_digits("kopdes jaya, satu dua tiga") == "123"


# ---------------------------------------------------------------------------
# Numeric password
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("raw, expected", [
    ("21072025", "21072025"),
    ("1 2 3 4 5", "12345"),
    ("  12345 ", "12345"),
    ("21-07-2025", "21072025"),
    ("", ""),
])
def test_normalize_password_accepts_numbers(raw, expected):
    assert ch.normalize_password(raw) == expected


@pytest.mark.parametrize("raw", ["kopdes jaya jaya jaya", "12a45", "satu dua", "1" * 17])
def test_normalize_password_rejects_non_numbers(raw):
    assert ch.normalize_password(raw) is None


def test_password_only_must_match_exactly():
    assert ch.check_spoken_numbers("1 2 3 4 5", "12345", "").accepted
    assert ch.check_spoken_numbers("12345", "12345", "").accepted
    assert ch.check_spoken_numbers("satu dua tiga empat lima", "12345", "").accepted
    for wrong in ("1234", "123456", "12346", "54321", "halo"):
        result = ch.check_spoken_numbers(wrong, "12345", "")
        assert not result.accepted and not result.password_ok, wrong


def test_password_and_passphrase_in_either_order():
    pw, pp = "21072025", "4729"
    for spoken in ("21072025 4729", "4 7 2 9 2 1 0 7 2 0 2 5", "210720254729"):
        result = ch.check_spoken_numbers(spoken, pw, pp)
        assert result.accepted and result.password_ok and result.passphrase_ok, spoken


def test_password_and_passphrase_report_which_part_is_wrong():
    pw, pp = "21072025", "4729"
    wrong_pp = ch.check_spoken_numbers("21072025 4728", pw, pp)
    assert not wrong_pp.accepted and wrong_pp.password_ok and not wrong_pp.passphrase_ok

    wrong_pw = ch.check_spoken_numbers("21072024 4729", pw, pp)
    assert not wrong_pw.accepted and not wrong_pw.password_ok and wrong_pw.passphrase_ok

    only_pw = ch.check_spoken_numbers("21072025", pw, pp)
    assert not only_pw.accepted and only_pw.password_ok and not only_pw.passphrase_ok


def test_password_and_passphrase_reject_extra_digits_in_between():
    result = ch.check_spoken_numbers("21072025 0 4729", "21072025", "4729")
    assert not result.accepted


@pytest.mark.parametrize("spoken", ["2107202547291", "1210720254729", "1 4729 21072025 9"])
def test_extra_digit_around_both_parts_is_rejected_but_not_blamed_on_either(spoken):
    """Both parts were said right; the problem is the extra digit, so neither part is
    reported as wrong (the player is told 'extra digit' instead)."""
    result = ch.check_spoken_numbers(spoken, "21072025", "4729")
    assert not result.accepted
    assert result.password_ok and result.passphrase_ok


@pytest.mark.parametrize("spoken", ["a210720254729", "kode123"])
def test_word_glued_to_digits_is_not_read_as_a_number(spoken):
    assert ch.spoken_digits(spoken) == ""
