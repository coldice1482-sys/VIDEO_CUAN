"""Retry transient API failures (overload, rate limit, network) with backoff.

Gemini's free tier answers ``503 UNAVAILABLE`` ("high demand") or ``429`` often
enough that one failed request must not kill a whole clipping job. Errors that
retrying cannot fix (bad key, unknown model, bad request) are raised at once.
"""

from __future__ import annotations

import logging
import random
import threading
import time
from collections.abc import Callable
from typing import TypeVar

log = logging.getLogger(__name__)

T = TypeVar("T")

#: Attempts per request, including the first one.
ATTEMPTS = 5
BASE_DELAY_S = 2.0
MAX_DELAY_S = 30.0

_TRANSIENT_CODES = {408, 429, 500, 502, 503, 504}
_TRANSIENT_WORDS = (
    "UNAVAILABLE",
    "RESOURCE_EXHAUSTED",
    "DEADLINE_EXCEEDED",
    "overloaded",
    "high demand",
    "try again later",
    "timed out",
    "timeout",
    "connection reset",
    "connection aborted",
    "remote end closed",
)
_PERMANENT_CODES = {400, 401, 403, 404}

#: Replaced in tests so they don't wait.
sleep: Callable[[float], None] = time.sleep

#: While a request is still running, say so this often, so a slow call is never silent.
HEARTBEAT_S = 30.0


def _status_code(exc: BaseException) -> int | None:
    for attr in ("code", "status_code"):
        value = getattr(exc, attr, None)
        if isinstance(value, int):
            return value
    response = getattr(exc, "response", None)
    value = getattr(response, "status_code", None)
    return value if isinstance(value, int) else None


def is_transient(exc: BaseException) -> bool:
    """True when the same request may succeed if sent again a bit later."""
    code = _status_code(exc)
    if code in _PERMANENT_CODES:
        return False
    if code in _TRANSIENT_CODES:
        return True
    if "timeout" in type(exc).__name__.lower():  # httpx.ReadTimeout and friends
        return True
    text = str(exc)
    head = text[:12]
    if any(f"{c}" in head for c in _PERMANENT_CODES):
        return False
    if any(f"{c}" in head for c in _TRANSIENT_CODES):
        return True
    lowered = text.lower()
    if any(w.lower() in lowered for w in _TRANSIENT_WORDS):
        return True
    return isinstance(exc, (TimeoutError, ConnectionError))


def delay_for(attempt: int) -> float:
    """Backoff before retry number ``attempt`` (1-based): ~2, 4, 8, 16 s, with jitter."""
    base = min(MAX_DELAY_S, BASE_DELAY_S * 2 ** (attempt - 1))
    return base * random.uniform(0.75, 1.25)


def call_with_retry(
    fn: Callable[[], T],
    *,
    attempts: int = ATTEMPTS,
    label: str = "request",
    on_retry: Callable[[int, float, BaseException], None] | None = None,
) -> T:
    """Call ``fn``; on a transient error wait and try again, up to ``attempts`` times."""
    for attempt in range(1, attempts + 1):
        try:
            with heartbeat(label, attempt, attempts):
                return fn()
        except Exception as exc:
            if attempt == attempts or not is_transient(exc):
                raise
            wait = delay_for(attempt)
            log.warning(
                "%s failed (%s); retry %d/%d in %.0fs",
                label,
                str(exc)[:120],
                attempt,
                attempts - 1,
                wait,
            )
            if on_retry:
                on_retry(attempt, wait, exc)
            sleep(wait)
    raise AssertionError("unreachable")  # pragma: no cover


class heartbeat:
    """Context manager that logs "still waiting" every :data:`HEARTBEAT_S` seconds."""

    def __init__(self, label: str, attempt: int = 1, attempts: int = 1) -> None:
        self.label = label
        self.attempt = attempt
        self.attempts = attempts
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _run(self) -> None:
        started = time.monotonic()
        while not self._stop.wait(HEARTBEAT_S):
            log.warning(
                "%s: masih menunggu jawaban (%.0f detik, percobaan %d/%d)...",
                self.label,
                time.monotonic() - started,
                self.attempt,
                self.attempts,
            )

    def __enter__(self) -> heartbeat:
        if HEARTBEAT_S > 0:
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()


def call_with_fallback(
    make_call: Callable[[str], Callable[[], T]],
    models: list[str],
    *,
    label: str = "request",
) -> T:
    """Try each model in turn (with retries); move on only after transient failures."""
    models = [m for i, m in enumerate(models) if m and m not in models[:i]]
    last: Exception | None = None
    for i, model in enumerate(models):
        try:
            return call_with_retry(make_call(model), label=f"{label} ({model})")
        except Exception as exc:
            last = exc
            if not is_transient(exc) or i == len(models) - 1:
                raise
            log.warning("%s: %s still failing; switching to %s", label, model, models[i + 1])
    raise last or RuntimeError("no model configured")  # pragma: no cover
