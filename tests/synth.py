"""Synthetic access log lines for tests: documentation and private addresses, example hosts only."""

import gzip
import io
import json
import random
import tarfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

IPS = [
    "192.0.2.10",
    "192.0.2.11",
    "198.51.100.23",
    "203.0.113.5",
    "2001:db8::7",
    "2001:db8::1:2",
    "10.0.0.1",  # internal
    "193.136.7.12",  # monitoring (icinga)
    "::ffff:192.168.1.4",  # internal, IPv4-mapped
]
UAS = [
    "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0",
    "Mozilla/5.0 (compatible; ExampleBot/1.0; +https://example.org/bot)",
    "python-requests/2.32.3",
    'Odd \\"quoted\\" agent with spaces',
    "HostTracker/2.0",
    "-",
]
TARGETS = [
    "/",
    "/page/search?query=example",
    "/textsearch?q=example&maxItems=10",
    "/textsearchX",
    "/imagesearch?q=x",
    "/wayback/cdx?url=example.pt",
    "/wayback/timemap/link/https://example.pt/",
    "/wayback/20240101120000/https://example.pt/",
    "/wayback/20240101120000mp_/https://example.pt/",
    "/wayback/20240101120000im_/https://example.pt/logo.png",
    "/noFrame/replay/20240101120000/https://example.pt/",
    "/services/savepagenow?url=x",
    "/save/now/record/https://example.pt/",
    "/services/complete-page",
    "/noFrame/patching/record/x",
    "/arquivo404server?url=x",
    "/arquivo404.js",
    "/static/app.css",
    "/img/a.PNG",
]
METHODS = ["GET"] * 8 + ["HEAD", "POST", "OPTIONS"]
STATUSES = [200] * 10 + [204, 301, 304, 403, 404, 429, 500, 503, 101]
DURATIONS = [500, 15_000, 150_000, 1_500_000, 15_000_000, 75_000_000]
BLOCKS = ["-"] * 10 + ["ip", "useragent", "signature", "other"]


def apache_ts(dt: datetime) -> str:
    return f"{dt.day:02d}/{MONTHS[dt.month - 1]}/{dt.year}:{dt:%H:%M:%S} +0000"


def line(fmt: str, rnd: random.Random, dt: datetime) -> str:
    ip, ua, target = rnd.choice(IPS), rnd.choice(UAS), rnd.choice(TARGETS)
    method, status = rnd.choice(METHODS), rnd.choice(STATUSES)
    nbytes = rnd.choice(["-", str(rnd.randint(0, 100_000))])
    dur, ref = rnd.choice(DURATIONS), rnd.choice(["-", "https://arquivo.pt/", ""])
    if fmt == "caddy:json":
        return json.dumps(
            {
                "level": "info",
                "ts": dt.timestamp(),
                "logger": "http.log.access",
                "msg": "handled request",
                "request": {
                    "client_ip": ip,
                    "proto": "HTTP/1.1",
                    "method": method,
                    "host": "arquivo.pt",
                    "uri": target,
                    "headers": {"User-Agent": [ua.replace("\\", "")]},
                },
                "duration": dur / 1e6,
                "size": 0 if nbytes == "-" else int(nbytes),
                "status": status,
            }
        )
    request = rnd.choice([f"{method} {target} HTTP/1.1"] * 30 + ["-", "GARBAGE"])
    head = f"{ip} - - [{apache_ts(dt)}]"
    tail = f'"{request}" {status} {nbytes} "{ref}" "{ua}"'
    if fmt == "apache:combined":
        return f"{head} {tail}"
    if fmt == "apache:vhost":
        return f"{head} memorial.example.pt {tail} {dur}"
    if fmt == "apache:reqtime":
        return f"{head} {tail} {dur}"
    return f"{head} {tail} {dur} {rnd.choice(BLOCKS)}"


def day_lines(fmt: str, day: str, n: int, seed: int = 1, spill: bool = True) -> list[str]:
    """`n` lines of a UTC day in time order, plus (with `spill`) a few from just before midnight."""
    rnd = random.Random(seed)
    start = datetime.fromisoformat(day).replace(tzinfo=UTC)
    times = sorted(start + timedelta(seconds=rnd.randrange(86_400)) for _ in range(n))
    if spill:
        times = [start - timedelta(seconds=5), *times]
    out = [line(fmt, rnd, t) for t in times]
    out.insert(n // 2, "a malformed line")
    return out


def write_tar_gz(path: Path, members: dict[str, list[str]], gzip_members: bool = False) -> Path:
    with tarfile.open(path, "w:gz") as tar:
        for name, lines in members.items():
            data = ("\n".join(lines) + "\n").encode()
            if gzip_members:
                data, name = gzip.compress(data), name + ".gz"
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


def split_servers(lines: list[str], servers: int, seed: int = 2) -> list[list[str]]:
    rnd = random.Random(seed)
    out: list[list[str]] = [[] for _ in range(servers)]
    for ln in lines:
        out[rnd.randrange(servers)].append(ln)
    return out
