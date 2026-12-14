"""Classification of records into counters.

The hot path (`Classifier.add`) turns each record into a compact key — local hour, service, method, status,
flags, duration range — and adds 1 request, its bytes and its duration to that key. Keys are few (thousands
per day), so `expand` turns them into the per-metric counters once, at the end of an input.
"""

import re
import socket
from collections import defaultdict

from .config import SITE, Config
from .metrics import (
    DURATION_BOUNDS,
    DURATION_GE_10S_FROM,
    DURATION_NAMES,
    METHOD_NAMES,
    WATCHED_STATUSES,
)

# Bump when the meaning of a rule in this module changes, so `pending --outdated` lists older partials.
RULES_VERSION = 1

INTERNAL = 1
MONITORING = 2
BLOCKED_IP = 4
BLOCKED_USERAGENT = 8
BLOCKED_SIGNATURE = 16
BLOCKED_OTHER = 32
ROBOT = 64
IPV6 = 128
PAGE = 256
BLOCKED = BLOCKED_IP | BLOCKED_USERAGENT | BLOCKED_SIGNATURE | BLOCKED_OTHER
EXCLUDED = INTERNAL | MONITORING | BLOCKED

FLAG_METRICS = (
    (INTERNAL, "requests_internal"),
    (MONITORING, "requests_monitoring"),
    (BLOCKED_IP, "requests_blocked_ip"),
    (BLOCKED_USERAGENT, "requests_blocked_useragent"),
    (BLOCKED_SIGNATURE, "requests_blocked_signature"),
    (BLOCKED_OTHER, "requests_blocked_other"),
    (ROBOT, "requests_declared_robot"),
    (IPV6, "requests_ipv6"),
)
BLOCK_REASONS = {b"ip": BLOCKED_IP, b"useragent": BLOCKED_USERAGENT, b"signature": BLOCKED_SIGNATURE}
METHODS = {b"GET": 0, b"HEAD": 1, b"POST": 2}
WATCHED = frozenset(WATCHED_STATUSES)
# pywb timestamp segment: up to 14 digits, then an optional modifier such as ``mp_`` or ``im_``.
REPLAY_SEGMENT_RE = re.compile(rb"^[0-9]{1,14}([a-z]{2}_)?$")
CACHE_LIMIT = 300_000


def status_code(status: int) -> int:
    """Statuses worth counting on their own stay as they are; the others become their class (``x00``)."""
    if status in WATCHED:
        return status
    if 100 <= status < 600:
        return status // 100 * 100
    return 0


def duration_range(us: int) -> int:
    for i, bound in enumerate(DURATION_BOUNDS):
        if us < bound:
            return i
    return len(DURATION_BOUNDS)


def first_segment(path: bytes) -> bytes:
    end = path.find(b"/", 1)
    return path[1:] if end < 0 else path[1:end]


