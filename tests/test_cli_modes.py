"""CLI modes: dry runs, file patterns, publishing from `run`, and option handling."""

import csv
import io
import json
import os
import sys

import pytest

import synth
from arquivo_log_metrics import __version__, cli
from arquivo_log_metrics.outputs import gsheets
from test_outputs import FakeSheet


def run(*argv):
    return cli.main([str(a) for a in argv])


def tsv(text):
    return [line.split("\t") for line in text.splitlines()]


def csv_rows(text):
    return list(csv.DictReader(io.StringIO(text)))


@pytest.fixture
def sheet(monkeypatch):
    fake = FakeSheet()
    monkeypatch.setattr(gsheets, "GspreadClient", lambda credentials, spreadsheet: fake)
    return fake


# -- --pattern ---------------------------------------------------------------------------------------------


def test_pattern_selects_files_in_check_and_pending(logs, tmp_path, capsys):
    synth.write_tar_gz(
        logs / "logfile.2025-12-31.tar.gz", {"a": synth.day_lines("apache:combined", "2025-12-31", 5)}
    )
    assert run("pending", logs, "--partials", tmp_path / "p", "--pattern", "logfile.2025-*") == 0
    assert capsys.readouterr().out.split() == [str(logs / "logfile.2025-12-31.tar.gz")]
    assert run("pending", logs, "--partials", tmp_path / "p", "--pattern", "logfile.2026-12-*") == 0
    assert len(capsys.readouterr().out.split()) == 2
    # Files outside the pattern don't count as present.
    assert run("check", logs, "--since", "2026-11-29", "--until", "2026-11-30", "--pattern", "*12-*") == 1
    assert capsys.readouterr().out.split() == ["2026-11-29", "missing", "2026-11-30", "missing"]


def test_run_with_a_pattern_covers_the_matching_files(logs, tmp_path, capsys, config_path):
    assert (
        run(
            "run",
            "--config",
            config_path,
            "--logs",
            logs,
            "--partials",
            tmp_path / "p",
            "--pattern",
            "logfile.2026-*",
            "--workers",
            "0",
            "--metrics",
            "requests",
        )
        == 0
    )
    rows = csv_rows(capsys.readouterr().out)
    assert sorted({r["period"] for r in rows}) == ["2026-11-29", "2026-11-30", "2026-12-01", "2026-12-02"]
    assert len(list((tmp_path / "p" / "2026").iterdir())) == 4


def test_run_with_a_pattern_that_matches_nothing(logs, tmp_path, config_path, caplog):
    assert (
        run(
            "run",
            "--config",
            config_path,
            "--logs",
            logs,
            "--partials",
            tmp_path / "p",
            "--pattern",
            "logfile.1999-*",
        )
        == 2
    )
    assert "matches 'logfile.1999-*'" in caplog.text


# -- dry runs ----------------------------------------------------------------------------------------------


def test_run_dry_run_changes_nothing(logs, tmp_path, capsys, config_path):
    (logs / "logfile.2026-11-30.tar.gz").unlink()
    partials = tmp_path / "p"
    status = run(
        "run",
        "--config",
        config_path,
        "--logs",
        logs,
        "--partials",
        partials,
        "--since",
        "2026-11-28",
        "--until",
        "2026-12-02",
        "--dry-run",
        "--publish",
        "--spreadsheet",
        "sheet-id",
    )
    assert status == 1  # days are missing, as the real run would report
    lines = tsv(capsys.readouterr().out)
    assert lines[0] == ["missing", "2026-11-28", "2026-11-28", "1"]
    assert lines[1] == ["missing", "2026-11-30", "2026-11-30", "1"]
    maps = [line for line in lines if line[0] == "map"]
    assert [m[2] for m in maps] == ["no partial"] * 3
    assert maps[0][3] == str(partials / "2026" / "logfile.2026-11-29.tar.gz.json")
    assert lines[-2] == ["reduce", "2026-11-28", "2026-12-02", "by day"]
    assert lines[-1] == ["publish", "sheet-id"]
    assert not partials.exists()


def test_run_dry_run_after_a_run_lists_nothing_to_map(logs, tmp_path, capsys, config_path):
    args = [
        "run",
        "--config",
        config_path,
        "--logs",
        logs,
        "--partials",
        tmp_path / "p",
        "--since",
        "2026-11-29",
        "--until",
        "2026-12-02",
        "--workers",
        "0",
    ]
    assert run(*args) == 0
    capsys.readouterr()
    assert run(*args, "--dry-run") == 0
    assert [line[0] for line in tsv(capsys.readouterr().out)] == ["reduce"]


