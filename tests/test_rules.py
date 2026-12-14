import pytest

from arquivo_log_metrics import rules
from arquivo_log_metrics.config import ConfigError, parse_config
from arquivo_log_metrics.metrics import measured
from arquivo_log_metrics.rules import Classifier, expand


@pytest.fixture
def classifier(config):
    return Classifier(config)


@pytest.mark.parametrize(
    ("method", "path", "day", "expected"),
    [
        (b"GET", b"/textsearch", "2026-12-03", "textsearch"),
        (b"GET", b"/textsearch/x", "2026-12-03", "textsearch"),
        (b"GET", b"/textsearchX", "2026-12-03", None),  # segment boundary
        (b"POST", b"/textsearch", "2026-12-03", None),  # GET only
        (b"GET", b"/wayback/cdx", "2026-12-03", "cdx"),
        (b"GET", b"/wayback/timemap/link/https://example.pt/", "2026-12-03", "memento"),
        (b"GET", b"/wayback/20240101120000/https://example.pt/", "2026-12-03", "replay"),
        (b"GET", b"/wayback/20240101120000mp_/https://example.pt/", "2026-12-03", "replay"),
        (b"GET", b"/wayback/2024/https://example.pt/", "2026-12-03", "replay"),  # redirected to a capture
        (b"GET", b"/wayback/static/x.js", "2026-12-03", None),
        (b"GET", b"/noFrame/replay/20240101120000/https://example.pt/", "2026-12-03", "replay-noframe"),
        (b"GET", b"/noFrame/patching/record/x", "2026-12-03", "completepage-record"),
        (b"GET", b"/services/archivepagenow", "2026-12-03", "savepagenow"),
        (b"GET", b"/arquivo404server", "2026-12-03", "arquivo404"),
        (b"GET", b"/arquivo404.js", "2022-10-16", "arquivo404"),
        (b"GET", b"/arquivo404.js", "2022-10-17", None),  # `until` is exclusive
        (b"GET", b"/image/search", "2026-12-03", "search-ui"),
        (b"GET", b"", "2026-12-03", None),
        (b"GET", b"http://example.pt/textsearch", "2026-12-03", None),
    ],
)
def test_services(classifier, method, path, day, expected):
    assert classifier.service(method, path, day) == expected


@pytest.mark.parametrize(
    ("ip", "flags"),
    [
        (b"192.0.2.10", 0),
        (b"10.1.2.3", rules.INTERNAL),
        (b"172.31.255.1", rules.INTERNAL),
        (b"172.32.0.1", 0),
        (b"193.136.44.9", rules.INTERNAL),
        (b"2001:690:2080:8009::5", rules.INTERNAL | rules.IPV6),
        (b"fd00::1", rules.INTERNAL | rules.IPV6),
        (b"::ffff:192.168.1.4", rules.INTERNAL | rules.IPV6),
        (b"2001:db8::7", rules.IPV6),
        (b"193.136.7.12", rules.MONITORING),
        (b"2001:690:a00:2029::12", rules.MONITORING | rules.IPV6),
        (b"not-an-ip", 0),
        (b"192.0.2\x00.1", 0),
        (b"\xff\xfe", 0),
        (b"", 0),
    ],
)
def test_ip_flags(classifier, ip, flags):
    assert classifier.ip_flags(ip) == flags


@pytest.mark.parametrize(
    ("ua", "flags"),
    [
        (b"Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0", 0),
        (b"Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)", rules.ROBOT),
        (b"Mozilla/5.0 (Linux; Android 10; Cubot X30) AppleWebKit/537.36", 0),
        (b"python-requests/2.32.3", rules.ROBOT),
        (b"Mozilla/5.0 (compatible; hosttracker/2.0)", rules.MONITORING),
        (b"check_http/v2.2 (monitoring-plugins 2.2)", rules.MONITORING),
        (
            b"Mozilla/5.0+(compatible; UptimeRobot/2.0; http://www.uptimerobot.com/)",
            rules.MONITORING | rules.ROBOT,
        ),
    ],
)
def test_ua_flags(classifier, ua, flags):
    assert classifier.ua_flags(ua) == flags


@pytest.mark.parametrize(
    ("path", "page"),
    [
        (b"/", True),
        (b"/page/search", True),
        (b"/static/app.css", False),
        (b"/img/A.PNG", False),
        (b"/textsearch", False),  # excluded API
        (b"/wayback/20240101120000/https://example.pt/", False),  # frame: its mp_ content counts instead
        (b"/wayback/20240101120000mp_/https://example.pt/", True),
        (b"/wayback/20240101120000im_/https://example.pt/a", False),
        (b"/wayback/20240101120000mp_/https://example.pt/a.css", False),
        (b"/wayback/cdx", False),
        (b"/noFrame/replay/20240101120000/https://example.pt/", True),
        (b"/noFrame/replay/20240101120000js_/https://example.pt/x", False),
    ],
)
def test_pages(classifier, path, page):
    assert classifier.is_page(path) is page


