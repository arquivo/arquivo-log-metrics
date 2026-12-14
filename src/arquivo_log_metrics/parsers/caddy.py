"""Caddy v2 JSON access log (``http.log.access``, ``format json``)."""

from datetime import datetime

from ..record import FIELD_DURATION
from .clock import LocalClock

try:
    import orjson

    _loads = orjson.loads
    _JSONError: type[Exception] = orjson.JSONDecodeError
except ImportError:  # pragma: no cover - depends on the environment
    import json

    _loads = json.loads
    _JSONError = ValueError

FORMAT = "caddy:json"


def _text(d: dict, key: str) -> bytes:
    v = d.get(key)
    if v is None:
        return b""
    if not isinstance(v, str):
        raise TypeError(key)
    return v.encode()


def _header(headers: dict, name: str) -> bytes:
    v = headers.get(name)
    if isinstance(v, list):
        v = v[0] if v else ""
    return v.encode() if isinstance(v, str) else b""


class CaddyParser:
    name = FORMAT
    # How Caddy reports blocked requests is not decided yet, so the block reason is absent.
    fields = frozenset({FIELD_DURATION})

    def __init__(self, clock: LocalClock, default_vhost: bytes | None = None):
        self.clock = clock
        self.default_vhost = default_vhost

    def parse(self, line: bytes) -> tuple | str:
        try:
            o = _loads(line)
        except (_JSONError, UnicodeDecodeError):
            return "bad_json"
        if not isinstance(o, dict):
            return "bad_json"
        req = o.get("request")
        logger = o.get("logger")
        if not isinstance(req, dict) or (
            logger is not None and not (isinstance(logger, str) and logger.startswith("http.log.access"))
        ):
            return "not_access_log"
        try:
            ts = o["ts"]
            epoch = int(ts) if isinstance(ts, int | float) else int(datetime.fromisoformat(ts).timestamp())
            bucket = self.clock.bucket(epoch)
            status = int(o["status"])
            nbytes = int(o.get("size") or 0)
            duration = o.get("duration")
            duration = None if duration is None else round(float(duration) * 1_000_000)
            path, sep, query = _text(req, "uri").partition(b"?")
            host = _text(req, "host")
            client_ip = _text(req, "client_ip") or _text(req, "remote_ip")
            method = _text(req, "method")
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            return "bad_field"

        headers = req.get("headers")
        if not isinstance(headers, dict):
            headers = {}
        return (
            epoch,
            bucket,
            client_ip,
            host or self.default_vhost,
            method,
            path,
            query if sep else None,
            status,
            nbytes,
            duration,
            _header(headers, "User-Agent"),
            _header(headers, "Referer"),
            None,
        )