def test_map_dry_run(logs, tmp_path, capsys, config_path):
    partials = tmp_path / "p"
    inputs = sorted(logs.iterdir())[:2]
    assert run("map", "--config", config_path, "--partials", partials, "--dry-run", *inputs) == 0
    lines = tsv(capsys.readouterr().out)
    assert [line[2] for line in lines] == ["write", "write"]
    assert lines[0][3] == str(partials / "2026" / f"{inputs[0].name}.json")
    assert not partials.exists()
    assert run("map", "--config", config_path, "--partials", partials, "--workers", "0", inputs[0]) == 0
    assert run("map", "--config", config_path, "--partials", partials, "--dry-run", *inputs) == 0
    assert [line[2] for line in tsv(capsys.readouterr().out)] == ["replace", "write"]
    (tmp_path / "nodate.log").write_text("x\n")
    assert (
        run("map", "--config", config_path, "--partials", partials, "--dry-run", tmp_path / "nodate.log") == 0
    )
    assert "no date" in capsys.readouterr().out
    assert run("map", "--config", config_path, "--stdout", "--dry-run", inputs[0]) == 0
    assert tsv(capsys.readouterr().out)[0][2:] == ["print", "-"]


# -- publishing from run -----------------------------------------------------------------------------------


def test_run_publishes_daily_rows(logs, tmp_path, capsys, config_path, sheet):
    assert (
        run(
            "run",
            "--config",
            config_path,
            "--logs",
            logs,
            "--partials",
            tmp_path / "p",
            "--since",
            "2026-11-29",
            "--until",
            "2026-12-02",
            "--workers",
            "0",
            "--metrics",
            "requests,bytes_sent",
            "--publish",
            "--credentials",
            "sa.json",
            "--spreadsheet",
            "id",
        )
        == 0
    )
    site = sheet.data["arquivo.pt"]
    assert site[0] == ["Date", "Requests", "Bytes sent", "Coverage"]
    assert [row[0] for row in site[1:]] == ["2026-11-29", "2026-11-30", "2026-12-01", "2026-12-02"]
    assert site[-1][-1] == "incomplete: 0/1 days"  # 2026-12-03 isn't there
    assert "Arquivo.pt API (TextSearch)" in sheet.data  # service tabs are titled from the config


def test_run_publishes_every_scope_to_a_single_tab(logs, tmp_path, config_path, sheet):
    args = ["run", "--config", config_path, "--logs", logs, "--partials", tmp_path / "p"]
    args += ["--since", "2026-11-29", "--until", "2026-11-30", "--workers", "0", "--metrics", "requests"]
    args += ["--publish", "--credentials", "sa.json", "--spreadsheet", "id", "--layout", "single"]
    assert run(*args, "--tab", "All") == 0
    assert list(sheet.data) == ["All"]
    tab = sheet.data["All"]
    assert tab[0] == ["Date", "Log", "Scope", "Requests", "Coverage"]
    assert tab[1][:3] == ["2026-11-29", "arquivo.pt", "Site"]
    assert ["2026-11-29", "arquivo.pt", "Arquivo.pt API (TextSearch)"] in [r[:3] for r in tab]
    assert [r[0] for r in tab[1:]] == sorted(r[0] for r in tab[1:])
    # The default tab name.
    assert run(*args) == 0
    assert list(sheet.data) == ["All", "Metrics"]


def test_publish_single_layout_from_stdin(monkeypatch, sheet, config_path):
    data = "log,period,scope,days_complete,days_in_period,requests\narquivo.pt,2026-11-30,cdx,1,1,7\n"
    monkeypatch.setattr(sys, "stdin", io.StringIO(data))
    argv = ["publish", "--credentials", "c", "--spreadsheet", "s", "--config", config_path]
    assert run(*argv, "--layout", "single", "--tab", "X") == 0
    assert sheet.data == {
        "X": [
            ["Date", "Log", "Scope", "Requests", "Coverage"],
            ["2026-11-30", "arquivo.pt", "CDX Server API", 7],
        ]
    }


@pytest.mark.parametrize(
    "extra", [["--tab", "X"], ["--layout", "tabs", "--tab", "X"], ["--layout", "single", "--tab", " "]]
)
def test_tab_needs_a_name_and_the_single_layout(monkeypatch, sheet, caplog, extra):
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert run("publish", "--credentials", "c", "--spreadsheet", "s", *extra) == 2
    assert "--tab needs a name and --layout single" in caplog.text
    assert sheet.data == {}


def test_layout_must_be_known(capsys):
    with pytest.raises(SystemExit) as e:
        run("publish", "--credentials", "c", "--spreadsheet", "s", "--layout", "pivot")
    assert e.value.code == 2
    assert "invalid choice: 'pivot'" in capsys.readouterr().err


