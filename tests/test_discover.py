import os
from datetime import date

import pytest

from arquivo_log_metrics import cpu
from arquivo_log_metrics.discover import check, file_date, list_logs, pending
from arquivo_log_metrics.partial import partial_path, write_partial
from arquivo_log_metrics.rules import RULES_VERSION


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("logfile.2026-12-03.tar.gz", "2026-12-03"),
        ("logfile.2026-12-03.p102", "2026-12-03"),
        ("logfile.2026-13-03.tar.gz", None),
        ("logfile.12026-12-03", None),
        ("notes.txt", None),
    ],
)
def test_file_date(name, expected):
    assert file_date(name) == expected


def touch(path, data=b"x", mtime=1_700_000_000):
    path.write_bytes(data)
    os.utime(path, (mtime, mtime))
    return path


def test_list_and_check(tmp_path):
    for d in ("2024-02-27", "2024-02-29", "2024-03-01"):
        touch(tmp_path / f"logfile.{d}.tar.gz")
    touch(tmp_path / "logfile.2024-02-28.tar.gz", b"")
    touch(tmp_path / ".logfile.2024-02-26.tar.gz.XyZ12")  # a copy in progress
    touch(tmp_path / "README")
    assert [f.date for f in list_logs(tmp_path)] == ["2024-02-27", "2024-02-28", "2024-02-29", "2024-03-01"]
    missing, empty = check(tmp_path, date(2024, 2, 26), date(2024, 3, 2))
    assert missing == ["2024-02-26", "2024-03-02"]
    assert [f.date for f in empty] == ["2024-02-28"]
    with pytest.raises(FileNotFoundError):
        list_logs(tmp_path / "nope")


def mapped(partials, f, **override):
    data = {
        "format": "arquivo-log-metrics/partial",
        "format_version": 1,
        "rules_version": RULES_VERSION,
        "config_sha256": "abc",
        "input": {"size": f.stat().st_size, "mtime": "2023-11-14T22:13:20Z"},
    }
    data.update(override)
    write_partial(partial_path(partials, file_date(f.name), f.name), data)


def test_pending(tmp_path):
    logs, partials = tmp_path / "logs", tmp_path / "partials"
    logs.mkdir()
    a = touch(logs / "logfile.2026-12-01.tar.gz")
    b = touch(logs / "logfile.2026-12-02.tar.gz")
    c = touch(logs / "logfile.2026-12-03.tar.gz")
    d = touch(logs / "logfile.2026-12-04.tar.gz")
    mapped(partials, a)
    mapped(partials, b, rules_version=RULES_VERSION - 1)
    mapped(partials, c, config_sha256="old")
    mapped(partials, d)
    touch(d, b"re-copied, longer")

    def names(**kw):
        return [(p.file.path.name[8:18], p.reason) for p in pending(logs, partials, **kw)]

    assert names() == [("2026-12-04", "input changed")]
    assert names(outdated=True, config_sha256="abc") == [
        ("2026-12-02", f"rules version {RULES_VERSION - 1} < {RULES_VERSION}"),
        ("2026-12-03", "config changed"),
        ("2026-12-04", "input changed"),
    ]
    assert len(names(force=True)) == 4
    assert names(since=date(2026, 12, 2), until=date(2026, 12, 3)) == []
    (partials / "2026" / f"{a.name}.json").write_text("{broken")
    assert names()[0] == ("2026-12-01", "unreadable partial")


def test_cpu_quota_v2(tmp_path):
    (tmp_path / "cpu.max").write_text("250000 100000\n")
    assert cpu.cgroup_quota(tmp_path) == 2.5
    (tmp_path / "cpu.max").write_text("max 100000\n")
    assert cpu.cgroup_quota(tmp_path) is None


def test_cpu_quota_v1(tmp_path):
    (tmp_path / "cpu").mkdir()
    (tmp_path / "cpu" / "cpu.cfs_quota_us").write_text("400000")
    (tmp_path / "cpu" / "cpu.cfs_period_us").write_text("100000")
    assert cpu.cgroup_quota(tmp_path) == 4
    (tmp_path / "cpu" / "cpu.cfs_quota_us").write_text("-1")
    assert cpu.cgroup_quota(tmp_path) is None


def test_available_cpus_takes_the_lower(tmp_path, monkeypatch):
    monkeypatch.setattr(cpu, "affinity_cpus", lambda: 16)
    (tmp_path / "cpu.max").write_text("150000 100000\n")
    assert cpu.available_cpus(tmp_path) == (2, "cgroup CPU quota 1.5 (affinity allows 16)")
    (tmp_path / "cpu.max").write_text("3200000 100000\n")
    assert cpu.available_cpus(tmp_path)[0] == 16
    assert cpu.available_cpus(tmp_path / "none") == (16, "CPU affinity mask (16 CPUs)")
