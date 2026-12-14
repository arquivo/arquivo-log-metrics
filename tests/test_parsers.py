import pytest

from arquivo_log_metrics.parsers import detect, make_parser
from arquivo_log_metrics.parsers.clock import LocalClock
from arquivo_log_metrics.record import Record


def parse(fmt, line, tz="UTC", vhost=None):
    r = make_parser(fmt, LocalClock(tz), vhost).parse(line.encode())
    return r if isinstance(r, str) else Record._make(r)


COMBINEDREQTIME = (
    "192.0.2.10 - - [03/Dec/2026:14:05:10 +0000] "
    '"GET /wayback/20240101120000/https://example.pt/ HTTP/1.1" 200 51234 '
    '"https://arquivo.pt/page/search?query=example" '
    '"Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0" 183421 -'
)


def test_combinedreqtime():
    r = parse("apache:combinedreqtime", COMBINEDREQTIME, vhost=b"arquivo.pt")
    assert r.client_ip == b"192.0.2.10"
    assert r.ts == 1796306710
    assert r.bucket == "2026-12-03T14"
    assert r.vhost == b"arquivo.pt"
    assert (r.method, r.path, r.query) == (b"GET", b"/wayback/20240101120000/https://example.pt/", None)
    assert (r.status, r.bytes_sent, r.duration_us, r.block_reason) == (200, 51234, 183421, b"")
    assert r.referer == b"https://arquivo.pt/page/search?query=example"
    assert r.user_agent.startswith(b"Mozilla/5.0 (X11") and r.user_agent.endswith(b"Firefox/133.0")


def test_query_ipv6_and_block_reason():
    r = parse(
        "apache:combinedreqtime",
        '2001:db8::7 - - [03/Dec/2026:14:05:12 +0000] "GET /wayback/cdx?url=example.pt&output=json HTTP/1.1" '
        '403 199 "-" "ExampleBot/1.0" 312 useragent',
    )
    assert (r.client_ip, r.path, r.query) == (b"2001:db8::7", b"/wayback/cdx", b"url=example.pt&output=json")
    assert (r.status, r.block_reason, r.referer) == (403, b"useragent", b"-")


def test_escaped_quotes_and_spaces_in_fields():
    r = parse(
        "apache:combinedreqtime",
        '192.0.2.1 - - [03/Dec/2026:14:05:10 +0000] "GET /a\\"b HTTP/1.1" 200 5 "x \\" \\"y" '
        '"agent \\"with\\" \\" \\" quotes" 1 -',
    )
    assert r.path == b'/a\\"b'
    assert r.referer == b'x \\" \\"y'
    assert r.user_agent == b'agent \\"with\\" \\" \\" quotes'


def test_empty_referer_and_dash_bytes():
    r = parse(
        "apache:combinedreqtime",
        '192.0.2.1 - - [03/Dec/2026:14:05:10 +0000] "HEAD / HTTP/1.1" 304 - "" "" 7 -',
    )
    assert (r.method, r.bytes_sent, r.referer, r.user_agent) == (b"HEAD", 0, b"", b"")


@pytest.mark.parametrize("request_line", ["-", "GARBAGE", ""])
def test_request_line_without_method_is_still_a_request(request_line):
    r = parse(
        "apache:combinedreqtime",
        f'192.0.2.1 - - [03/Dec/2026:14:05:10 +0000] "{request_line}" 408 - "-" "-" 20000000 -',
    )
    assert (r.method, r.path, r.status, r.duration_us) == (b"", b"", 408, 20_000_000)


def test_absolute_target_and_extra_spaces():
    line = (
        '192.0.2.1 - - [03/Dec/2026:14:05:10 +0000] "GET http://arquivo.pt/textsearch?q=1 HTTP/1.1" '
        '200 1 "-" "-"'
    )
    r = parse("apache:combined", line)
    assert (r.path, r.query) == (b"/textsearch", b"q=1")
    assert (
        parse("apache:combined", line.replace("http://arquivo.pt/textsearch", "https://arquivo.pt")).path
        == b"/"
    )
    r = parse(
        "apache:combined", '192.0.2.1 - - [03/Dec/2026:14:05:10 +0000] "GET  /x  HTTP/1.1" 200 1 "-" "-"'
    )
    assert (r.method, r.path) == (b"GET", b"/x")


def test_http09_and_spaces_in_target():
    assert (
        parse("apache:combined", '192.0.2.1 - - [03/Dec/2026:14:05:10 +0000] "GET /x" 200 1 "-" "-"').path
        == b"/x"
    )
    r = parse(
        "apache:combined", '192.0.2.1 - - [03/Dec/2026:14:05:10 +0000] "GET /a b HTTP/1.1" 400 1 "-" "-"'
    )
    assert (r.method, r.path) == (b"GET", b"/a b")


def test_vhost_format():
    r = parse(
        "apache:vhost",
        "192.0.2.44 - - [03/Dec/2026:14:06:00 +0000] memorial.example.pt "
        '"GET /example.pt/ HTTP/1.1" 200 20456 "-" "Mozilla/5.0 (Windows NT 10.0; Win64; x64)" 45012',
    )
    assert (r.vhost, r.path, r.duration_us, r.block_reason) == (
        b"memorial.example.pt",
        b"/example.pt/",
        45012,
        None,
    )


def test_combined_has_no_duration():
    r = parse(
        "apache:combined", '192.0.2.10 - - [14/Mar/2019:09:12:45 +0000] "GET /x HTTP/1.1" 200 1530 "-" "c/7"'
    )
    assert (r.duration_us, r.block_reason, r.bucket) == (None, None, "2019-03-14T09")