def test_run_publish_dry_run_maps_but_writes_no_cells(logs, tmp_path, capsys, config_path, sheet):
    assert (
        run(
            "run",
            "--config",
            config_path,
            "--logs",
            logs,
            "--partials",
            tmp_path / "p",
            "--since",
            "2026-11-29",
            "--until",
            "2026-11-30",
            "--workers",
            "0",
            "--metrics",
            "requests",
            "--publish",
            "--credentials",
            "sa.json",
            "--spreadsheet",
            "id",
            "--publish-dry-run",
        )
        == 0
    )
    assert sheet.data == {}
    assert len(list((tmp_path / "p" / "2026").iterdir())) == 2
    assert "+ tab arquivo.pt" in capsys.readouterr().out


def test_publishing_needs_credentials_and_a_spreadsheet(logs, tmp_path, config_path, caplog):
    assert (
        run(
            "run",
            "--config",
            config_path,
            "--logs",
            logs,
            "--partials",
            tmp_path / "p",
            "--since",
            "2026-11-29",
            "--until",
            "2026-11-29",
            "--workers",
            "0",
            "--publish",
        )
        == 2
    )
    assert "needs --credentials and --spreadsheet" in caplog.text


def test_publish_rejects_a_bad_csv(monkeypatch, sheet, caplog):
    monkeypatch.setattr(sys, "stdin", io.StringIO("not,a,reduce,csv\n"))
    assert run("publish", "--credentials", "c", "--spreadsheet", "s") == 2
    assert "expected a CSV from reduce" in caplog.text


# -- reduce options ----------------------------------------------------------------------------------------


@pytest.fixture
def partials(logs, tmp_path, config_path):
    p = tmp_path / "partials"
    assert (
        run(
            "run",
            "--config",
            config_path,
            "--logs",
            logs,
            "--partials",
            p,
            "--since",
            "2026-11-29",
            "--until",
            "2026-12-02",
            "--workers",
            "0",
            "--output",
            tmp_path / "ignored.csv",
        )
        == 0
    )
    return p


def test_reduce_periods(partials, capsys):
    assert run("reduce", partials, "--by", "month", "--metrics", "requests", "--scope", "site") == 0
    rows = csv_rows(capsys.readouterr().out)
    assert [(r["period"], r["days_complete"], r["days_in_period"]) for r in rows] == [
        ("2026-11", "2", "30"),
        ("2026-12", "1", "31"),
    ]
    assert (
        run(
            "reduce",
            partials,
            "--by",
            "hour",
            "--from",
            "2026-11-30",
            "--to",
            "2026-11-30",
            "--scope",
            "site",
            "--allow-incomplete",
        )
        == 0
    )
    rows = csv_rows(capsys.readouterr().out)
    assert len(rows) == 24 and rows[0]["period"] == "2026-11-30T00"
    assert set(rows[0]) >= {"requests", "bytes_sent", "status_5xx", "duration_ge_10s"}
    assert run("reduce", partials, "--by", "year", "--scope", "site,textsearch", "--metrics", "requests") == 0
    assert [(r["period"], r["scope"]) for r in csv_rows(capsys.readouterr().out)] == [
        ("2026", "site"),
        ("2026", "textsearch"),
    ]


def test_reduce_filters_logs(partials, capsys):
    assert run("reduce", partials, "--log", "sobre.arquivo.pt") == 0
    assert capsys.readouterr().out == "log,period,scope,days_complete,days_in_period\n"


def test_reduce_writes_to_a_file_from_run(partials, tmp_path):
    rows = csv_rows((tmp_path / "ignored.csv").read_text())
    assert {r["log"] for r in rows} == {"arquivo.pt"}


# -- misc --------------------------------------------------------------------------------------------------


def test_version(capsys):
    with pytest.raises(SystemExit) as e:
        run("--version")
    assert e.value.code == 0
    assert capsys.readouterr().out.strip() == f"arquivo-log-metrics {__version__}"


@pytest.mark.parametrize(
    "argv",
    [
        ["map", "--config", "x"],  # no input
        ["reduce"],  # no partials directory
        ["reduce", "p", "--by", "week"],
        ["reduce", "p", "--format", "xml"],
        ["check", "logs"],  # neither --year nor --since
        ["run", "--logs", "l", "--partials", "p"],  # no --config
    ],
)
def test_argument_errors(argv):
    with pytest.raises(SystemExit) as e:
        run(*argv)
    assert e.value.code == 2


def test_map_option_errors(logs, tmp_path, config_path, caplog):
    assert run("map", "--config", config_path, "-", logs / "logfile.2026-11-29.tar.gz", "--stdout") == 2
    assert "must be the only input" in caplog.text


def test_check_year(logs, capsys):
    assert run("check", logs, "--year", "2026") == 1
    out = capsys.readouterr().out.split("\n")
    assert out[0] == "2026-01-01\tmissing"
    assert "2026-11-29\tmissing" not in out


