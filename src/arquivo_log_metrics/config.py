"""Per-log configuration file (TOML).

Rules match the parsed path (no query string) as bytes, on a segment boundary: the prefix ``/textsearch``
matches ``/textsearch`` and ``/textsearch/x`` but not ``/textsearchX``.
"""

import hashlib
import ipaddress
import re
import tomllib
from dataclasses import dataclass, field
from datetime import date
from importlib import resources
from pathlib import Path

from .parsers import AUTO, FORMATS

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
SITE = "site"


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class PathRule:
    prefix: bytes
    pattern: re.Pattern[bytes] | None = None
    since: str | None = None
    """First local day (``YYYY-MM-DD``) the rule applies to, inclusive."""
    until: str | None = None
    """Local day the rule stops applying, exclusive."""


@dataclass(frozen=True)
class Service:
    name: str
    title: str
    methods: frozenset[bytes]
    paths: tuple[PathRule, ...]


@dataclass(frozen=True)
class ReplayRule:
    prefix: bytes
    page_modifiers: frozenset[bytes]


@dataclass
class Config:
    log: str
    format: str
    timezone: str
    default_vhost: bytes | None
    internal_networks: list
    monitoring_networks: list
    monitoring_user_agents: list[bytes]
    robot_patterns: list[str]
    pages: bool
    static_extensions: frozenset[bytes]
    page_extensions: frozenset[bytes] | None
    """When set, only paths with one of these extensions (``b""``: none) are pages."""
    page_exclude_prefixes: tuple[bytes, ...]
    replay: tuple[ReplayRule, ...]
    services: tuple[Service, ...]
    sha256: str
    text: str = field(repr=False)

    @property
    def scopes(self) -> list[str]:
        return [SITE, *(s.name for s in self.services)]


def builtin_robot_patterns() -> list[str]:
    text = resources.files(__package__).joinpath("data/robots.txt").read_text(encoding="utf-8")
    return [line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]


def load_config(path: str | Path) -> Config:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as e:
        raise ConfigError(f"cannot read config {path}: {e.strerror}") from None
    return parse_config(text, str(path))


def _list(d: dict, key: str, where: str, default=()) -> list:
    v = d.get(key, list(default))
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ConfigError(f"{where}: {key} must be a list of strings")
    return v


def _prefix(p, where: str) -> bytes:
    if not isinstance(p, str) or not p.startswith("/"):
        raise ConfigError(f"{where}: prefix must be a string starting with '/'")
    return (p.rstrip("/") or "/").encode()


def _day(v, where: str, key: str) -> str | None:
    if v is None:
        return None
    if isinstance(v, date):
        return v.isoformat()
    try:
        return date.fromisoformat(v).isoformat()
    except (TypeError, ValueError):
        raise ConfigError(f"{where}: {key} must be a date (YYYY-MM-DD)") from None


def _networks(values: list[str], where: str) -> list:
    out = []
    for v in values:
        try:
            out.append(ipaddress.ip_network(v, strict=False))
        except ValueError:
            raise ConfigError(f"{where}: invalid network {v!r}") from None
    return out


def parse_config(text: str, source: str = "<config>") -> Config:
    try:
        c = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{source}: {e}") from None

    log = c.get("log")
    if not isinstance(log, str) or not log:
        raise ConfigError(f"{source}: 'log' (the log name, e.g. \"arquivo.pt\") is required")
    fmt = c.get("format", AUTO)
    if fmt != AUTO and fmt not in FORMATS:
        raise ConfigError(f"{source}: unknown format {fmt!r}; known: {', '.join(FORMATS)}, {AUTO}")
    tz = c.get("timezone", "Europe/Lisbon")
    try:
        from zoneinfo import ZoneInfo

        ZoneInfo(tz)
    except Exception:
        raise ConfigError(f"{source}: unknown time zone {tz!r}") from None
    vhost = c.get("default_vhost")

    filters = c.get("filters", {})
    internal = filters.get("internal", {})
    monitoring = filters.get("monitoring", {})

    robots = c.get("robots", {})
    robot_patterns = (builtin_robot_patterns() if robots.get("builtin", True) else []) + _list(
        robots, "patterns", f"{source} [robots]"
    )
    for p in robot_patterns:
        try:
            re.compile(p)
        except re.error as e:
            raise ConfigError(f"{source} [robots]: invalid pattern {p!r}: {e}") from None

    pages = c.get("pages", {})
    replay = []
    for i, r in enumerate(pages.get("replay", [])):
        where = f"{source} [[pages.replay]] #{i + 1}"
        replay.append(
            ReplayRule(
                _prefix(r.get("prefix"), where) + b"/",
                frozenset(m.encode() for m in _list(r, "page_modifiers", where, [""])),
            )
        )

    services = []
    seen = {SITE}
    for i, s in enumerate(c.get("services", [])):
        where = f"{source} [[services]] #{i + 1}"
        name = s.get("name")
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise ConfigError(f"{where}: name must match {NAME_RE.pattern}")
        if name in seen:
            raise ConfigError(f"{where}: duplicate service name {name!r}")
        seen.add(name)
        rules = []
        for j, p in enumerate(s.get("paths", [])):
            pw = f"{where} paths #{j + 1}"
            pattern = p.get("pattern")
            try:
                pattern = re.compile(pattern.encode()) if pattern else None
            except re.error as e:
                raise ConfigError(f"{pw}: invalid pattern: {e}") from None
            rules.append(
                PathRule(
                    _prefix(p.get("prefix"), pw),
                    pattern,
                    _day(p.get("since"), pw, "since"),
                    _day(p.get("until"), pw, "until"),
                )
            )
        if not rules:
            raise ConfigError(f"{where}: at least one entry in paths is required")
        services.append(
            Service(
                name,
                s.get("title", name),
                frozenset(m.upper().encode() for m in _list(s, "methods", where, ["GET"])),
                tuple(rules),
            )
        )

    return Config(
        log=log,
        format=fmt,
        timezone=tz,
        default_vhost=vhost.encode() if isinstance(vhost, str) else None,
        internal_networks=_networks(_list(internal, "networks", f"{source} [filters.internal]"), source),
        monitoring_networks=_networks(
            _list(monitoring, "networks", f"{source} [filters.monitoring]"), source
        ),
        monitoring_user_agents=[
            u.lower().encode() for u in _list(monitoring, "user_agents", f"{source} [filters.monitoring]")
        ],
        robot_patterns=robot_patterns,
        pages=bool(pages.get("enabled", False)),
        static_extensions=frozenset(
            e.lower().lstrip(".").encode() for e in _list(pages, "static_extensions", f"{source} [pages]")
        ),
        page_extensions=(
            frozenset(e.lower().lstrip(".").encode() for e in _list(pages, "extensions", f"{source} [pages]"))
            if "extensions" in pages
            else None
        ),
        page_exclude_prefixes=tuple(
            _prefix(p, f"{source} [pages]") for p in _list(pages, "exclude_prefixes", f"{source} [pages]")
        ),
        replay=tuple(replay),
        services=tuple(services),
        sha256=hashlib.sha256(text.encode()).hexdigest(),
        text=text,
    )
