import gzip
import io
import sys
import tarfile

import pytest

import synth
from arquivo_log_metrics.mapper import MapError, map_input
from arquivo_log_metrics.reader import iter_blocks, open_members

DAY = "2026-12-03"


def members_of(path, name=None):
    with open_members(str(path), name) as it:
        return [(n, s.read()) for n, s in it]


def test_plain_gzip_and_tar_inputs(tmp_path):
    data = b"a\nb\n"
    (tmp_path / "plain.log").write_bytes(data)
    (tmp_path / "x.gz").write_bytes(gzip.compress(data) + gzip.compress(b"c\n"))  # concatenated members
    synth.write_tar_gz(tmp_path / "t.tar.gz", {"logfile.p1": ["a", "b"], "logfile.p2": ["c"]})
    synth.write_tar_gz(tmp_path / "g.tar.gz", {"logfile.p1": ["a"]}, gzip_members=True)

    assert members_of(tmp_path / "plain.log") == [("plain.log", data)]
    assert members_of(tmp_path / "x.gz") == [("x.gz", b"a\nb\nc\n")]
    assert members_of(tmp_path / "t.tar.gz") == [("logfile.p1", b"a\nb\n"), ("logfile.p2", b"c\n")]
    assert members_of(tmp_path / "g.tar.gz") == [("logfile.p1.gz", b"a\n")]


def build_tar(path, fmt, entries):
    with tarfile.open(path, "w", format=fmt) as tar:
        for name, data, kind in entries:
            info = tarfile.TarInfo(name)
            info.type = kind
            if kind == tarfile.SYMTYPE:
                info.linkname = "target"
            info.size = len(data) if kind == tarfile.REGTYPE else 0
            tar.addfile(info, io.BytesIO(data) if kind == tarfile.REGTYPE else None)
    return path


@pytest.mark.parametrize("fmt", [tarfile.USTAR_FORMAT, tarfile.GNU_FORMAT, tarfile.PAX_FORMAT])
def test_tar_formats_long_names_and_other_members(tmp_path, fmt):
    long = "data/logs/" + "x" * 150 + "/logfile.2026-12-03" if fmt != tarfile.USTAR_FORMAT else "a/logfile"
    entries = [
        ("dir", b"", tarfile.DIRTYPE),
        (long, b"a\nb\n" * 300, tarfile.REGTYPE),
        ("link", b"", tarfile.SYMTYPE),
        ("logfile.p2", b"c\n", tarfile.REGTYPE),
        ("empty", b"", tarfile.REGTYPE),
    ]
    path = build_tar(tmp_path / "t.tar", fmt, entries)
    assert members_of(path) == [(long, b"a\nb\n" * 300), ("logfile.p2", b"c\n"), ("empty", b"")]


def test_pax_size_overrides_the_header(tmp_path):
    # Members over 8 GiB keep their size in a pax record, with 0 in the ustar field.
    info = tarfile.TarInfo("big")
    info.pax_headers = {"size": "6"}
    raw = info.tobuf(tarfile.PAX_FORMAT) + b"x\ny\nz\n".ljust(512, b"\0") + bytes(1024)
    (tmp_path / "t.tar").write_bytes(raw)
    assert members_of(tmp_path / "t.tar") == [("big", b"x\ny\nz\n")]


def test_unread_member_data_is_skipped(tmp_path):
    path = build_tar(
        tmp_path / "t.tar",
        tarfile.GNU_FORMAT,
        [("a", b"1" * 2000, tarfile.REGTYPE), ("b", b"2\n", tarfile.REGTYPE)],
    )
    with open_members(str(path)) as it:
        names = [name for name, _ in it]  # never read the data
    assert names == ["a", "b"]


def test_truncated_tar_fails(tmp_path):
    path = build_tar(tmp_path / "t.tar", tarfile.GNU_FORMAT, [("a", b"1" * 5000, tarfile.REGTYPE)])
    path.write_bytes(path.read_bytes()[:3000])
    with pytest.raises(tarfile.ReadError, match="truncated"):
        members_of(path)


def test_empty_and_tiny_inputs(tmp_path):
    (tmp_path / "empty").write_bytes(b"")
    (tmp_path / "one").write_bytes(b"x")
    assert members_of(tmp_path / "empty") == [("empty", b"")]
    assert members_of(tmp_path / "one") == [("one", b"x")]


def test_stdin(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(gzip.compress(b"a\n"))))
    assert members_of("-", "logfile.2026-12-03.gz") == [("logfile.2026-12-03.gz", b"a\n")]