def test_reqtime_without_block_field():
    r = parse(
        "apache:reqtime", '192.0.2.1 - - [03/Dec/2026:14:05:10 +0000] "GET / HTTP/1.1" 200 1 "-" "-" 99'
    )
    assert (r.duration_us, r.block_reason) == (99, None)


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        ("garbage", "bad_format"),
        ("", "bad_format"),
        ('192.0.2.1 - - [32/Dec/2026:14:05:10 +0000] "GET / HTTP/1.1" 200 1 "-" "-" 1 -', "bad_timestamp"),
        ('192.0.2.1 - - [03/Foo/2026:14:05:10 +0000] "GET / HTTP/1.1" 200 1 "-" "-" 1 -', "bad_timestamp"),
        (
            '192.0.2.1 - - [03/Dec/2026:14:05:10 +0000] "GET / HTTP/1.1" abc 1 "-" "-" 1 -',
            "bad_status_or_bytes",
        ),
        ('192.0.2.1 - - [03/Dec/2026:14:05:10 +0000] "GET / HTTP/1.1" 200 1 "-" "-" x -', "bad_duration"),
        ('192.0.2.1 - - [03/Dec/2026:14:05:10 +0000] "GET / HTTP/1.1" 200 1 "-" "-"', "bad_format"),
        ('192.0.2.1 - - [03/Dec/2026:14:05:10 +0000] "GET / HTTP/1.1" 200 1 "-" "-" 1 - extra', "bad_format"),
    ],
)
def test_rejections(line, reason):
    assert parse("apache:combinedreqtime", line) == reason


def test_timestamp_offset_and_local_bucket():
    # 23:30 at +0100 is 22:30 UTC; in Lisbon summer time (UTC+1) that is 23:30 local.
    line = '192.0.2.1 - - [03/Jul/2026:23:30:00 +0100] "GET / HTTP/1.1" 200 1 "-" "-" 1 -'
    r = parse("apache:combinedreqtime", line, tz="Europe/Lisbon")
    assert r.bucket == "2026-07-03T23"
    # In summer, 23:30 UTC is already the next local day.
    line = '192.0.2.1 - - [03/Jul/2026:23:30:00 +0000] "GET / HTTP/1.1" 200 1 "-" "-" 1 -'
    assert parse("apache:combinedreqtime", line, tz="Europe/Lisbon").bucket == "2026-07-04T00"


CADDY = (
    '{"level":"info","ts":1796306710.0,"logger":"http.log.access","msg":"handled request","request":'
    '{"remote_ip":"192.0.2.10","remote_port":"51544","client_ip":"192.0.2.10","proto":"HTTP/1.1","method":"GET",'
    '"host":"arquivo.pt","uri":"/textsearch?q=example","headers":{"User-Agent":["python-requests/2.32.3"],'
    '"Referer":["https://arquivo.pt/"]}},"bytes_read":0,"duration":0.0952,"size":8812,"status":200}'
)


def test_caddy():
    r = parse("caddy:json", CADDY)
    assert (r.ts, r.bucket, r.client_ip, r.vhost) == (
        1796306710,
        "2026-12-03T14",
        b"192.0.2.10",
        b"arquivo.pt",
    )
    assert (r.method, r.path, r.query, r.status, r.bytes_sent) == (
        b"GET",
        b"/textsearch",
        b"q=example",
        200,
        8812,
    )
    assert (r.duration_us, r.user_agent, r.referer, r.block_reason) == (
        95200,
        b"python-requests/2.32.3",
        b"https://arquivo.pt/",
        None,
    )


def test_caddy_missing_headers_and_iso_ts():
    r = parse(
        "caddy:json",
        '{"ts":"2026-12-03T14:05:10Z","request":{"remote_ip":"192.0.2.1","method":"GET","uri":"/"},"status":204}',
    )
    assert (r.ts, r.user_agent, r.referer, r.bytes_sent, r.duration_us) == (1796306710, b"", b"", 0, None)


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        ("not json", "bad_json"),
        ("[1, 2]", "bad_json"),
        ('{"logger":"http.handlers.reverse_proxy","msg":"x","request":{}}', "not_access_log"),
        ('{"level":"error","msg":"x"}', "not_access_log"),
        ('{"request":{"uri":"/"},"status":200}', "bad_field"),
        ('{"ts":1,"request":{"uri":"/"},"status":"x"}', "bad_field"),
        ('{"ts":1,"request":{"uri":5},"status":200}', "bad_field"),
        ('{"ts":1,"request":{"uri":"/","host":["a"]},"status":200}', "bad_field"),
        ('{"ts":1e300,"request":{"uri":"/"},"status":200}', "bad_field"),
        ('{"ts":"yesterday","request":{"uri":"/"},"status":200}', "bad_field"),
    ],
)
def test_caddy_rejections(line, reason):
    assert parse("caddy:json", line) == reason


@pytest.mark.parametrize(
    ("sample", "expected"),
    [
        (COMBINEDREQTIME, "apache:combinedreqtime"),
        (
            '192.0.2.1 - - [03/Dec/2026:14:05:10 +0000] h.example "GET / HTTP/1.1" 200 1 "-" "-" 9',
            "apache:vhost",
        ),
        ('192.0.2.1 - - [03/Dec/2026:14:05:10 +0000] "GET / HTTP/1.1" 200 1 "-" "-" 9', "apache:reqtime"),
        ('192.0.2.1 - - [03/Dec/2026:14:05:10 +0000] "GET / HTTP/1.1" 200 1 "-" "-"', "apache:combined"),
        (CADDY, "caddy:json"),
        ("nothing we know", None),
        ("", None),
    ],
)
def test_detect(sample, expected):
    assert detect(((sample + "\n") * 3 + "garbage\n").encode()) == expected


def test_unknown_format():
    with pytest.raises(ValueError, match="unknown log format"):
        make_parser("nginx:combined", LocalClock("UTC"))