def rec(
    path=b"/",
    method=b"GET",
    status=200,
    ip=b"192.0.2.1",
    ua=b"ua",
    duration=5,
    block=b"",
    nbytes=10,
    bucket="2026-12-03T14",
):
    return (0, bucket, ip, None, method, path, None, status, nbytes, duration, ua, b"-", block)


def counters(config, *records, fields=frozenset({"duration_us", "block_reason"})):
    c = Classifier(config)
    for r in records:
        c.add(r)
    m, mh = measured(fields, config.pages)
    return expand(c.acc, m, mh)


def test_expand(config):
    days = counters(
        config,
        rec(b"/textsearch", nbytes=100, duration=50_000),
        rec(b"/textsearch", status=404, ip=b"10.0.0.1", duration=None),
        rec(b"/", status=503, method=b"POST", block=b"signature", duration=20_000_000),
        rec(b"/wayback/20240101120000mp_/https://example.pt/", status=304),
        rec(b"/", status=99, bucket="2026-12-04T00"),
    )
    site = days["2026-12-03"]["scopes"]["site"]
    assert site == {
        "requests": 4,
        "requests_filtered": 2,
        "bytes_sent": 130,
        "pages": 1,
        "requests_internal": 1,
        "requests_blocked_signature": 1,
        "method_get": 3,
        "method_post": 1,
        "status_2xx": 1,
        "status_3xx": 1,
        "status_4xx": 1,
        "status_404": 1,
        "status_5xx": 1,
        "status_503": 1,
        "duration_count": 3,
        "duration_us_sum": 20_050_005,
        "duration_lt_10ms": 1,
        "duration_10_100ms": 1,
        "duration_10_60s": 1,
    }
    assert days["2026-12-03"]["scopes"]["textsearch"]["requests"] == 2
    assert days["2026-12-03"]["scopes"]["textsearch"]["requests_filtered"] == 1
    assert days["2026-12-03"]["hours"]["14"]["site"] == {
        "requests": 4,
        "bytes_sent": 130,
        "status_5xx": 1,
        "duration_ge_10s": 1,
    }
    assert days["2026-12-04"]["scopes"]["site"]["status_other"] == 1


def test_expand_leaves_out_metrics_not_measured(config):
    days = counters(config, rec(block=b"ip"), fields=frozenset())
    site = days["2026-12-03"]["scopes"]["site"]
    assert "duration_count" not in site and "requests_blocked_ip" not in site
    assert site["requests"] == 1 and "requests_filtered" not in site  # blocked, so filtered out


def test_status_and_duration_helpers():
    assert [rules.status_code(s) for s in (200, 404, 418, 503, 0, 600)] == [200, 404, 400, 503, 0, 0]
    assert [rules.duration_range(us) for us in (0, 9_999, 10_000, 999_999, 10_000_000, 60_000_000)] == [
        0,
        0,
        1,
        2,
        4,
        5,
    ]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('format = "auto"', "'log'"),
        ('log = "x"\nformat = "nginx"', "unknown format"),
        ('log = "x"\ntimezone = "Mars/Base"', "unknown time zone"),
        ('log = "x"\n[filters.internal]\nnetworks = ["300.0.0.0/8"]', "invalid network"),
        ('log = "x"\n[[services]]\nname = "site"\npaths = [{prefix = "/a"}]', "duplicate"),
        ('log = "x"\n[[services]]\nname = "A b"\npaths = [{prefix = "/a"}]', "name must match"),
        ('log = "x"\n[[services]]\nname = "a"', "at least one"),
        ('log = "x"\n[[services]]\nname = "a"\npaths = [{prefix = "a"}]', "starting with '/'"),
        ('log = "x"\n[[services]]\nname = "a"\npaths = [{prefix = "/a", until = "soon"}]', "must be a date"),
        ('log = "x"\n[[services]]\nname = "a"\npaths = [{prefix = "/a", pattern = "("}]', "invalid pattern"),
        ('log = "x"\n[robots]\npatterns = ["("]', "invalid pattern"),
        ("log = ", "<config>"),
    ],
)
def test_config_errors(text, message):
    with pytest.raises(ConfigError, match=message):
        parse_config(text)


def test_config_dates_and_defaults():
    c = parse_config('log = "x"\n[[services]]\nname = "a"\npaths = [{prefix = "/a/", since = 2022-10-17}]')
    assert c.services[0].paths[0].prefix == b"/a"
    assert c.services[0].paths[0].since == "2022-10-17"
    assert c.services[0].methods == {b"GET"}
    assert c.scopes == ["site", "a"]
    assert not c.pages
