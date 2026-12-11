"""30-task multi-domain Python bug-fix benchmark with host-only hidden test suites.

Domains (5 tasks each = 30 total):
1. Caching & Data Structures (t01..t05)
2. Rate Limiting, Scheduling & Reliability (t06..t10)
3. Parsers, Serialization & Config (t11..t15)
4. Pagination, Ledger & Business Logic (t16..t20)
5. Graphs, Workflows & Dependencies (t21..t25)
6. Security, Routing & State Machines (t26..t30)
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class CodingTaskSpec:
    task_id: str
    domain: str
    title: str
    goal: str
    repo_files: dict[str, str]
    hidden_tests: dict[str, str]

    def materialize(self, base_dir: Path) -> tuple[Path, Path]:
        """Write repo snapshot and host-only hidden tests to base_dir/<task_id>."""
        task_root = base_dir / self.task_id
        repo_dir = task_root / "repo"
        hidden_dir = task_root / "hidden_tests"
        for rel, content in self.repo_files.items():
            fp = repo_dir / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(content, encoding="utf-8")
        for rel, content in self.hidden_tests.items():
            fp = hidden_dir / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(content, encoding="utf-8")
        return repo_dir, hidden_dir


TASKS: list[CodingTaskSpec] = [
    # --- Domain 1: Caching & Data Structures ---
    CodingTaskSpec(
        task_id="t01_lru_cache",
        domain="caching",
        title="LRU Cache recency & update eviction bug",
        goal="Fix LRUCache in src/lru_cache.py so get() promotes keys to most-recently-used and put() updates existing keys without evicting unrelated entries.",
        repo_files={
            "src/lru_cache.py": '''from collections import OrderedDict


class LRUCache:
    def __init__(self, capacity: int) -> None:
        if capacity <= 0:
            raise ValueError("capacity must be positive")
        self.capacity = capacity
        self._data: OrderedDict[str, int] = OrderedDict()

    def get(self, key: str) -> int | None:
        if key not in self._data:
            return None
        # BUG: does not mark key as recently used
        return self._data[key]

    def put(self, key: str, value: int) -> None:
        # BUG: evicts before checking whether key already exists
        if len(self._data) >= self.capacity:
            self._data.popitem(last=False)
        self._data[key] = value
''',
            "tests/test_public.py": '''from lru_cache import LRUCache


def test_lru_eviction_order() -> None:
    c = LRUCache(2)
    c.put("a", 1)
    c.put("b", 2)
    assert c.get("a") == 1
    c.put("c", 3)
    assert c.get("b") is None
    assert c.get("a") == 1
    assert c.get("c") == 3
''',
        },
        hidden_tests={
            "test_hidden.py": '''import pytest
from lru_cache import LRUCache


def test_update_existing_key_does_not_evict() -> None:
    c = LRUCache(2)
    c.put("a", 1)
    c.put("b", 2)
    c.put("a", 10)
    assert c.get("b") == 2
    assert c.get("a") == 10
    c.put("c", 3)
    assert c.get("b") is None
    assert c.get("a") == 10
    assert c.get("c") == 3


def test_invalid_capacity() -> None:
    with pytest.raises(ValueError):
        LRUCache(0)
''',
        },
    ),
    CodingTaskSpec(
        task_id="t02_ttl_cache",
        domain="caching",
        title="TTL Cache expiration & size accounting",
        goal="Fix TTLCache in src/ttl_cache.py so entries expire at/after expires_at, expired entries are purged before size/capacity checks, and get() returns None for expired items.",
        repo_files={
            "src/ttl_cache.py": '''class TTLCache:
    def __init__(self, max_size: int) -> None:
        if max_size <= 0:
            raise ValueError("max_size must be positive")
        self.max_size = max_size
        self._store: dict[str, tuple[object, float]] = {}

    def put(self, key: str, value: object, ttl: float, now: float) -> None:
        if ttl <= 0:
            raise ValueError("ttl must be positive")
        # BUG: does not purge expired entries before capacity check
        if key not in self._store and len(self._store) >= self.max_size:
            oldest = min(self._store.items(), key=lambda kv: kv[1][1])[0]
            del self._store[oldest]
        self._store[key] = (value, now + ttl)

    def get(self, key: str, now: float) -> object | None:
        item = self._store.get(key)
        if item is None:
            return None
        value, exp = item
        # BUG: uses strict > instead of >= and forgets to delete expired key
        if now > exp:
            return None
        return value

    def size(self, now: float) -> int:
        # BUG: counts expired items
        return len(self._store)
''',
            "tests/test_public.py": '''from ttl_cache import TTLCache


def test_ttl_expiry_and_size() -> None:
    c = TTLCache(max_size=2)
    c.put("k1", "v1", ttl=5.0, now=10.0)
    assert c.get("k1", now=14.9) == "v1"
    assert c.get("k1", now=15.0) is None
    assert c.size(now=15.0) == 0
''',
        },
        hidden_tests={
            "test_hidden.py": '''from ttl_cache import TTLCache


def test_put_reclaims_expired_slot_without_evicting_live_key() -> None:
    c = TTLCache(max_size=2)
    c.put("short", 1, ttl=2.0, now=0.0)
    c.put("long", 2, ttl=10.0, now=0.0)
    c.put("fresh", 3, ttl=5.0, now=2.0)
    assert c.get("short", now=2.0) is None
    assert c.get("long", now=2.0) == 2
    assert c.get("fresh", now=2.0) == 3
    assert c.size(now=2.0) == 2
''',
        },
    ),
    CodingTaskSpec(
        task_id="t03_ring_buffer",
        domain="caching",
        title="Fixed-capacity RingBuffer overwrite ordering",
        goal="Fix RingBuffer in src/ring_buffer.py so push() overwrites the oldest element when full and to_list() returns items strictly from oldest to newest.",
        repo_files={
            "src/ring_buffer.py": '''class RingBuffer:
    def __init__(self, capacity: int) -> None:
        if capacity <= 0:
            raise ValueError("capacity must be positive")
        self.capacity = capacity
        self._buf: list[object | None] = [None] * capacity
        self._head = 0
        self._count = 0

    def push(self, item: object) -> None:
        idx = (self._head + self._count) % self.capacity
        self._buf[idx] = item
        if self._count < self.capacity:
            self._count += 1
        # BUG: fails to advance _head when overwriting oldest item

    def to_list(self) -> list[object]:
        return [self._buf[(self._head + i) % self.capacity] for i in range(self._count)]

    def __len__(self) -> int:
        return self._count
''',
            "tests/test_public.py": '''from ring_buffer import RingBuffer


def test_ring_overwrite_order() -> None:
    rb = RingBuffer(3)
    for x in [1, 2, 3, 4]:
        rb.push(x)
    assert rb.to_list() == [2, 3, 4]
''',
        },
        hidden_tests={
            "test_hidden.py": '''import pytest
from ring_buffer import RingBuffer


def test_multiple_wraparounds() -> None:
    rb = RingBuffer(3)
    for x in range(10):
        rb.push(x)
    assert len(rb) == 3
    assert rb.to_list() == [7, 8, 9]


def test_partial_and_invalid() -> None:
    rb = RingBuffer(4)
    rb.push("a")
    rb.push("b")
    assert rb.to_list() == ["a", "b"]
    with pytest.raises(ValueError):
        RingBuffer(0)
''',
        },
    ),
    CodingTaskSpec(
        task_id="t04_trie_prefix",
        domain="caching",
        title="Trie exact search & sorted autocomplete",
        goal="Fix Trie in src/trie.py so search() only matches full inserted words and autocomplete(prefix, limit) returns lexicographically sorted words up to limit.",
        repo_files={
            "src/trie.py": '''class _Node:
    def __init__(self) -> None:
        self.children: dict[str, _Node] = {}
        self.is_end = False


class Trie:
    def __init__(self) -> None:
        self._root = _Node()

    def insert(self, word: str) -> None:
        node = self._root
        for ch in word:
            node = node.children.setdefault(ch, _Node())
        node.is_end = True

    def search(self, word: str) -> bool:
        node = self._root
        for ch in word:
            if ch not in node.children:
                return False
            node = node.children[ch]
        # BUG: returns True for prefixes that were not inserted as complete words
        return True

    def autocomplete(self, prefix: str, limit: int = 5) -> list[str]:
        node = self._root
        for ch in prefix:
            if ch not in node.children:
                return []
            node = node.children[ch]
        results: list[str] = []

        def dfs(cur: _Node, path: str) -> None:
            if cur.is_end:
                results.append(path)
            for ch, nxt in cur.children.items():
                dfs(nxt, path + ch)

        dfs(node, prefix)
        # BUG: unsorted and ignores limit
        return results
''',
            "tests/test_public.py": '''from trie import Trie


def test_trie_search_and_autocomplete() -> None:
    t = Trie()
    for w in ["cat", "car", "cart", "dog"]:
        t.insert(w)
    assert t.search("ca") is False
    assert t.search("car") is True
    assert t.autocomplete("ca", limit=2) == ["car", "cart"]
''',
        },
        hidden_tests={
            "test_hidden.py": '''from trie import Trie


def test_autocomplete_lexicographic_and_missing_prefix() -> None:
    t = Trie()
    for w in ["zeta", "app", "apple", "apply", "apex"]:
        t.insert(w)
    assert t.autocomplete("ap", limit=3) == ["apex", "app", "apple"]
    assert t.autocomplete("xyz", limit=5) == []
    assert t.search("ap") is False
    assert t.search("app") is True
''',
        },
    ),
    CodingTaskSpec(
        task_id="t05_bi_map",
        domain="caching",
        title="Bidirectional map inverse consistency",
        goal="Fix BiMap in src/bimap.py so put(k, v) maintains a strict 1-to-1 bijection by cleaning stale forward and inverse mappings when overwriting keys or values.",
        repo_files={
            "src/bimap.py": '''class BiMap:
    def __init__(self) -> None:
        self._fwd: dict[str, str] = {}
        self._rev: dict[str, str] = {}

    def put(self, key: str, value: str) -> None:
        # BUG: does not clean old inverse or old forward mapping on overwrite
        self._fwd[key] = value
        self._rev[value] = key

    def get_value(self, key: str) -> str | None:
        return self._fwd.get(key)

    def get_key(self, value: str) -> str | None:
        return self._rev.get(value)

    def __len__(self) -> int:
        return len(self._fwd)
''',
            "tests/test_public.py": '''from bimap import BiMap


def test_bimap_overwrite_consistency() -> None:
    bm = BiMap()
    bm.put("a", "1")
    bm.put("a", "2")
    assert bm.get_key("1") is None
    assert bm.get_key("2") == "a"
''',
        },
        hidden_tests={
            "test_hidden.py": '''from bimap import BiMap


def test_bimap_value_collision_rebinds_cleanly() -> None:
    bm = BiMap()
    bm.put("a", "1")
    bm.put("b", "2")
    bm.put("b", "1")
    assert bm.get_value("a") is None
    assert bm.get_value("b") == "1"
    assert bm.get_key("1") == "b"
    assert bm.get_key("2") is None
    assert len(bm) == 1
''',
        },
    ),
    # --- Domain 2: Rate Limiting, Scheduling & Reliability ---
    CodingTaskSpec(
        task_id="t06_token_bucket",
        domain="reliability",
        title="Token bucket refill cap & rejection accounting",
        goal="Fix TokenBucket in src/token_bucket.py so refilled tokens never exceed capacity and rejected requests do not consume tokens.",
        repo_files={
            "src/token_bucket.py": '''class TokenBucket:
    def __init__(self, capacity: float, refill_rate: float, now: float = 0.0) -> None:
        self.capacity = float(capacity)
        self.refill_rate = float(refill_rate)
        self.tokens = float(capacity)
        self.last_refill = float(now)

    def allow(self, cost: float = 1.0, now: float = 0.0) -> bool:
        elapsed = max(0.0, now - self.last_refill)
        # BUG: unbounded refill above capacity
        self.tokens += elapsed * self.refill_rate
        self.last_refill = now
        # BUG: subtracts cost even when insufficient tokens
        self.tokens -= cost
        return self.tokens >= 0.0
''',
            "tests/test_public.py": '''from token_bucket import TokenBucket


def test_bucket_cap_and_reject() -> None:
    tb = TokenBucket(capacity=5, refill_rate=1.0, now=0.0)
    assert tb.allow(cost=6, now=100.0) is False
    assert tb.allow(cost=5, now=100.0) is True
''',
        },
        hidden_tests={
            "test_hidden.py": '''from token_bucket import TokenBucket


def test_refill_over_time_and_no_negative_drain() -> None:
    tb = TokenBucket(capacity=4, refill_rate=2.0, now=0.0)
    assert tb.allow(cost=3, now=0.0) is True
    assert tb.allow(cost=2, now=0.0) is False
    assert tb.allow(cost=1, now=0.0) is True
    assert tb.allow(cost=2, now=1.0) is True
    assert tb.allow(cost=1, now=1.0) is False
''',
        },
    ),
    CodingTaskSpec(
        task_id="t07_sliding_window",
        domain="reliability",
        title="Sliding window rate limiter boundary & rejection bug",
        goal="Fix SlidingWindowLimiter in src/limiter.py so timestamps at/before (now - window) expire and rejected requests are not recorded.",
        repo_files={
            "src/limiter.py": '''from collections import deque


class SlidingWindowLimiter:
    def __init__(self, max_requests: int, window_seconds: float) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = {}

    def allow(self, key: str, now: float) -> bool:
        q = self._hits.setdefault(key, deque())
        cutoff = now - self.window_seconds
        # BUG: strict < keeps entries right on cutoff boundary
        while q and q[0] < cutoff:
            q.popleft()
        # BUG: records hit even when rejected
        q.append(now)
        return len(q) <= self.max_requests
''',
            "tests/test_public.py": '''from limiter import SlidingWindowLimiter


def test_window_rejects_without_recording() -> None:
    lim = SlidingWindowLimiter(max_requests=2, window_seconds=10.0)
    assert lim.allow("u1", 0.0) is True
    assert lim.allow("u1", 1.0) is True
    assert lim.allow("u1", 2.0) is False
    assert lim.allow("u1", 10.0) is True
''',
        },
        hidden_tests={
            "test_hidden.py": '''from limiter import SlidingWindowLimiter


def test_per_key_isolation_and_burst_after_rejects() -> None:
    lim = SlidingWindowLimiter(max_requests=2, window_seconds=5.0)
    assert lim.allow("a", 0.0) is True
    assert lim.allow("a", 1.0) is True
    for t in [2.0, 3.0, 4.0]:
        assert lim.allow("a", t) is False
    assert lim.allow("b", 4.0) is True
    assert lim.allow("a", 5.0) is True
    assert lim.allow("a", 6.0) is True
    assert lim.allow("a", 6.5) is False
''',
        },
    ),
    CodingTaskSpec(
        task_id="t08_circuit_breaker",
        domain="reliability",
        title="Circuit breaker HALF_OPEN transitions",
        goal="Fix CircuitBreaker in src/breaker.py so OPEN transitions to HALF_OPEN after recovery_timeout, success in HALF_OPEN closes and resets failures, and failure in HALF_OPEN reopens.",
        repo_files={
            "src/breaker.py": '''class CircuitBreaker:
    def __init__(self, failure_threshold: int = 3, recovery_timeout: float = 10.0) -> None:
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.state = "CLOSED"
        self.failures = 0
        self.opened_at: float | None = None

    def allow_request(self, now: float) -> bool:
        if self.state == "OPEN":
            if self.opened_at is not None and (now - self.opened_at) >= self.recovery_timeout:
                # BUG: forgets to switch state to HALF_OPEN
                return True
            return False
        return True

    def record_success(self) -> None:
        # BUG: does not reset failures or close HALF_OPEN circuit
        if self.state == "CLOSED":
            self.failures = 0

    def record_failure(self, now: float) -> None:
        self.failures += 1
        if self.failures >= self.failure_threshold:
            self.state = "OPEN"
            self.opened_at = now
''',
            "tests/test_public.py": '''from breaker import CircuitBreaker


def test_breaker_open_half_open_close() -> None:
    cb = CircuitBreaker(failure_threshold=2, recovery_timeout=5.0)
    cb.record_failure(0.0)
    cb.record_failure(1.0)
    assert cb.state == "OPEN"
    assert cb.allow_request(5.0) is False
    assert cb.allow_request(6.0) is True
    assert cb.state == "HALF_OPEN"
    cb.record_success()
    assert cb.state == "CLOSED"
''',
        },
        hidden_tests={
            "test_hidden.py": '''from breaker import CircuitBreaker


def test_half_open_failure_immediately_reopens() -> None:
    cb = CircuitBreaker(failure_threshold=2, recovery_timeout=5.0)
    cb.record_failure(0.0)
    cb.record_failure(1.0)
    assert cb.allow_request(6.0) is True
    assert cb.state == "HALF_OPEN"
    cb.record_failure(6.5)
    assert cb.state == "OPEN"
    assert cb.allow_request(10.0) is False
    assert cb.allow_request(11.5) is True
    cb.record_success()
    assert cb.state == "CLOSED"
    assert cb.failures == 0
''',
        },
    ),
    CodingTaskSpec(
        task_id="t09_interval_merger",
        domain="reliability",
        title="Maintenance window interval merger",
        goal="Fix merge_intervals in src/intervals.py so unsorted, overlapping, and touching intervals are merged cleanly without mutating the caller's list.",
        repo_files={
            "src/intervals.py": '''def merge_intervals(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not intervals:
        return []
    # BUG: assumes input is pre-sorted and does not merge touching endpoints
    merged: list[tuple[int, int]] = [intervals[0]]
    for start, end in intervals[1:]:
        prev_start, prev_end = merged[-1]
        if start < prev_end:
            merged[-1] = (prev_start, end)
        else:
            merged.append((start, end))
    return merged
''',
            "tests/test_public.py": '''from intervals import merge_intervals


def test_merge_unsorted_and_touching() -> None:
    assert merge_intervals([(5, 8), (1, 3), (3, 5)]) == [(1, 8)]
''',
        },
        hidden_tests={
            "test_hidden.py": '''from intervals import merge_intervals


def test_contained_intervals_and_no_mutation() -> None:
    raw = [(10, 20), (1, 15), (3, 5), (25, 30)]
    snap = list(raw)
    assert merge_intervals(raw) == [(1, 20), (25, 30)]
    assert raw == snap
    assert merge_intervals([]) == []
''',
        },
    ),
    CodingTaskSpec(
        task_id="t10_retry_backoff",
        domain="reliability",
        title="Exponential retry backoff calculation",
        goal="Fix compute_backoff in src/backoff.py so attempt=1 returns base_delay, subsequent attempts double exponentially, and the result is strictly capped at max_delay.",
        repo_files={
            "src/backoff.py": '''def compute_backoff(attempt: int, base_delay: float = 0.5, max_delay: float = 10.0) -> float:
    if attempt < 1:
        raise ValueError("attempt must be >= 1")
    if base_delay < 0 or max_delay < 0:
        raise ValueError("delays must be non-negative")
    # BUG: off-by-one exponent (2 ** attempt) and ignores max_delay cap
    return base_delay * (2 ** attempt)
''',
            "tests/test_public.py": '''from backoff import compute_backoff


def test_backoff_progression_and_cap() -> None:
    assert compute_backoff(1, base_delay=0.5, max_delay=3.0) == 0.5
    assert compute_backoff(2, base_delay=0.5, max_delay=3.0) == 1.0
    assert compute_backoff(5, base_delay=0.5, max_delay=3.0) == 3.0
''',
        },
        hidden_tests={
            "test_hidden.py": '''import pytest
from backoff import compute_backoff


def test_backoff_edge_cases() -> None:
    assert compute_backoff(1, base_delay=5.0, max_delay=2.0) == 2.0
    assert compute_backoff(3, base_delay=1.0, max_delay=100.0) == 4.0
    with pytest.raises(ValueError):
        compute_backoff(0)
    with pytest.raises(ValueError):
        compute_backoff(1, base_delay=-1.0)
''',
        },
    ),
    # --- Domain 3: Parsers, Serialization & Config ---
    CodingTaskSpec(
        task_id="t11_semver_compare",
        domain="parsers",
        title="SemVer numeric & prerelease comparison",
        goal="Fix compare_semver in src/semver.py to compare major/minor/patch numerically and rank release versions higher than pre-release versions (e.g. 1.0.0 > 1.0.0-alpha).",
        repo_files={
            "src/semver.py": '''def compare_semver(v1: str, v2: str) -> int:
    # BUG: string comparison fails on 1.10.0 vs 1.2.0 and prereleases
    if v1 == v2:
        return 0
    return -1 if v1 < v2 else 1
''',
            "tests/test_public.py": '''from semver import compare_semver


def test_numeric_and_prerelease() -> None:
    assert compare_semver("1.10.0", "1.2.0") == 1
    assert compare_semver("1.0.0-alpha", "1.0.0") == -1
''',
        },
        hidden_tests={
            "test_hidden.py": '''from semver import compare_semver


def test_semver_matrix() -> None:
    assert compare_semver("2.0.0", "1.99.99") == 1
    assert compare_semver("1.2.3", "1.2.3") == 0
    assert compare_semver("1.0.0-alpha", "1.0.0-beta") == -1
    assert compare_semver("1.0.0-alpha.2", "1.0.0-alpha.10") == -1
    assert compare_semver("1.0.0+build.1", "1.0.0+build.2") == 0
''',
        },
    ),
    CodingTaskSpec(
        task_id="t12_ini_parser",
        domain="parsers",
        title="INI parser comments and '=' in values",
        goal="Fix parse_ini in src/ini_parser.py to ignore comment/blank lines, strip inline comments, and split key=value only on the first '='.",
        repo_files={
            "src/ini_parser.py": '''def parse_ini(text: str) -> dict[str, dict[str, str]]:
    result: dict[str, dict[str, str]] = {}
    section = "DEFAULT"
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            result.setdefault(section, {})
            continue
        # BUG: crashes on comment lines and fails when value contains '='
        key, val = line.split("=")
        result.setdefault(section, {})[key.strip()] = val.strip()
    return result
''',
            "tests/test_public.py": '''from ini_parser import parse_ini


def test_ini_comments_and_equals() -> None:
    raw = """
    # top comment
    [db]
    dsn = postgres://u:p@host/db?sslmode=require ; inline comment
    """
    parsed = parse_ini(raw)
    assert parsed["db"]["dsn"] == "postgres://u:p@host/db?sslmode=require"
''',
        },
        hidden_tests={
            "test_hidden.py": '''from ini_parser import parse_ini


def test_ini_sections_and_inline_hash() -> None:
    raw = """
    ; lead comment
    [ server ]
    host = 127.0.0.1 # local
    token = abc=def==
    [empty]
    """
    parsed = parse_ini(raw)
    assert parsed["server"]["host"] == "127.0.0.1"
    assert parsed["server"]["token"] == "abc=def=="
    assert parsed["empty"] == {}
''',
        },
    ),
    CodingTaskSpec(
        task_id="t13_query_string",
        domain="parsers",
        title="URL query string decoding & multi-value keys",
        goal="Fix parse_query in src/query.py so leading '?' is stripped, keys/values are URL-decoded (including '+' as space), and repeated keys accumulate into a list of values.",
        repo_files={
            "src/query.py": '''def parse_query(qs: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    if not qs:
        return out
    for part in qs.split("&"):
        if "=" in part:
            k, v = part.split("=", 1)
        else:
            k, v = part, ""
        # BUG: does not strip '?', does not URL-decode, overwrites repeated keys
        out[k] = [v]
    return out
''',
            "tests/test_public.py": '''from query import parse_query


def test_query_multi_and_decode() -> None:
    assert parse_query("?tag=a&tag=b&q=hello+world%21") == {
        "tag": ["a", "b"],
        "q": ["hello world!"],
    }
''',
        },
        hidden_tests={
            "test_hidden.py": '''from query import parse_query


def test_query_edge_cases() -> None:
    assert parse_query("") == {}
    assert parse_query("?") == {}
    assert parse_query("flag&a=1%3D2&a=3") == {"flag": [""], "a": ["1=2", "3"]}
''',
        },
    ),
    CodingTaskSpec(
        task_id="t14_cron_matcher",
        domain="parsers",
        title="Cron field matcher ranges and steps",
        goal="Fix match_cron_field in src/cron.py to support '*', '*/step', 'a-b', 'a-b/step', and comma lists with inclusive bounds.",
        repo_files={
            "src/cron.py": '''def match_cron_field(expr: str, value: int, min_val: int, max_val: int) -> bool:
    if value < min_val or value > max_val:
        return False
    if expr == "*":
        return True
    for part in expr.split(","):
        if "-" in part:
            # BUG: ignores /step on ranges and uses exclusive upper bound
            lo_s, hi_s = part.split("-", 1)
            if int(lo_s) <= value < int(hi_s):
                return True
        elif part.startswith("*/"):
            step = int(part[2:])
            if value % step == 0:
                return True
        else:
            if int(part) == value:
                return True
    return False
''',
            "tests/test_public.py": '''from cron import match_cron_field


def test_cron_range_and_step() -> None:
    assert match_cron_field("1-5", 5, 0, 59) is True
    assert match_cron_field("10-20/3", 13, 0, 59) is True
    assert match_cron_field("10-20/3", 14, 0, 59) is False
''',
        },
        hidden_tests={
            "test_hidden.py": '''from cron import match_cron_field


def test_cron_complex_lists_and_bounds() -> None:
    assert match_cron_field("1,3-5,10-16/2", 14, 0, 59) is True
    assert match_cron_field("1,3-5,10-16/2", 15, 0, 59) is False
    assert match_cron_field("*/5", 0, 0, 59) is True
    assert match_cron_field("*", 60, 0, 59) is False
    assert match_cron_field("1-5/2", 5, 1, 7) is True
''',
        },
    ),
    CodingTaskSpec(
        task_id="t15_template_engine",
        domain="parsers",
        title="Mustache template dotted keys & defaults",
        goal="Fix render_template in src/template.py to resolve dotted nested keys (e.g. {{ user.name }}), ignore whitespace inside braces, and support fallback defaults via '|default' (e.g. {{ user.nick | guest }}).",
        repo_files={
            "src/template.py": '''import re

_TOKEN_RE = re.compile(r"\\{\\{([^}]+)\\}\\}")


def render_template(template: str, context: dict[str, object]) -> str:
    def _replace(match: re.Match[str]) -> str:
        # BUG: does not support dotted lookup or '| default' fallback
        key = match.group(1)
        return str(context.get(key, ""))

    return _TOKEN_RE.sub(_replace, template)
''',
            "tests/test_public.py": '''from template import render_template


def test_dotted_and_default() -> None:
    ctx = {"user": {"name": "Alice"}}
    assert render_template("Hi {{ user.name }} ({{ user.role | guest }})", ctx) == "Hi Alice (guest)"
''',
        },
        hidden_tests={
            "test_hidden.py": '''from template import render_template


def test_deep_nested_and_falsy_values() -> None:
    ctx = {"a": {"b": {"count": 0, "flag": False}}}
    assert render_template("c={{ a.b.count | 9 }}, f={{ a.b.flag | true }}, m={{ a.x | none }}", ctx) == "c=0, f=False, m=none"
    assert render_template("{{ missing }}", {}) == ""
''',
        },
    ),
    # --- Domain 4: Pagination, Ledger & Business Logic ---
    CodingTaskSpec(
        task_id="t16_paginator",
        domain="business",
        title="1-indexed Paginator slice & total_pages",
        goal="Fix paginate_meta in src/paginator.py so 1-indexed page slicing and total_pages ceiling calculation are accurate for all valid inputs.",
        repo_files={
            "src/paginator.py": '''def paginate_meta(items: list[int], page: int, page_size: int) -> dict[str, object]:
    if page < 1 or page_size < 1:
        raise ValueError("page and page_size must be >= 1")
    # BUG: off-by-one start and floor division for total_pages
    start = page * page_size
    total_pages = len(items) // page_size
    return {
        "items": items[start : start + page_size],
        "page": page,
        "page_size": page_size,
        "total_items": len(items),
        "total_pages": total_pages,
    }
''',
            "tests/test_public.py": '''from paginator import paginate_meta


def test_first_page_and_total_pages() -> None:
    res = paginate_meta([1, 2, 3, 4, 5], page=1, page_size=2)
    assert res["items"] == [1, 2]
    assert res["total_pages"] == 3
''',
        },
        hidden_tests={
            "test_hidden.py": '''import pytest
from paginator import paginate_meta


def test_empty_tail_and_invalid() -> None:
    assert paginate_meta([], page=1, page_size=5)["total_pages"] == 0
    assert paginate_meta([1, 2, 3, 4], page=2, page_size=2)["items"] == [3, 4]
    assert paginate_meta([1, 2, 3, 4], page=2, page_size=2)["total_pages"] == 2
    assert paginate_meta([1, 2], page=3, page_size=2)["items"] == []
    with pytest.raises(ValueError):
        paginate_meta([1], page=0, page_size=1)
''',
        },
    ),
    CodingTaskSpec(
        task_id="t17_money_split",
        domain="business",
        title="Exact cent-level invoice splitter",
        goal="Fix split_amount in src/splitter.py so amounts are split into n shares in exact cents whose sum equals the original amount, distributing extra pennies 1 cent at a time to the earliest shares.",
        repo_files={
            "src/splitter.py": '''def split_amount(total_dollars: float, n: int) -> list[float]:
    if n <= 0:
        raise ValueError("n must be positive")
    if total_dollars < 0:
        raise ValueError("total_dollars must be non-negative")
    # BUG: naive rounding loses or gains cents
    share = round(total_dollars / n, 2)
    return [share for _ in range(n)]
''',
            "tests/test_public.py": '''from splitter import split_amount


def test_split_100_by_3() -> None:
    shares = split_amount(100.00, 3)
    assert shares == [33.34, 33.33, 33.33]
    assert round(sum(shares), 2) == 100.00
''',
        },
        hidden_tests={
            "test_hidden.py": '''import pytest
from splitter import split_amount


def test_split_various_pennies() -> None:
    assert split_amount(0.05, 3) == [0.02, 0.02, 0.01]
    assert split_amount(10.00, 4) == [2.50, 2.50, 2.50, 2.50]
    assert split_amount(0.00, 3) == [0.0, 0.0, 0.0]
    with pytest.raises(ValueError):
        split_amount(10.0, 0)
''',
        },
    ),
    CodingTaskSpec(
        task_id="t18_inventory_ledger",
        domain="business",
        title="Idempotent inventory reservation ledger",
        goal="Fix InventoryLedger in src/inventory.py so duplicate reserve(res_id, sku, qty) calls are idempotent and release(res_id) cannot double-release stock.",
        repo_files={
            "src/inventory.py": '''class InventoryLedger:
    def __init__(self, initial_stock: dict[str, int]) -> None:
        self._stock = dict(initial_stock)
        self._reservations: dict[str, tuple[str, int]] = {}

    def reserve(self, res_id: str, sku: str, qty: int) -> bool:
        if qty <= 0:
            raise ValueError("qty must be positive")
        # BUG: ignores existing res_id and double-deducts stock
        avail = self._stock.get(sku, 0)
        if avail < qty:
            return False
        self._stock[sku] = avail - qty
        self._reservations[res_id] = (sku, qty)
        return True

    def release(self, res_id: str) -> bool:
        if res_id not in self._reservations:
            return False
        sku, qty = self._reservations[res_id]
        # BUG: forgets to remove reservation, enabling double release
        self._stock[sku] = self._stock.get(sku, 0) + qty
        return True

    def available(self, sku: str) -> int:
        return self._stock.get(sku, 0)
''',
            "tests/test_public.py": '''from inventory import InventoryLedger


def test_idempotent_reserve_and_single_release() -> None:
    led = InventoryLedger({"gpu": 5})
    assert led.reserve("r1", "gpu", 3) is True
    assert led.reserve("r1", "gpu", 3) is True
    assert led.available("gpu") == 2
    assert led.release("r1") is True
    assert led.release("r1") is False
    assert led.available("gpu") == 5
''',
        },
        hidden_tests={
            "test_hidden.py": '''from inventory import InventoryLedger


def test_insufficient_stock_and_re_reserve_after_release() -> None:
    led = InventoryLedger({"cpu": 4})
    assert led.reserve("r1", "cpu", 5) is False
    assert led.available("cpu") == 4
    assert led.reserve("r2", "cpu", 4) is True
    assert led.reserve("r3", "cpu", 1) is False
    assert led.release("r2") is True
    assert led.available("cpu") == 4
''',
        },
    ),
    CodingTaskSpec(
        task_id="t19_discount_engine",
        domain="business",
        title="Cart discount ordering & zero floor",
        goal="Fix apply_discounts in src/discounts.py so percentage discount applies first, then flat coupon, final total is clamped to >= 0.00 and rounded to 2 decimals.",
        repo_files={
            "src/discounts.py": '''def apply_discounts(subtotal: float, pct_off: float = 0.0, flat_off: float = 0.0) -> float:
    if subtotal < 0 or pct_off < 0 or pct_off > 100 or flat_off < 0:
        raise ValueError("invalid discount arguments")
    # BUG: applies flat discount before percentage and allows negative total
    after_flat = subtotal - flat_off
    after_pct = after_flat * (1.0 - pct_off / 100.0)
    return round(after_pct, 2)
''',
            "tests/test_public.py": '''from discounts import apply_discounts


def test_discount_order_and_floor() -> None:
    assert apply_discounts(100.0, pct_off=20.0, flat_off=15.0) == 65.0
    assert apply_discounts(10.0, pct_off=10.0, flat_off=50.0) == 0.0
''',
        },
        hidden_tests={
            "test_hidden.py": '''import pytest
from discounts import apply_discounts


def test_discount_boundaries() -> None:
    assert apply_discounts(99.99, pct_off=10.0, flat_off=0.0) == 89.99
    assert apply_discounts(50.0, pct_off=100.0, flat_off=5.0) == 0.0
    with pytest.raises(ValueError):
        apply_discounts(100.0, pct_off=120.0)
    with pytest.raises(ValueError):
        apply_discounts(-1.0)
''',
        },
    ),
    CodingTaskSpec(
        task_id="t20_audit_diff",
        domain="business",
        title="Nested dictionary deep-diff",
        goal="Fix deep_diff in src/audit_diff.py to recursively compare nested dicts and report added, removed, and changed dotted paths without mutating inputs.",
        repo_files={
            "src/audit_diff.py": '''def deep_diff(old: dict[str, object], new: dict[str, object], prefix: str = "") -> dict[str, dict[str, object]]:
    # BUG: only compares top-level keys and misses nested dict differences
    added: dict[str, object] = {}
    removed: dict[str, object] = {}
    changed: dict[str, object] = {}
    for k in new:
        if k not in old:
            added[k] = new[k]
        elif old[k] != new[k]:
            changed[k] = {"old": old[k], "new": new[k]}
    for k in old:
        if k not in new:
            removed[k] = old[k]
    return {"added": added, "removed": removed, "changed": changed}
''',
            "tests/test_public.py": '''from audit_diff import deep_diff


def test_nested_diff() -> None:
    d = deep_diff({"db": {"host": "a", "port": 5432}}, {"db": {"host": "b", "ssl": True}})
    assert d["changed"] == {"db.host": {"old": "a", "new": "b"}}
    assert d["added"] == {"db.ssl": True}
    assert d["removed"] == {"db.port": 5432}
''',
        },
        hidden_tests={
            "test_hidden.py": '''from audit_diff import deep_diff


def test_deep_diff_type_change_and_identical() -> None:
    assert deep_diff({"a": {"x": 1}}, {"a": {"x": 1}}) == {
        "added": {},
        "removed": {},
        "changed": {},
    }
    d = deep_diff({"a": {"x": 1}}, {"a": 42})
    assert d["changed"] == {"a": {"old": {"x": 1}, "new": 42}}
    assert d["added"] == {}
    assert d["removed"] == {}
''',
        },
    ),
    # --- Domain 5: Graphs, Workflows & Dependencies ---
    CodingTaskSpec(
        task_id="t21_topo_sort",
        domain="graphs",
        title="Deterministic DAG topological sort with cycle detection",
        goal="Fix topo_sort in src/topo.py so nodes are returned in lexicographically smallest valid topological order (deps before node) and cycles raise ValueError.",
        repo_files={
            "src/topo.py": '''def topo_sort(deps: dict[str, list[str]]) -> list[str]:
    # deps[node] = list of prerequisites that must come BEFORE node
    # BUG: non-deterministic order and silently drops cycle nodes instead of raising ValueError
    in_deg: dict[str, int] = {n: 0 for n in deps}
    adj: dict[str, list[str]] = {n: [] for n in deps}
    for node, reqs in deps.items():
        for r in reqs:
            adj.setdefault(r, []).append(node)
            in_deg.setdefault(r, 0)
            in_deg[node] += 1
    queue = [n for n, d in in_deg.items() if d == 0]
    order: list[str] = []
    while queue:
        cur = queue.pop()
        order.append(cur)
        for nxt in adj.get(cur, []):
            in_deg[nxt] -= 1
            if in_deg[nxt] == 0:
                queue.append(nxt)
    return order
''',
            "tests/test_public.py": '''import pytest
from topo import topo_sort


def test_lexicographic_and_cycle() -> None:
    assert topo_sort({"b": ["a"], "c": ["a"], "a": []}) == ["a", "b", "c"]
    with pytest.raises(ValueError):
        topo_sort({"a": ["b"], "b": ["a"]})
''',
        },
        hidden_tests={
            "test_hidden.py": '''import pytest
from topo import topo_sort


def test_implicit_prereq_and_deterministic_heap() -> None:
    # 'z' depends on 'b' and 'a'; 'm' has no deps -> lexicographic order: a, b, m, z
    assert topo_sort({"z": ["b", "a"], "m": [], "b": [], "a": []}) == ["a", "b", "m", "z"]
    assert topo_sort({"b": ["a"]}) == ["a", "b"]
    with pytest.raises(ValueError):
        topo_sort({"a": ["b"], "b": ["c"], "c": ["a"], "d": []})
''',
        },
    ),
    CodingTaskSpec(
        task_id="t22_shortest_path",
        domain="graphs",
        title="BFS unweighted shortest path reconstruction",
        goal="Fix shortest_path in src/bfs.py to return the shortest path from start to goal as a list of nodes, [start] when start==goal, and None when unreachable.",
        repo_files={
            "src/bfs.py": '''from collections import deque


def shortest_path(graph: dict[str, list[str]], start: str, goal: str) -> list[str] | None:
    # BUG: mishandles start == goal and returns reversed path
    q: deque[str] = deque([start])
    parent: dict[str, str | None] = {start: None}
    while q:
        cur = q.popleft()
        for nxt in graph.get(cur, []):
            if nxt not in parent:
                parent[nxt] = cur
                if nxt == goal:
                    path = []
                    node: str | None = goal
                    while node is not None:
                        path.append(node)
                        node = parent[node]
                    return path
                q.append(nxt)
    return None
''',
            "tests/test_public.py": '''from bfs import shortest_path


def test_bfs_path_order_and_same_node() -> None:
    g = {"a": ["b", "c"], "b": ["d"], "c": ["d"], "d": []}
    assert shortest_path(g, "a", "d") in (["a", "b", "d"], ["a", "c", "d"])
    assert shortest_path(g, "a", "a") == ["a"]
''',
        },
        hidden_tests={
            "test_hidden.py": '''from bfs import shortest_path


def test_bfs_unreachable_and_cycle() -> None:
    g = {"a": ["b"], "b": ["a", "c"], "c": [], "z": []}
    assert shortest_path(g, "a", "c") == ["a", "b", "c"]
    assert shortest_path(g, "a", "z") is None
''',
        },
    ),
    CodingTaskSpec(
        task_id="t23_dep_resolver",
        domain="graphs",
        title="Transitive dependency resolver with cycles",
        goal="Fix resolve_transitive_deps in src/deps.py to return sorted unique transitive dependencies of target excluding target itself, safely terminating on cycles.",
        repo_files={
            "src/deps.py": '''def resolve_transitive_deps(graph: dict[str, list[str]], target: str) -> list[str]:
    # BUG: infinite recursion on cycles and includes target if cyclic
    found: set[str] = set()

    def dfs(node: str) -> None:
        for dep in graph.get(node, []):
            found.add(dep)
            dfs(dep)

    dfs(target)
    return sorted(found)
''',
            "tests/test_public.py": '''from deps import resolve_transitive_deps


def test_transitive_with_cycle() -> None:
    g = {"app": ["libA"], "libA": ["libB"], "libB": ["app", "libC"], "libC": []}
    assert resolve_transitive_deps(g, "app") == ["libA", "libB", "libC"]
''',
        },
        hidden_tests={
            "test_hidden.py": '''from deps import resolve_transitive_deps


def test_self_loop_and_missing_node() -> None:
    g = {"a": ["a", "b"], "b": ["c"], "c": ["b"]}
    assert resolve_transitive_deps(g, "a") == ["b", "c"]
    assert resolve_transitive_deps(g, "unknown") == []
''',
        },
    ),
    CodingTaskSpec(
        task_id="t24_task_scheduler",
        domain="graphs",
        title="Priority task scheduler tie-breaking & dedup",
        goal="Fix PriorityScheduler in src/scheduler.py so higher priority runs first, equal priorities preserve FIFO submission order, and completed/duplicate task_ids are not re-queued.",
        repo_files={
            "src/scheduler.py": '''import heapq


class PriorityScheduler:
    def __init__(self) -> None:
        self._heap: list[tuple[int, str]] = []
        self._seen: set[str] = set()

    def submit(self, task_id: str, priority: int) -> bool:
        # BUG: min-heap puts lower priority first and breaks ties alphabetically instead of FIFO
        if task_id in self._seen:
            return False
        self._seen.add(task_id)
        heapq.heappush(self._heap, (priority, task_id))
        return True

    def pop_next(self) -> str | None:
        if not self._heap:
            return None
        _, task_id = heapq.heappop(self._heap)
        return task_id
''',
            "tests/test_public.py": '''from scheduler import PriorityScheduler


def test_priority_and_fifo_ties() -> None:
    s = PriorityScheduler()
    s.submit("z_low", 1)
    s.submit("b_high", 10)
    s.submit("a_high", 10)
    assert s.pop_next() == "b_high"
    assert s.pop_next() == "a_high"
    assert s.pop_next() == "z_low"
''',
        },
        hidden_tests={
            "test_hidden.py": '''from scheduler import PriorityScheduler


def test_dedup_and_empty_pop() -> None:
    s = PriorityScheduler()
    assert s.submit("t1", 5) is True
    assert s.submit("t1", 99) is False
    assert s.pop_next() == "t1"
    assert s.submit("t1", 10) is False
    assert s.pop_next() is None
''',
        },
    ),
    CodingTaskSpec(
        task_id="t25_tree_flatten",
        domain="graphs",
        title="Nested tree flattener depth & path tracking",
        goal="Fix flatten_tree in src/tree_flat.py to return pre-order records {'id', 'depth', 'path'} where root depth is 0 and path joins ancestor ids with '/'.",
        repo_files={
            "src/tree_flat.py": '''def flatten_tree(node: dict[str, object]) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []

    def walk(cur: dict[str, object], depth: int, prefix: str) -> None:
        nid = str(cur["id"])
        # BUG: wrong path separator/leading slash and depth mutated incorrectly
        path = f"{prefix}/{nid}"
        out.append({"id": nid, "depth": depth + 1, "path": path})
        for child in cur.get("children") or []:
            walk(child, depth + 1, path)

    walk(node, 0, "")
    return out
''',
            "tests/test_public.py": '''from tree_flat import flatten_tree


def test_flatten_basic() -> None:
    tree = {"id": "root", "children": [{"id": "a", "children": [{"id": "a1"}]}]}
    assert flatten_tree(tree) == [
        {"id": "root", "depth": 0, "path": "root"},
        {"id": "a", "depth": 1, "path": "root/a"},
        {"id": "a1", "depth": 2, "path": "root/a/a1"},
    ]
''',
        },
        hidden_tests={
            "test_hidden.py": '''from tree_flat import flatten_tree


def test_flatten_siblings_and_leaf() -> None:
    assert flatten_tree({"id": "only"}) == [{"id": "only", "depth": 0, "path": "only"}]
    tree = {
        "id": "r",
        "children": [
            {"id": "c1", "children": []},
            {"id": "c2", "children": [{"id": "d1"}]},
        ],
    }
    assert flatten_tree(tree) == [
        {"id": "r", "depth": 0, "path": "r"},
        {"id": "c1", "depth": 1, "path": "r/c1"},
        {"id": "c2", "depth": 1, "path": "r/c2"},
        {"id": "d1", "depth": 2, "path": "r/c2/d1"},
    ]
''',
        },
    ),
    # --- Domain 6: Security, Routing & State Machines ---
    CodingTaskSpec(
        task_id="t26_path_guard",
        domain="security",
        title="Sandbox relative path traversal guard",
        goal="Fix sanitize_relpath in src/path_guard.py to normalize slashes, reject absolute paths, drive prefixes, null bytes, and any '..' traversal segments (even embedded mid-path).",
        repo_files={
            "src/path_guard.py": '''def sanitize_relpath(raw: str) -> str:
    # BUG: only checks startswith('..'), misses embedded '..' and backslashes
    if not raw or raw.startswith("/") or raw.startswith(".."):
        raise ValueError("unsafe path")
    return raw.strip()
''',
            "tests/test_public.py": '''import pytest
from path_guard import sanitize_relpath


def test_embedded_traversal_blocked() -> None:
    assert sanitize_relpath("src/app.py") == "src/app.py"
    with pytest.raises(ValueError):
        sanitize_relpath("src/../../etc/passwd")
''',
        },
        hidden_tests={
            "test_hidden.py": '''import pytest
from path_guard import sanitize_relpath


def test_backslashes_drives_nulls_and_normalization() -> None:
    assert sanitize_relpath("a\\\\b/./c.txt") == "a/b/c.txt"
    for bad in ["", "/", "\\\\server\\\\share", "C:/windows", "a\\\\..\\\\b", "ok\\x00.txt", ".."]:
        with pytest.raises(ValueError):
            sanitize_relpath(bad)
''',
        },
    ),
    CodingTaskSpec(
        task_id="t27_rbac_matcher",
        domain="security",
        title="RBAC colon-delimited wildcard permission matcher",
        goal="Fix has_permission in src/rbac.py so '*' matches everything, 'scope:*' matches any action inside 'scope:' (at colon boundary only), and 'repo:read' does NOT match 'repo:read_all'.",
        repo_files={
            "src/rbac.py": '''def has_permission(granted: list[str], required: str) -> bool:
    for perm in granted:
        if perm == "*":
            return True
        # BUG: startswith allows 'repo:read' to match 'repo:read_all' and fails on 'repo:*'
        if required.startswith(perm):
            return True
    return False
''',
            "tests/test_public.py": '''from rbac import has_permission


def test_rbac_exact_and_wildcard() -> None:
    assert has_permission(["repo:read"], "repo:read") is True
    assert has_permission(["repo:read"], "repo:read_all") is False
    assert has_permission(["repo:*"], "repo:write") is True
''',
        },
        hidden_tests={
            "test_hidden.py": '''from rbac import has_permission


def test_rbac_nested_scopes_and_spoofing() -> None:
    assert has_permission(["*"], "billing:refund") is True
    assert has_permission(["repo:*"], "repo:pr:merge") is True
    assert has_permission(["repo:*"], "repository:read") is False
    assert has_permission(["repo:pr:*"], "repo:pr:read") is True
    assert has_permission(["repo:pr:*"], "repo:issue:read") is False
''',
        },
    ),
    CodingTaskSpec(
        task_id="t28_url_router",
        domain="security",
        title="HTTP path router static priority & params",
        goal="Fix Router in src/router.py to normalize trailing slashes, match {param} path segments, and prioritize exact static routes over parameterized routes regardless of registration order.",
        repo_files={
            "src/router.py": '''class Router:
    def __init__(self) -> None:
        self._routes: list[tuple[str, str]] = []

    def add(self, pattern: str, handler: str) -> None:
        self._routes.append((pattern, handler))

    def match(self, path: str) -> tuple[str, dict[str, str]] | None:
        # BUG: first-registered wins over static specificity & trailing slashes break match
        p_parts = path.strip("/").split("/")
        for pattern, handler in self._routes:
            r_parts = pattern.strip("/").split("/")
            if len(p_parts) != len(r_parts):
                continue
            params: dict[str, str] = {}
            ok = True
            for rp, pp in zip(r_parts, p_parts, strict=True):
                if rp.startswith("{") and rp.endswith("}"):
                    params[rp[1:-1]] = pp
                elif rp != pp:
                    ok = False
                    break
            if ok:
                return handler, params
        return None
''',
            "tests/test_public.py": '''from router import Router


def test_static_takes_priority_over_param() -> None:
    r = Router()
    r.add("/users/{id}", "get_user")
    r.add("/users/me", "get_me")
    assert r.match("/users/me") == ("get_me", {})
    assert r.match("/users/42") == ("get_user", {"id": "42"})
''',
        },
        hidden_tests={
            "test_hidden.py": '''from router import Router


def test_trailing_slash_and_multi_params() -> None:
    r = Router()
    r.add("/orgs/{org}/repos/{repo}", "get_repo")
    r.add("/orgs/{org}/repos/new", "new_repo")
    assert r.match("/orgs/acme/repos/new/") == ("new_repo", {"org": "acme"})
    assert r.match("/orgs/acme/repos/core/") == ("get_repo", {"org": "acme", "repo": "core"})
    assert r.match("/unknown") is None
''',
        },
    ),
    CodingTaskSpec(
        task_id="t29_order_fsm",
        domain="security",
        title="Order state machine transition guard & history",
        goal="Fix OrderFSM in src/order_fsm.py so only valid transitions (PENDING->PAID|CANCELLED, PAID->SHIPPED|CANCELLED, SHIPPED->DELIVERED) succeed, illegal transitions raise ValueError, and history tracks all states.",
        repo_files={
            "src/order_fsm.py": '''class OrderFSM:
    def __init__(self) -> None:
        self.state = "PENDING"
        self.history: list[str] = ["PENDING"]

    def transition(self, target: str) -> None:
        # BUG: allows any state transition and does not append to history
        self.state = target
''',
            "tests/test_public.py": '''import pytest
from order_fsm import OrderFSM


def test_valid_and_illegal_transitions() -> None:
    fsm = OrderFSM()
    fsm.transition("PAID")
    fsm.transition("SHIPPED")
    assert fsm.history == ["PENDING", "PAID", "SHIPPED"]
    with pytest.raises(ValueError):
        fsm.transition("CANCELLED")
''',
        },
        hidden_tests={
            "test_hidden.py": '''import pytest
from order_fsm import OrderFSM


def test_terminal_states_cannot_transition() -> None:
    fsm = OrderFSM()
    fsm.transition("CANCELLED")
    with pytest.raises(ValueError):
        fsm.transition("PAID")
    assert fsm.state == "CANCELLED"
    assert fsm.history == ["PENDING", "CANCELLED"]

    fsm2 = OrderFSM()
    for st in ["PAID", "SHIPPED", "DELIVERED"]:
        fsm2.transition(st)
    with pytest.raises(ValueError):
        fsm2.transition("CANCELLED")
''',
        },
    ),
    CodingTaskSpec(
        task_id="t30_log_redactor",
        domain="security",
        title="Secret & Bearer token log redactor",
        goal="Fix redact_secrets in src/redactor.py to mask Bearer tokens, sk-... API keys, and key/token/password query/assignment values as '[REDACTED]' without corrupting surrounding text.",
        repo_files={
            "src/redactor.py": '''import re


def redact_secrets(line: str) -> str:
    # BUG: misses Bearer tokens, sk- keys, and truncates rest of line after api_key=
    return re.sub(r"api_key=.*", "api_key=[REDACTED]", line)
''',
            "tests/test_public.py": '''from redactor import redact_secrets


def test_redact_bearer_and_query() -> None:
    msg = "GET /v1?api_key=secret123&mode=fast Authorization: Bearer tok_abc999 done"
    out = redact_secrets(msg)
    assert "secret123" not in out
    assert "tok_abc999" not in out
    assert "mode=fast" in out
    assert "done" in out
''',
        },
        hidden_tests={
            "test_hidden.py": '''from redactor import redact_secrets


def test_redact_sk_keys_and_passwords() -> None:
    msg = 'user=alice password=my_pass_1 key="sk-proj-99887766" ok=true'
    out = redact_secrets(msg)
    assert "my_pass_1" not in out
    assert "sk-proj-99887766" not in out
    assert "user=alice" in out
    assert "ok=true" in out
''',
        },
    ),
]