@pytest.mark.parametrize("size", [1, 2, 3, 7, 64, 1 << 20])
def test_blocks_end_at_newlines_and_keep_every_byte(size):
    data = b"first line\n\nsecond\nthird without newline"
    blocks = list(iter_blocks(io.BytesIO(data), size))
    assert all(b.endswith(b"\n") for b in blocks)
    assert b"".join(blocks) == data + b"\n"


def test_overlong_line_is_cut():
    blocks = list(iter_blocks(io.BytesIO(b"x" * 100 + b"\nok\n"), 8, max_line=32))
    assert all(b.endswith(b"\n") for b in blocks)
    assert b"".join(blocks).replace(b"\n", b"") == b"x" * 100 + b"ok"


def strip_run(p):
    p = dict(p)
    for key in ("run", "created"):
        p.pop(key)
    p["input"] = {k: v for k, v in p["input"].items() if k in ("date",)}
    return p


@pytest.fixture
def day_lines():
    return synth.day_lines("apache:combinedreqtime", DAY, 3000)


def test_map_counts_every_line(tmp_path, config, day_lines):
    path = synth.write_tar_gz(tmp_path / f"logfile.{DAY}.tar.gz", {f"logfile.{DAY}": day_lines})
    p = map_input(str(path), config, 0)
    q = p["quality"]
    assert q["lines_read"] == len(day_lines)
    assert q["lines_parsed"] + sum(q["lines_rejected"].values()) == q["lines_read"]
    assert q["lines_rejected"] == {"bad_format": 1}
    assert q["first_ts"] == "2026-12-02T23:59:55Z"
    assert p["input"]["members"] == [
        {"name": f"logfile.{DAY}", "parser": "apache:combinedreqtime", "lines": len(day_lines)}
    ]
    assert p["input"]["date"] == DAY and p["input"]["size"] == path.stat().st_size
    total = sum(d["scopes"]["site"]["requests"] for d in p["days"].values())
    assert total == q["lines_parsed"]
    assert set(p["days"]) == {"2026-12-02", DAY}  # the line from before midnight goes to its own day


def test_merged_or_split_across_servers_give_identical_counters(tmp_path, config, day_lines):
    merged = synth.write_tar_gz(tmp_path / "merged.tar.gz", {f"logfile.{DAY}": day_lines})
    split = synth.write_tar_gz(
        tmp_path / "split.tar.gz",
        {f"logfile.{DAY}.p{i}": part for i, part in enumerate(synth.split_servers(day_lines, 3))},
    )
    a, b = map_input(str(merged), config, 0, date=DAY), map_input(str(split), config, 0, date=DAY)
    assert a["days"] == b["days"]
    assert a["quality"]["lines_read"] == b["quality"]["lines_read"]
    assert len(b["input"]["members"]) == 3


@pytest.mark.parametrize("block_size", [97, 4096, 1 << 20])
def test_block_size_and_workers_dont_change_counters(tmp_path, config, day_lines, block_size):
    path = synth.write_tar_gz(tmp_path / f"logfile.{DAY}.tar.gz", {f"logfile.{DAY}": day_lines})
    ref = strip_run(map_input(str(path), config, 0))
    assert strip_run(map_input(str(path), config, 0, block_size=block_size)) == ref
    if block_size == 4096:
        assert strip_run(map_input(str(path), config, 3, block_size=block_size)) == ref


def test_two_partials_add_up_to_their_concatenation(tmp_path, config):
    a_lines = synth.day_lines("apache:combinedreqtime", DAY, 800, seed=3)
    b_lines = synth.day_lines("apache:combinedreqtime", DAY, 900, seed=4)
    (tmp_path / "a").write_text("\n".join(a_lines) + "\n")
    (tmp_path / "b").write_text("\n".join(b_lines) + "\n")
    (tmp_path / "ab").write_text("\n".join(a_lines + b_lines) + "\n")
    a, b, ab = (map_input(str(tmp_path / n), config, 0, date=DAY)["days"] for n in ("a", "b", "ab"))

    def add(x, y):
        if isinstance(x, int):
            return x + y
        return {k: add(x[k], y[k]) if k in x and k in y else x.get(k, y.get(k)) for k in x.keys() | y.keys()}

    assert add(a, b) == ab


def test_formats_measure_what_they_log(tmp_path, config):
    for fmt, has_duration, has_block in (
        ("apache:combinedreqtime", True, True),
        ("apache:combined", False, False),
        ("apache:vhost", True, False),
        ("caddy:json", True, False),
    ):
        (tmp_path / fmt).write_text("\n".join(synth.day_lines(fmt, DAY, 50)) + "\n")
        p = map_input(str(tmp_path / fmt), config, 0, date=DAY)
        assert p["input"]["members"][0]["parser"] == fmt
        assert ("duration_count" in p["measured"]) is has_duration
        assert ("duration_ge_10s" in p["measured_hourly"]) is has_duration
        assert ("requests_blocked_ip" in p["measured"]) is has_block
        assert "pages" in p["measured"]