def test_pending_outdated_without_config_ignores_config_changes(logs, tmp_path, capsys, config_path, caplog):
    p = tmp_path / "p"
    assert (
        run(
            "map",
            "--config",
            config_path,
            "--partials",
            p,
            "--workers",
            "0",
            logs / "logfile.2026-11-29.tar.gz",
        )
        == 0
    )
    other = tmp_path / "other.toml"
    other.write_text(config_path.read_text() + "\n# changed\n")
    caplog.set_level("INFO")
    assert run("-v", "pending", logs, "--partials", p, "--outdated", "--pattern", "*11-29*") == 0
    assert capsys.readouterr().out == ""
    assert "ignores config changes" in caplog.text
    assert run("pending", logs, "--partials", p, "--outdated", "--config", other, "--pattern", "*11-29*") == 0
    assert capsys.readouterr().out.strip().endswith("logfile.2026-11-29.tar.gz")


def test_stdout_partial_is_json(logs, capsys, config_path):
    assert (
        run("map", "--config", config_path, "--stdout", "--workers", "0", logs / "logfile.2026-11-29.tar.gz")
        == 0
    )
    p = json.loads(capsys.readouterr().out)
    assert p["format"] == "arquivo-log-metrics/partial" and p["input"]["date"] == "2026-11-29"


# -- read-only partials, failed writes, --exclude ------------------------------------------------------------

needs_permissions = pytest.mark.skipif(os.geteuid() == 0, reason="root can write to read-only directories")


@needs_permissions
def test_run_stops_before_mapping_when_partials_are_read_only(
    logs, tmp_path, config_path, caplog, monkeypatch
):
    partials = tmp_path / "p"
    partials.mkdir()
    partials.chmod(0o555)
    mapped = []
    monkeypatch.setattr(cli, "map_input", lambda *a, **k: mapped.append(a))
    try:
        assert (
            run(
                "run",
                "--config",
                config_path,
                "--logs",
                logs,
                "--partials",
                partials,
                "--pattern",
                "logfile.2026-*",
            )
            == 2
        )
        assert (
            run("map", "--config", config_path, "--partials", partials, logs / "logfile.2026-11-29.tar.gz")
            == 2
        )
        # A dry run only reads, so a read-only mount is fine.
        assert (
            run(
                "run",
                "--config",
                config_path,
                "--logs",
                logs,
                "--partials",
                partials,
                "--pattern",
                "logfile.2026-*",
                "--dry-run",
            )
            == 0
        )
    finally:
        partials.chmod(0o755)
    assert mapped == []
    assert "not writable" in caplog.text and "mount it read-write" in caplog.text


def test_a_failed_write_fails_that_input_only(logs, tmp_path, config_path, caplog, monkeypatch):
    real = cli.write_partial

    def write(path, data):
        if "11-30" in path.name:
            raise OSError(28, "No space left on device")
        real(path, data)

    monkeypatch.setattr(cli, "write_partial", write)
    partials = tmp_path / "p"
    assert (
        run(
            "run",
            "--config",
            config_path,
            "--logs",
            logs,
            "--partials",
            partials,
            "--workers",
            "0",
            "--pattern",
            "logfile.2026-*",
            "--output",
            tmp_path / "out.csv",
        )
        == 1
    )
    assert "cannot write" in caplog.text and "No space left on device" in caplog.text
    assert len(list((partials / "2026").iterdir())) == 3


def test_exclude_leaves_files_out(logs, tmp_path, config_path, capsys, caplog):
    (logs / "logfile.2026-11-30.p105.example.pt").write_text(
        "\n".join(synth.day_lines("apache:combinedreqtime", "2026-11-30", 10)) + "\n"
    )
    assert run("check", logs, "--since", "2026-11-29", "--until", "2026-12-02") == 0
    assert "several files" in caplog.text and "--exclude" in caplog.text
    assert run("pending", logs, "--partials", tmp_path / "p") == 0
    assert len(capsys.readouterr().out.split()) == 5
    assert run("pending", logs, "--partials", tmp_path / "p", "--exclude", "*.p105.*") == 0
    assert len(capsys.readouterr().out.split()) == 4
    assert (
        run(
            "run",
            "--config",
            config_path,
            "--logs",
            logs,
            "--partials",
            tmp_path / "p",
            "--dry-run",
            "--since",
            "2026-11-29",
            "--until",
            "2026-12-02",
            "--pattern",
            "logfile.2026-*",
            "--exclude",
            "*.p1*",
            "--exclude",
            "*12-02*",
        )
        == 1
    )
    lines = tsv(capsys.readouterr().out)
    assert [line[1].rsplit("/", 1)[1] for line in lines if line[0] == "map"] == [
        "logfile.2026-11-29.tar.gz",
        "logfile.2026-11-30.tar.gz",
        "logfile.2026-12-01.tar.gz",
    ]
    assert ["missing", "2026-12-02", "2026-12-02", "1"] in lines  # an excluded file doesn't count as present
