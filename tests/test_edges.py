"""Edge cases of the reader, worker pool, parsers, clock, CPU detection and discovery."""

import gzip
import io
import os
import sys
from datetime import date

import pytest

import synth
from arquivo_log_metrics import cpu
from arquivo_log_metrics.discover import day_ranges, file_date, list_logs
from arquivo_log_metrics.mapper import map_input
from arquivo_log_metrics.parsers import make_parser
from arquivo_log_metrics.parsers.clock import LocalClock
from arquivo_log_metrics.partial import PartialError, read_partial
from arquivo_log_metrics.reader import open_members, peek

DAY = "2026-12-03"


def test_stdin_tar(monkeypatch, tmp_path):
    path = synth.write_tar_gz(tmp_path / "t.tar.gz", {"a": ["x"], "b": ["y"]})
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(path.read_bytes())))
    with open_members("-") as it:
        assert [(n, s.read()) for n, s in it] == [("a", b"x\n"), ("b", b"y\n")]


def test_peek_keeps_the_stream_whole():
    head, stream = peek(io.BytesIO(b"abcdef"), 4)
    assert head == b"abcd"
    assert stream.read(2) == b"ab" and stream.read(10) == b"cdef" and stream.read() == b""
    head, stream = peek(io.BytesIO(b"abc"), 8)
    assert head == b"abc" and stream.read() == b"abc"
    buf = bytearray(2)
    head, stream = peek(io.BytesIO(b"xyz"), 1)
    assert stream.readinto(buf) == 2 and bytes(buf) == b"xy"


def test_blocks_larger_than_a_shared_memory_slot_still_reach_the_workers(tmp_path, config, monkeypatch):
    from arquivo_log_metrics import mapper

    monkeypatch.setattr(mapper, "SLOT_MARGIN", 0)
    lines = synth.day_lines("apache:combinedreqtime", DAY, 50)
    lines.insert(10, "x" * 5000)  # a line longer than a block
    (tmp_path / "x").write_text("\n".join(lines) + "\n")
    inline = map_input(str(tmp_path / "x"), config, 0, date=DAY, block_size=1024)
    pooled = map_input(str(tmp_path / "x"), config, 2, date=DAY, block_size=1024)
    assert pooled["days"] == inline["days"] and pooled["quality"] == inline["quality"]


def test_gzipped_plain_file_with_crlf_and_empty_lines(tmp_path, config):
    lines = synth.day_lines("apache:combinedreqtime", DAY, 20)
    (tmp_path / "x.gz").write_bytes(gzip.compress(("\r\n".join(lines) + "\r\n\r\n").encode()))
    p = map_input(str(tmp_path / "x.gz"), config, 0, date=DAY)
    assert p["quality"]["lines_rejected"] == {"bad_format": 1, "empty": 1}


@pytest.mark.parametrize(
    "line",
    [
        "192.0.2.1 - - [03/Dec/2026:14:05:10 +0000] memorial.example.pt",  # vhost, nothing after it
        '192.0.2.1 - - [03/Dec/2026:14:05:10 +0000] h.example GET / HTTP/1.1" 200 1 "-" "-" 1',  # no quote
        '192.0.2.1 - - [03/Dec/2026:14:05:10 +0000] h.example "GET / HTTP/1.1" 200 1 "-"-" 1',  # no UA quote
        '192.0.2.1 - - [03/Dec/2026:14:05:10 +0000] h.example "GET / HTTP/1.1" 200 1 "-" 1',  # no referer
    ],
)
def test_vhost_lines_missing_fields_are_rejected(line):
    assert make_parser("apache:vhost", LocalClock("UTC")).parse(line.encode()) == "bad_format"


def test_clock_caches_and_offsets(monkeypatch):
    from arquivo_log_metrics.parsers import clock

    monkeypatch.setattr(clock, "CACHE_LIMIT", 2)
    c = LocalClock("Europe/Lisbon")
    for s in range(5):
        assert c.apache(f"03/Jul/2026:12:00:0{s} -0130".encode())[1] == "2026-07-03T14"
    for e in range(5):
        c.bucket(1_800_000_000 + e)
    assert c.last == 1_800_000_004 and c.first < c.last and c.iso(None) is None
    assert c.apache(b"03/Jul/2026:12:00:00 *0000") is None
    assert c.apache(b"too short") is None


def test_cpu_affinity_fallback(monkeypatch):
    monkeypatch.delattr(os, "sched_getaffinity", raising=False)
    monkeypatch.setattr(os, "cpu_count", lambda: 3)
    assert cpu.affinity_cpus() == 3


def test_day_ranges_and_file_dates():
    assert day_ranges(
        ["2026-01-03", "2026-01-01", "2026-01-02", "2026-01-05", "2026-02-28", "2026-03-01"]
    ) == [
        ("2026-01-01", "2026-01-03", 3),
        ("2026-01-05", "2026-01-05", 1),
        ("2026-02-28", "2026-03-01", 2),
    ]
    assert day_ranges([]) == []
    assert file_date("memorial_logfile.2026-10-17.p105.arquivo.pt") == "2026-10-17"
    assert file_date("logfile.2026-02-30.tar.gz.2026-03-01") == "2026-03-01"  # the first valid date


def test_list_logs_pattern_and_bounds(tmp_path):
    for name in (
        "logfile.2025-12-31.tar.gz",
        "logfile.2026-01-01.tar.gz",
        "sobre_logfile.2026-01-02.tar.gz",
        "logfile.2026-01-03.part",
        "notes.2026-01-04.json",
    ):
        (tmp_path / name).write_text("x")
    (tmp_path / "logfile.2026-01-05.d").mkdir()
    names = [f.path.name for f in list_logs(tmp_path)]
    assert names == [
        "logfile.2025-12-31.tar.gz",
        "logfile.2026-01-01.tar.gz",
        "sobre_logfile.2026-01-02.tar.gz",
    ]
    assert [f.date for f in list_logs(tmp_path, pattern="*2026-*")] == ["2026-01-01", "2026-01-02"]
    assert [f.date for f in list_logs(tmp_path, pattern="logfile.*")] == ["2025-12-31", "2026-01-01"]
    assert [f.date for f in list_logs(tmp_path, date(2026, 1, 1), date(2026, 1, 1))] == ["2026-01-01"]


def test_partial_with_invalid_version(tmp_path):
    (tmp_path / "p.json").write_text('{"format": "arquivo-log-metrics/partial", "format_version": "1"}')
    with pytest.raises(PartialError, match="invalid format_version"):
        read_partial(tmp_path / "p.json")
