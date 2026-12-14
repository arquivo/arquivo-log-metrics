import csv
import gzip
import io
import json
import sys
from pathlib import Path

import pytest

import synth
from arquivo_log_metrics import cli
from arquivo_log_metrics.outputs import gsheets
from test_outputs import FakeSheet

FIXTURES = Path(__file__).parent / "fixtures"


def run(*argv):
    return cli.main([str(a) for a in argv])


@pytest.fixture
def logs(tmp_path):
    d = tmp_path / "logs"
    d.mkdir()
    for i, day in enumerate(("2026-11-29", "2026-11-30", "2026-12-01", "2026-12-02")):
        synth.write_tar_gz(
            d / f"logfile.{day}.tar.gz",
            {f"logfile.{day}": synth.day_lines("apache:combinedreqtime", day, 200, seed=i)},
        )
    return d


def csv_rows(text):
    return list(csv.DictReader(io.StringIO(text)))


def test_check(logs, capsys):
    assert run("check", logs, "--since", "2026-11-29", "--until", "2026-12-02") == 0
    assert run("check", logs, "--since", "2026-11-28", "--until", "2026-12-03") == 1
    assert capsys.readouterr().out.splitlines() == ["2026-11-28\tmissing", "2026-12-03\tmissing"]


def test_pending_map_reduce(logs, tmp_path, config_path, capsys):
    partials = tmp_path / "partials"
    assert run("pending", logs, "--partials", partials) == 0
    todo = capsys.readouterr().out.split()
    assert len(todo) == 4
    assert run("map", "--config", config_path, "--partials", partials, "--workers", "0", *todo) == 0
    assert len(list((partials / "2026").iterdir())) == 4
    assert run("pending", logs, "--partials", partials) == 0
    assert capsys.readouterr().out == ""

    assert (
        run(
            "reduce",
            partials,
            "--by",
            "day",
            "--from",
            "2026-11-29",
            "--to",
            "2026-12-02",
            "--scope",
            "site",
            "--metrics",
            "requests,bytes_sent",
        )
        == 0
    )
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "log,period,scope,days_complete,days_in_period,requests,bytes_sent"
    rows = csv_rows(out)
    assert [(r["period"], r["days_complete"]) for r in rows] == [
        ("2026-11-29", "1"),
        ("2026-11-30", "1"),
        ("2026-12-01", "1"),
        ("2026-12-02", "0"),
    ]
    assert rows[-1]["requests"] == ""
    assert all(int(r["requests"]) > 190 for r in rows[:3])

    # The long shape: a row per metric.
    assert (
        run(
            "reduce",
            partials,
            "--from",
            "2026-11-29",
            "--to",
            "2026-11-29",
            "--scope",
            "site",
            "--metrics",
            "requests",
            "--metrics",
            "pages",
            "--format",
            "long",
        )
        == 0
    )
    rows = csv_rows(capsys.readouterr().out)
    assert [(r["metric"], r["days_measured"]) for r in rows] == [("requests", "1"), ("pages", "1")]


def test_map_stdin_with_source(logs, tmp_path, config_path, monkeypatch, capsys):
    src = logs / "logfile.2026-12-01.tar.gz"
    lines = "\n".join(synth.day_lines("apache:combinedreqtime", "2026-12-01", 20)) + "\n"
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(gzip.compress(lines.encode()))))
    assert run("map", "--config", config_path, "--stdout", "--workers", "0", "--source", src, "-") == 0
    p = json.loads(capsys.readouterr().out)
    assert p["input"]["name"] == src.name and p["input"]["size"] == src.stat().st_size
    assert p["quality"]["lines_read"] == 22


def test_map_errors(tmp_path, config_path, caplog):
    (tmp_path / "nodate.log").write_text("x\n")
    assert (
        run("map", "--config", config_path, "--partials", tmp_path, "--workers", "0", tmp_path / "nodate.log")
        == 1
    )
    assert run("map", "--config", config_path, "--workers", "0", tmp_path / "nodate.log") == 2
    assert (
        run("map", "--config", config_path, "--partials", tmp_path, "--workers", "0", tmp_path / "missing")
        == 1
    )
    assert run("map", "--config", tmp_path / "missing.toml", "--stdout", tmp_path / "nodate.log") == 2
    assert "cannot read config" in caplog.text


def test_run(logs, tmp_path, config_path, caplog):
    partials, out = tmp_path / "partials", tmp_path / "out.csv"
    args = [
        "run",
        "--config",
        config_path,
        "--logs",
        logs,
        "--partials",
        partials,
        "--workers",
        "1",
        "--since",
        "2026-11-29",
        "--until",
        "2026-12-02",
        "--output",
        out,
    ]
    assert run(*args) == 0
    rows = csv_rows(out.read_text())
    site = {r["period"]: r for r in rows if r["scope"] == "site"}
    assert sorted(site) == ["2026-11-29", "2026-11-30", "2026-12-01", "2026-12-02"]
    assert site["2026-11-29"]["days_complete"] == "1" and int(site["2026-11-29"]["requests"]) > 190
    assert site["2026-12-02"]["requests"] == ""  # needs the 2026-12-03 input
    assert {r["scope"] for r in rows} >= {"site", "cdx", "textsearch", "replay"}
    assert "duration_ge_60s" in rows[0]  # every metric by default

    # A missing day makes the run fail, after doing the rest.
    (logs / "logfile.2026-11-30.tar.gz").unlink()
    assert run(*args, "--parallel-files", "2") == 1
    assert "2026-11-30: no log file" in caplog.text


def test_publish_dry_run(monkeypatch, tmp_path, config_path, capsys):
    sheet = FakeSheet()
    monkeypatch.setattr(gsheets, "GspreadClient", lambda credentials, spreadsheet: sheet)
    data = "log,period,scope,days_complete,days_in_period,requests\narquivo.pt,2026-11-30,cdx,1,1,7\n"
    monkeypatch.setattr(sys, "stdin", io.StringIO(data))
    assert (
        run(
            "publish", "--credentials", "sa.json", "--spreadsheet", "id", "--config", config_path, "--dry-run"
        )
        == 0
    )
    out = capsys.readouterr().out
    assert (
        "+ tab CDX Server API" in out and "CDX Server API: 5 cells to write, 0 of them replace a value" in out
    )
    assert sheet.data == {}
    monkeypatch.setattr(sys, "stdin", io.StringIO(data))
    assert run("publish", "--credentials", "sa.json", "--spreadsheet", "id") == 0
    assert sheet.data["cdx"] == [["Date", "Requests", "Coverage"], ["2026-11-30", 7]]
    monkeypatch.setattr(sys, "stdin", io.StringIO(data.replace(",7", ",8")))
    assert run("publish", "--credentials", "sa.json", "--spreadsheet", "id", "--dry-run") == 0
    assert "cdx!B2: 7 → 8" in capsys.readouterr().out


def test_partials_of_every_released_format_still_reduce(capsys):
    for d in sorted((FIXTURES / "partials").iterdir()):
        assert run("reduce", d, "--by", "day", "--allow-incomplete") == 0
        rows = csv_rows(capsys.readouterr().out)
        assert any(r["requests"] for r in rows), d.name


def test_usage_errors(capsys):
    assert run("map", "--config", "x", "--workers", "-1", "f") == 2
    assert run("reduce", "/nonexistent", "--from", "2026-13") == 2