def test_mixed_apache_and_caddy_members(tmp_path, config):
    path = synth.write_tar_gz(
        tmp_path / "mixed.tar.gz",
        {
            "a": synth.day_lines("apache:combinedreqtime", DAY, 100),
            "c": synth.day_lines("caddy:json", DAY, 100),
        },
    )
    p = map_input(str(path), config, 0, date=DAY)
    assert [m["parser"] for m in p["input"]["members"]] == ["apache:combinedreqtime", "caddy:json"]
    assert "duration_count" in p["measured"] and "requests_blocked_ip" not in p["measured"]


def test_unrecognised_member_is_rejected_not_dropped(tmp_path, config):
    path = synth.write_tar_gz(tmp_path / "t.tar.gz", {"junk": ["what", "is", "this"]})
    p = map_input(str(path), config, 0, date=DAY)
    assert p["quality"]["lines_rejected"] == {"unknown_format": 3}
    assert p["input"]["members"][0]["parser"] is None
    assert p["measured"] == [] and p["measured_hourly"] == []


def test_empty_input_measures_nothing(tmp_path, config):
    (tmp_path / "empty").write_bytes(b"")
    p = map_input(str(tmp_path / "empty"), config, 0, date=DAY)
    assert (p["measured"], p["days"], p["quality"]["lines_read"]) == ([], {}, 0)


def test_corrupt_input_fails(tmp_path, config, day_lines):
    path = synth.write_tar_gz(tmp_path / "t.tar.gz", {"a": day_lines})
    path.write_bytes(path.read_bytes()[:-200])
    with pytest.raises((EOFError, OSError, tarfile.TarError)):
        map_input(str(path), config, 0)


@pytest.mark.parametrize("block_size", [1 << 20, 200])  # one block, or more blocks than the queue holds
def test_worker_failure_is_reported(tmp_path, config, block_size):
    (tmp_path / "x").write_text("\n".join(synth.day_lines("apache:combinedreqtime", DAY, 300)) + "\n")
    config.text = "not toml ["  # the workers rebuild the config from its text
    with pytest.raises(MapError, match="worker failed"):
        map_input(str(tmp_path / "x"), config, 1, date=DAY, block_size=block_size)


def test_corrupt_tar_header_fails(tmp_path, config, day_lines):
    plain = tmp_path / "t.tar"
    with tarfile.open(plain, "w") as tar:
        for name in ("a", "b"):
            data = ("\n".join(day_lines) + "\n").encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    raw = bytearray(plain.read_bytes())
    second = 512 + (len(("\n".join(day_lines) + "\n").encode()) + 511) // 512 * 512
    raw[second : second + 100] = b"x" * 100  # the second member's header
    plain.write_bytes(bytes(raw))
    with pytest.raises(tarfile.ReadError, match="corrupt"):
        map_input(str(plain), config, 0, date=DAY)
    gz = tmp_path / "t.tar.gz"
    gz.write_bytes(gzip.compress(bytes(raw)))
    with pytest.raises(tarfile.ReadError, match="corrupt"):
        map_input(str(gz), config, 0, date=DAY)


def test_corrupt_gzip_data_fails(tmp_path, config, day_lines):
    path = synth.write_tar_gz(tmp_path / "t.tar.gz", {"a": day_lines, "b": day_lines})
    raw = bytearray(path.read_bytes())
    mid = len(raw) // 2
    raw[mid : mid + 200] = bytes(200)
    path.write_bytes(bytes(raw))
    with pytest.raises(Exception):  # noqa: B017 - zlib, gzip, isal or tarfile, depending on the bytes hit
        map_input(str(path), config, 0, date=DAY)


def test_detection_does_not_depend_on_block_size(tmp_path, config):
    lines = ["garbage first line", *synth.day_lines("apache:combinedreqtime", DAY, 100)]
    (tmp_path / "x").write_text("\n".join(lines) + "\n")
    big = strip_run(map_input(str(tmp_path / "x"), config, 0, date=DAY))
    small = strip_run(map_input(str(tmp_path / "x"), config, 0, date=DAY, block_size=20))
    assert big == small and big["quality"]["lines_parsed"] == 101  # 100 lines + 1 from the previous day


def test_crlf_line_ends(tmp_path, config):
    lines = synth.day_lines("apache:combinedreqtime", DAY, 200)
    (tmp_path / "lf").write_text("\n".join(lines) + "\n")
    (tmp_path / "crlf").write_text("\r\n".join(lines) + "\r\n")
    lf, crlf = (strip_run(map_input(str(tmp_path / n), config, 0, date=DAY)) for n in ("lf", "crlf"))
    assert lf == crlf
