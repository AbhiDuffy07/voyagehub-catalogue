"""A polite HTTP client for Wikimedia and other open-data servers.

Rules (Wikimedia's User-Agent and API rate-limit policies, checked 2026-11-10):
a descriptive User-Agent with a contact address, at most 3 requests at once, at most 200 a minute,
a timeout on every call, and `Retry-After` respected on HTTP 429.

Errors never include the User-Agent, so the contact address cannot leak into logs.
"""

import random
import threading
import time
from collections.abc import Callable, Mapping

import httpx

from catalogue.errors import PipelineError
from catalogue.settings import Settings, user_agent

MAX_CONCURRENT = 3
REQUESTS_PER_MINUTE = 200
MAX_RETRIES = 5  # six attempts in all: the first try and five retries
BACKOFF_START = 2.0  # first wait after a timeout, connection error or 5xx; doubles each time
BACKOFF_CAP = 120.0  # no single back-off wait is longer than this
JITTER_FRACTION = (
    0.25  # each wait is spread up to 25% longer so parallel workers do not retry together
)
DEFAULT_RETRY_WAIT = 5.0  # Wikimedia: wait at least 5 s when a 429 has no Retry-After
MAX_RETRY_WAIT = 300.0  # a longer ask means "stop for now": end the job, do not hang in CI
TIMEOUT = httpx.Timeout(20.0, connect=5.0)
RETRYABLE_STATUS = frozenset({500, 502, 503, 504})


class UpstreamError(PipelineError):
    """The server could not give a usable answer. `status` is None for network failures."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class RateLimitedError(UpstreamError):
    """The server kept saying "slow down", or asked for a wait longer than we will sit through."""

    def __init__(self, message: str) -> None:
        super().__init__(message, status=429)


def _retry_after_seconds(response: httpx.Response) -> float | None:
    """Seconds from a numeric Retry-After. An HTTP-date or junk counts as missing."""
    value = response.headers.get("Retry-After", "").strip()
    return float(value) if value.isdigit() else None


class PoliteClient:
    def __init__(
        self,
        settings: Settings,
        *,
        requests_per_minute: int = REQUESTS_PER_MINUTE,
        max_concurrent: int = MAX_CONCURRENT,
        max_retries: int = MAX_RETRIES,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        self._client = httpx.Client(headers={"User-Agent": user_agent(settings)}, timeout=TIMEOUT)
        self._slots = threading.BoundedSemaphore(max_concurrent)
        self._interval = 60.0 / requests_per_minute
        self._max_retries = max_retries
        self._sleep = sleep
        self._clock = clock
        self._jitter = jitter
        self._stats_lock = threading.Lock()
        self.retries = 0  # retries made, over the client's whole life
        self.gave_up = 0  # calls that failed after every attempt
        self._turn_lock = threading.Lock()
        self._next_start = 0.0

    def close(self) -> None:
        """Close the connection pool and print the retry counts (counts only: logs are public)."""
        self._client.close()
        print(f"http retries: {self.retries}, gave up: {self.gave_up}", flush=True)

    def get(self, url: str, params: Mapping[str, str | int] | None = None) -> httpx.Response:
        host = httpx.URL(url).host
        for attempt in range(self._max_retries + 1):
            last_try = attempt == self._max_retries
            try:
                response = self._send(url, params)
            except httpx.TransportError as exc:
                if last_try:
                    self._count_gave_up()
                    raise UpstreamError(f"no answer from {host}: {type(exc).__name__}") from exc
                self._retry_after_wait(self._backoff(attempt, BACKOFF_START))
                continue

            status = response.status_code
            if 200 <= status < 300:
                return response
            if status == 429 or status in RETRYABLE_STATUS:
                wait = _retry_after_seconds(response)
                if wait is None:
                    start = DEFAULT_RETRY_WAIT if status == 429 else BACKOFF_START
                    wait = self._backoff(attempt, start)
                if wait > MAX_RETRY_WAIT:
                    self._count_gave_up()
                    if status == 429:
                        raise RateLimitedError(f"{host} asked for a {wait:.0f} s wait; stopping")
                    raise UpstreamError(f"{host} asked for a {wait:.0f} s wait; stopping", status)
                if last_try:
                    self._count_gave_up()
                    if status == 429:
                        raise RateLimitedError(f"{host} is still rate limiting after retries")
                    raise UpstreamError(f"HTTP {status} from {host} after retries", status=status)
                self._retry_after_wait(wait)
            else:
                raise UpstreamError(f"HTTP {status} from {host}", status=status)
        raise AssertionError("unreachable: the loop always returns or raises")  # pragma: no cover

    def _retry_after_wait(self, seconds: float) -> None:
        with self._stats_lock:
            self.retries += 1
        self._sleep(seconds)

    def _count_gave_up(self) -> None:
        with self._stats_lock:
            self.gave_up += 1

    def _send(self, url: str, params: Mapping[str, str | int] | None) -> httpx.Response:
        self._wait_for_turn()
        with self._slots:
            return self._client.get(url, params=params)

    def _wait_for_turn(self) -> None:
        """Space request starts by 60 / requests_per_minute seconds, across all threads."""
        with self._turn_lock:
            now = self._clock()
            start = max(now, self._next_start)
            self._next_start = start + self._interval
        if start > now:
            self._sleep(start - now)

    def _backoff(self, attempt: int, start: float) -> float:
        """Exponential wait (start, 2x, 4x, ...) spread up to 25% longer, never above the cap."""
        plain = min(start * 2**attempt, BACKOFF_CAP)
        return min(plain * (1 + JITTER_FRACTION * self._jitter()), BACKOFF_CAP)