class Classifier:
    def __init__(self, config: Config):
        self.config = config
        self.acc: dict[tuple, list[int]] = {}
        self._ip_cache: dict[bytes, int] = {}
        self._ua_cache: dict[bytes, int] = {}
        self._robots = (
            re.compile("|".join(f"(?:{p})" for p in config.robot_patterns).encode(), re.IGNORECASE)
            if config.robot_patterns
            else None
        )
        # Services by the first segment of their prefixes, so a path is only checked against a few rules.
        self._services: dict[bytes, list] = defaultdict(list)
        for service in config.services:
            for rule in service.paths:
                self._services[first_segment(rule.prefix)].append(
                    (
                        service.name,
                        service.methods,
                        rule.prefix,
                        rule.prefix + b"/",
                        rule.pattern,
                        rule.since,
                        rule.until,
                    )
                )
        self._services = dict(self._services)
        # Networks as integers: (is IPv4, network address, mask). Much faster than `ipaddress` membership,
        # which matters because a day has millions of distinct client addresses.
        self._networks = [
            (bit, [(n.version == 4, int(n.network_address), int(n.netmask)) for n in networks])
            for bit, networks in (
                (INTERNAL, config.internal_networks),
                (MONITORING, config.monitoring_networks),
            )
        ]
        self._pages = config.pages
        self._static = config.static_extensions
        self._page_ext = config.page_extensions
        self._page_exclude = tuple((p, p + b"/") for p in config.page_exclude_prefixes)
        self._replay = config.replay

    # -- per distinct value, cached --------------------------------------------------------------------

    def ip_flags(self, ip: bytes) -> int:
        try:
            text = ip.decode("ascii")
        except UnicodeDecodeError:
            return 0
        try:
            n, v4 = int.from_bytes(socket.inet_pton(socket.AF_INET, text)), True
            flags = 0
        except (OSError, ValueError):  # ValueError: a NUL byte, seen in a corrupt line
            try:
                n, v4 = int.from_bytes(socket.inet_pton(socket.AF_INET6, text)), False
            except (OSError, ValueError):
                return 0
            flags = IPV6
            if n >> 32 == 0xFFFF:  # IPv4-mapped (::ffff:a.b.c.d) is matched as IPv4
                n, v4 = n & 0xFFFFFFFF, True
        for bit, networks in self._networks:
            for net_v4, net, mask in networks:
                if net_v4 is v4 and n & mask == net:
                    flags |= bit
                    break
        return flags

    def ua_flags(self, ua: bytes) -> int:
        flags = 0
        if self._robots is not None and self._robots.search(ua):
            flags |= ROBOT
        low = ua.lower()
        if any(m in low for m in self.config.monitoring_user_agents):
            flags |= MONITORING
        return flags

    def is_page(self, path: bytes) -> bool:
        """Best-effort page view: not a static asset, an allowed extension if the config lists them, not
        excluded, and for replay a page modifier."""
        last = path[path.rfind(b"/") + 1 :]
        dot = last.rfind(b".")
        ext = last[dot + 1 :].lower() if dot >= 0 else b""
        if ext in self._static or (self._page_ext is not None and ext not in self._page_ext):
            return False
        for prefix, prefix_slash in self._page_exclude:
            if path == prefix or path.startswith(prefix_slash):
                return False
        for rule in self._replay:
            if path.startswith(rule.prefix):
                segment = path[len(rule.prefix) :].split(b"/", 1)[0]
                m = REPLAY_SEGMENT_RE.match(segment)
                return m is not None and (m.group(1) or b"") in rule.page_modifiers
        return True

    def service(self, method: bytes, path: bytes, day: str) -> str | None:
        rules = self._services.get(first_segment(path))
        if rules is None:
            return None
        for name, methods, prefix, prefix_slash, pattern, since, until in rules:
            if (
                method in methods
                and (path == prefix or path.startswith(prefix_slash))
                and (pattern is None or pattern.match(path))
                and (since is None or day >= since)
                and (until is None or day < until)
            ):
                return name
        return None

    # -- per line --------------------------------------------------------------------------------------

    def add(self, r: tuple) -> None:
        _ts, bucket, ip, _vhost, method, path, _query, status, nbytes, duration, ua, _referer, block = r

        flags = self._ip_cache.get(ip)
        if flags is None:
            if len(self._ip_cache) > CACHE_LIMIT:
                self._ip_cache.clear()
            flags = self._ip_cache[ip] = self.ip_flags(ip)
        u = self._ua_cache.get(ua)
        if u is None:
            if len(self._ua_cache) > CACHE_LIMIT:
                self._ua_cache.clear()
            u = self._ua_cache[ua] = self.ua_flags(ua)
        flags |= u
        if block:
            flags |= BLOCK_REASONS.get(block, BLOCKED_OTHER)

        m = METHODS.get(method, 3)
        if (
            self._pages
            and m == 0
            and not flags & EXCLUDED
            and (200 <= status < 300 or status == 304)
            and self.is_page(path)
        ):
            flags |= PAGE

        if duration is None:
            d = -1
            duration = 0
        elif duration < 10_000:
            d = 0
        else:
            d = duration_range(duration)

        key = (bucket, self.service(method, path, bucket[:10]), m, status_code(status), flags, d)
        v = self.acc.get(key)
        if v is None:
            self.acc[key] = [1, nbytes, duration]
        else:
            v[0] += 1
            v[1] += nbytes
            v[2] += duration


def merge_acc(into: dict[tuple, list[int]], other: dict[tuple, list[int]]) -> None:
    for key, (c, b, d) in other.items():
        v = into.get(key)
        if v is None:
            into[key] = [c, b, d]
        else:
            v[0] += c
            v[1] += b
            v[2] += d


def _status_metrics(code: int) -> tuple[str, ...]:
    if code == 0:
        return ("status_other",)
    if code in WATCHED:
        return (f"status_{code // 100}xx", f"status_{code}")
    return (f"status_{code // 100}xx",)


def expand(acc: dict[tuple, list[int]], measured: list[str], measured_hourly: list[str]) -> dict:
    """``{day: {"scopes": {scope: {metric: n}}, "hours": {HH: {scope: {metric: n}}}}}``, without zeros and
    without metrics that are not in `measured`."""
    scope_ok = frozenset(measured)
    hour_ok = frozenset(measured_hourly)
    days: dict = {}
    for (bucket, service, m, code, flags, d), (count, nbytes, duration) in acc.items():
        day, hour = bucket[:10], bucket[11:13]
        entry = days.get(day)
        if entry is None:
            entry = days[day] = {"scopes": {}, "hours": {}}

        inc: list[tuple[str, int]] = [("requests", count), ("bytes_sent", nbytes), (METHOD_NAMES[m], count)]
        if not flags & EXCLUDED:
            inc.append(("requests_filtered", count))
        if flags & PAGE:
            inc.append(("pages", count))
        inc.extend((name, count) for bit, name in FLAG_METRICS if flags & bit)
        inc.extend((name, count) for name in _status_metrics(code))
        if d >= 0:
            inc += [("duration_count", count), ("duration_us_sum", duration), (DURATION_NAMES[d], count)]

        hourly = [("requests", count), ("bytes_sent", nbytes)]
        if code // 100 == 5:
            hourly.append(("status_5xx", count))
        if d >= DURATION_GE_10S_FROM:
            hourly.append(("duration_ge_10s", count))

        for scope in (SITE,) if service is None else (SITE, service):
            counters = entry["scopes"].setdefault(scope, {})
            for name, n in inc:
                if n and name in scope_ok:
                    counters[name] = counters.get(name, 0) + n
            counters = entry["hours"].setdefault(hour, {}).setdefault(scope, {})
            for name, n in hourly:
                if n and name in hour_ok:
                    counters[name] = counters.get(name, 0) + n
    return days
