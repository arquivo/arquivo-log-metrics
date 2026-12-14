"""The shipped configs: they load, and each log's synthetic lines give the expected scopes and metrics."""

import pytest

import synth
from arquivo_log_metrics.config import load_config, parse_config
from arquivo_log_metrics.mapper import map_input
from arquivo_log_metrics.rules import Classifier
from conftest import CONFIG_DIR

CONFIGS = sorted(CONFIG_DIR.glob("*.toml"))
DAY = "2026-10-15"


def test_every_shipped_config_loads():
    assert [p.name for p in CONFIGS] == [
        "arquivo.pt.toml",
        "memorial.arquivo.pt.toml",
        "sobre.arquivo.pt.toml",
    ]
    for path in CONFIGS:
        c = load_config(path)
        assert c.log == path.name.removesuffix(".toml")
        assert c.format == "auto" and c.timezone == "Europe/Lisbon"
        assert c.internal_networks and c.monitoring_networks
        assert c.pages


@pytest.mark.parametrize("name", ["memorial.arquivo.pt", "sobre.arquivo.pt"])
@pytest.mark.parametrize("fmt", ["apache:vhost", "apache:reqtime", "apache:combined"])
def test_memorial_and_sobre_map_every_format(tmp_path, name, fmt):
    config = load_config(CONFIG_DIR / f"{name}.toml")
    lines = synth.day_lines(fmt, DAY, 300)
    path = synth.write_tar_gz(
        tmp_path / f"{name.split('.')[0]}_logfile.{DAY}.tar.gz", {f"logfile.{DAY}": lines}
    )
    p = map_input(str(path), config, 0)
    assert p["log"] == name and p["scopes"] == ["site"]
    assert p["input"]["members"][0]["parser"] == fmt
    assert p["quality"]["lines_rejected"] == {"bad_format": 1}
    assert ("duration_count" in p["measured"]) is (fmt != "apache:combined")
    # In October Lisbon is on summer time, so the UTC day spreads over two local days.
    assert sum(d["scopes"]["site"]["requests"] for d in p["days"].values()) == p["quality"]["lines_parsed"]


@pytest.mark.parametrize(
    ("path", "page"),
    [
        (b"/", True),
        (b"/example.pt/", True),
        (b"/example.pt/index.html", True),
        (b"/example.pt/INDEX.HTM", True),
        (b"/wp-login.php", False),  # scanners: the site answers 200 to any path
        (b"/.env", False),
        (b"/admin.aspx", False),
        (b"/config.yml", False),
        (b"/example.pt/logo.png", False),
    ],
)
@pytest.mark.parametrize("name", ["memorial.arquivo.pt", "sobre.arquivo.pt"])
def test_memorial_and_sobre_pages_only_count_html_paths(name, path, page):
    assert Classifier(load_config(CONFIG_DIR / f"{name}.toml")).is_page(path) is page


def test_arquivo_pt_pages_keep_archived_dynamic_pages():
    c = Classifier(load_config(CONFIG_DIR / "arquivo.pt.toml"))
    assert c.is_page(b"/noFrame/replay/20240101120000/https://example.pt/index.php")
    assert not c.is_page(b"/noFrame/replay/20240101120000im_/https://example.pt/logo.png")


def test_page_extension_allowlist_option():
    base = 'log = "x"\n[pages]\nenabled = true\n'
    assert parse_config(base).page_extensions is None
    c = parse_config(base + 'extensions = ["", ".HTML"]')
    assert c.page_extensions == {b"", b"html"}
    assert not Classifier(c).is_page(b"/a.php") and Classifier(c).is_page(b"/a.html")
