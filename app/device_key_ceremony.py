"""
device_key_ceremony -- the in-app first-install key ceremony state.

Pure stdlib. No FastAPI, no crypto here: this is the small state machine
that lets the console ceremony's ORDER survive a two-request web flow:

    1. begin   -> 24 words generated, held in process memory under a one-shot
                  token, shown to the operator ONCE for paper transcription
    2. confirm -> operator types back 4 words chosen at random; only on a
                  pass is the device key derived and written (keys.py does
                  that). Fail three times and the pending words are discarded:
                  nothing was written, tear up the paper, begin again.

That is the same sequence scripts/setup_keys.py enforces at a terminal.
Pending words never touch disk and expire on their own.

Why this exists: on HOM3OS there is no terminal, so the ceremony lives on
the setup page, after the PIN. ASCII-only.
"""
from __future__ import annotations

import hmac
import secrets
import threading
import time
from dataclasses import dataclass, field

TTL_SECONDS = 600.0        # ten minutes to write 24 words down
MAX_PENDING = 2            # a fresh install has one operator, not a crowd
MAX_ATTEMPTS = 3           # same as the console ceremony
CHALLENGE_COUNT = 4        # same as the console ceremony


@dataclass
class Pending:
    words: list[str]
    device_index: int
    challenge: list[int]
    created: float
    attempts: int = 0
    device_name: str = "device-0"
    extra: dict = field(default_factory=dict)


class CeremonyStore:
    """Holds pending ceremonies in memory. Thread-safe; bounded; expiring."""

    def __init__(self, *, ttl: float = TTL_SECONDS,
                 max_pending: int = MAX_PENDING,
                 max_attempts: int = MAX_ATTEMPTS,
                 challenge_count: int = CHALLENGE_COUNT):
        self._ttl = ttl
        self._max_pending = max_pending
        self._max_attempts = max_attempts
        self._challenge_count = challenge_count
        self._items: dict[str, Pending] = {}
        self._lock = threading.Lock()

    # -- housekeeping ------------------------------------------------------
    def _evict_locked(self, now: float) -> None:
        dead = [t for t, p in self._items.items()
                if (now - p.created) > self._ttl]
        for t in dead:
            self._wipe_locked(t)
        if len(self._items) > self._max_pending:
            oldest = sorted(self._items.items(), key=lambda kv: kv[1].created)
            for t, _ in oldest[:len(self._items) - self._max_pending]:
                self._wipe_locked(t)

    def _wipe_locked(self, token: str) -> None:
        p = self._items.pop(token, None)
        if p is not None:
            # best-effort: overwrite the word list in place before dropping it
            for i in range(len(p.words)):
                p.words[i] = "X"
            p.words.clear()

    # -- flow --------------------------------------------------------------
    def begin(self, words: list[str], *, device_index: int = 0,
              device_name: str = "device-0") -> tuple[str, list[int]]:
        """Register freshly generated words. Returns (token, challenge).
        The caller shows the words; the challenge says which to ask back."""
        if not words or len(words) < self._challenge_count:
            raise ValueError("not enough words for a challenge")
        now = time.time()
        token = secrets.token_urlsafe(32)
        rng = secrets.SystemRandom()
        challenge = sorted(rng.sample(range(len(words)), self._challenge_count))
        with self._lock:
            self._evict_locked(now)
            self._items[token] = Pending(
                words=list(words), device_index=int(device_index),
                challenge=challenge, created=now,
                device_name=str(device_name or "device-0")[:64])
        return token, challenge

    def challenge_for(self, token: str) -> list[int] | None:
        with self._lock:
            self._evict_locked(time.time())
            p = self._items.get(token)
            return list(p.challenge) if p else None

    def check(self, token: str, answers: dict[int, str]) -> dict:
        """Verify the typed-back words. On pass the pending entry is RETURNED
        and removed (the caller derives + stores the key and then drops it).
        On fail: attempts++ ; after max_attempts the entry is destroyed.
        Never raises for an ordinary wrong answer."""
        with self._lock:
            self._evict_locked(time.time())
            p = self._items.get(token)
            if p is None:
                return {"ok": False, "state": "expired",
                        "error": "ceremony expired or unknown -- begin again"}
            ok = True
            for idx in p.challenge:
                got = str(answers.get(idx, "")).strip().lower()
                want = p.words[idx]
                if not hmac.compare_digest(got.encode(), want.encode()):
                    ok = False
            if ok:
                done = Pending(words=list(p.words), device_index=p.device_index,
                               challenge=list(p.challenge), created=p.created,
                               attempts=p.attempts, device_name=p.device_name)
                self._wipe_locked(token)
                return {"ok": True, "state": "verified", "pending": done}
            p.attempts += 1
            left = self._max_attempts - p.attempts
            if left <= 0:
                self._wipe_locked(token)
                return {"ok": False, "state": "aborted",
                        "error": "transcription verification failed -- nothing "
                                 "was written. Tear up the paper and begin again."}
            return {"ok": False, "state": "retry", "attempts_left": left,
                    "error": "one or more words do not match your paper; "
                             "%d attempt%s left" % (left, "" if left == 1 else "s")}

    def discard(self, token: str) -> None:
        with self._lock:
            self._wipe_locked(token)

    def pending_count(self) -> int:
        with self._lock:
            self._evict_locked(time.time())
            return len(self._items)


def wipe_pending(p: Pending) -> None:
    """Overwrite a verified Pending's words once the key has been stored."""
    try:
        for i in range(len(p.words)):
            p.words[i] = "X"
        p.words.clear()
    except Exception:
        pass
