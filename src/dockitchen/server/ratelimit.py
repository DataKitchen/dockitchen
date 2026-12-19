"""In-memory limits for one instance's process: the sign-in `Backoff` and the `RateLimiter` (registration, join
requests).

Keys name what is limited: `address_key(ip)` for a client address and `account_key(email)` for an account. A request
whose client is unknown (`request.client` is None: the trusted proxy's forwarded chain was unusable) gets `UNKNOWN`,
one bucket shared by every such request, so it is limited more strictly than any one address, never let through
free. Loopback addresses are keys like any other: a limit never exempts an address.

Both are bounded: past `max_keys` the entries that no longer hold anyone back go first, then the ones closest to
expiring. Each process serves one instance (one uvicorn worker), so the state is the instance's own.
"""
from __future__ import annotations

import ipaddress
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

UNKNOWN = "ip:?"
MAX_KEYS = 100_000


def address_key(ip: str | None) -> str:
    """The key for a client address: the address itself for IPv4, its /64 for IPv6 (one host gets a whole /64), and
    `UNKNOWN` when there is no usable address."""
    if not ip:
        return UNKNOWN
    try:
        addr = ipaddress.ip_address(ip.strip().strip("[]"))
    except ValueError:
        return UNKNOWN
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            return f"ip:{addr.ipv4_mapped}"
        return f"ip:{ipaddress.ip_network(f'{addr}/64', strict=False)}"
    return f"ip:{addr}"


def account_key(email: str) -> str:
    """The key for an account, by the email typed (known or not, so an unknown email backs off the same way)."""
    return "acct:" + (email or "").strip().lower()


@dataclass
class Reservation:
    """What `Backoff.attempt` answered: `wait` seconds still to wait (0: the attempt may go on, and its slot is
    already counted for every key), and each key's state before, for `refund`."""
    wait: int
    before: dict[str, tuple[tuple[int, float] | None, tuple[int, float]]] = field(default_factory=dict)


class Backoff:
    """Failed attempts per key: after the nth failure in a row the key waits `start * 2**(n-1)` seconds, at most `cap`.
    A delay, never a lockout: once the wait is over the key may try again. `ok` clears a key; a key with no failure
    for `forget_s` after its wait ended starts over too.

    `attempt(*keys)` is the check a caller uses: atomically it refuses while any key waits, or else counts the attempt
    as a failure for every key before the caller does the slow check (bcrypt). So parallel requests cannot all slip
    through the moment a wait ends: one per window goes on. A success calls `ok` (the account) and `refund` (the
    address, so people behind one NAT signing in correctly do not slow each other)."""

    def __init__(self, start: float = 1.0, cap: float = 300.0, *, forget_s: float = 3600.0,
                 clock: Callable[[], float] = time.monotonic, max_keys: int = MAX_KEYS) -> None:
        self.start = start
        self.cap = cap
        self.forget_s = forget_s
        self.clock = clock
        self.max_keys = max_keys
        self._lock = threading.Lock()
        self._state: dict[str, tuple[int, float]] = {}     # key -> (failures in a row, may try again at)

    def __len__(self) -> int:
        return len(self._state)

    def _live(self, key: str, now: float) -> tuple[int, float] | None:
        st = self._state.get(key)
        if st is not None and now >= st[1] + self.forget_s:
            del self._state[key]
            return None
        return st

    def delay(self, key: str) -> int:
        """Whole seconds `key` must still wait before its next attempt (0: it may try now)."""
        with self._lock:
            return self._wait(key, self.clock())

    def _wait(self, key: str, now: float) -> int:
        st = self._live(key, now)
        if st is None or now >= st[1]:
            return 0
        wait = st[1] - now
        return max(1, int(wait) + (wait % 1 > 0))

    def _fail(self, key: str, now: float) -> tuple[int, float]:
        st = self._live(key, now)
        n = (st[0] if st else 0) + 1
        step = min(self.cap, self.start * 2 ** min(n - 1, 64))
        if key not in self._state and len(self._state) >= self.max_keys:
            self._evict(now)
        self._state[key] = (n, now + step)
        return self._state[key]

    def fail(self, key: str) -> None:
        with self._lock:
            self._fail(key, self.clock())

    def attempt(self, *keys: str) -> Reservation:
        """Refuse (`wait` > 0, nothing counted) while any key waits; else count this attempt for every key now."""
        with self._lock:
            now = self.clock()
            wait = max((self._wait(k, now) for k in keys), default=0)
            if wait:
                return Reservation(wait)
            before = {}
            for k in keys:
                prior = self._live(k, now)
                before[k] = (prior, self._fail(k, now))
            return Reservation(0, before)

    def refund(self, reservation: Reservation, key: str) -> None:
        """Give back the slot `attempt` counted for `key`, unless another attempt has counted since."""
        with self._lock:
            prior, mine = reservation.before.get(key, (None, None))
            if mine is None or self._state.get(key) != mine:
                return
            if prior is None:
                del self._state[key]
            else:
                self._state[key] = prior

    def ok(self, key: str) -> None:
        with self._lock:
            self._state.pop(key, None)

    def reset(self) -> None:
        with self._lock:
            self._state.clear()

    def _evict(self, now: float) -> None:
        # Entries whose wait is over hold nobody back; then address keys (cheap for an attacker to mint) before account
        # keys, so a flood of addresses cannot wash out an account's backoff; then the nearest the end of their wait.
        order = sorted(self._state.items(),
                       key=lambda kv: (kv[1][1] > now, kv[0].startswith("acct:"), kv[1][1]))
        for key, _ in order[: max(1, len(order) // 10)]:
            del self._state[key]


class RateLimiter:
    """At most `n` allowed calls per key in any `per_s` seconds (a sliding window)."""

    def __init__(self, n: int, per_s: float, *, clock: Callable[[], float] = time.monotonic,
                 max_keys: int = MAX_KEYS) -> None:
        self.n = n
        self.per_s = per_s
        self.clock = clock
        self.max_keys = max_keys
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = {}

    def __len__(self) -> int:
        return len(self._hits)

    def allow(self, key: str) -> bool:
        with self._lock:
            now = self.clock()
            hits = self._hits.get(key)
            if hits is None:
                if len(self._hits) >= self.max_keys:
                    self._evict(now)
                hits = self._hits[key] = deque()
            while hits and hits[0] <= now - self.per_s:
                hits.popleft()
            if len(hits) >= self.n:
                return False
            hits.append(now)
            return True

    def retry_after(self, key: str) -> int:
        """Whole seconds until `key` may be allowed again (0: now)."""
        with self._lock:
            hits = self._hits.get(key)
            if not hits or len(hits) < self.n:
                return 0
            wait = hits[-self.n] + self.per_s - self.clock()
            return max(1, int(wait) + (wait % 1 > 0)) if wait > 0 else 0

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()

    def _evict(self, now: float) -> None:
        for key in [k for k, h in self._hits.items() if not h or h[-1] <= now - self.per_s]:
            del self._hits[key]
        if len(self._hits) >= self.max_keys:     # all live: drop the oldest tenth
            order = sorted(self._hits.items(), key=lambda kv: kv[1][-1])
            for key, _ in order[: max(1, len(order) // 10)]:
                del self._hits[key]
