"""Streaming input: tar members, gzip, plain files and stdin, cut into blocks of whole lines.

Nothing is written to disk. Gzip is decompressed with ISA-L (`isal`) when it is installed, in a separate
thread so decompression overlaps the rest of the work, and with the standard library otherwise.
"""

import gzip
import logging
import sys
import tarfile
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from typing import BinaryIO

log = logging.getLogger(__name__)

try:
    from isal import igzip, igzip_threaded
except ImportError:  # pragma: no cover - depends on the environment
    igzip = igzip_threaded = None

GZIP_MAGIC = b"\x1f\x8b"
TAR_MAGIC_OFFSET = 257
HEADER_SIZE = 512
DEFAULT_BLOCK_SIZE = 32 * 1024 * 1024
MAX_LINE = 16 * 1024 * 1024


def decompressor() -> str:
    return "isal" if igzip is not None else "zlib"


class _Prefixed:
    """Bytes already read from a stream, followed by the rest of the stream.

    Once the prefix is consumed, reads go straight to the stream: no extra buffer or copy.
    """

    def __init__(self, prefix: bytes, stream: BinaryIO):
        self._prefix = prefix
        self._stream = stream

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:  # used by the gzip readers
        data = self.read(len(b))
        b[: len(data)] = data
        return len(data)

    def read(self, n: int | None = -1) -> bytes:
        if not self._prefix:
            return self._stream.read(n)
        prefix = self._prefix
        if n is None or n < 0:
            self._prefix = b""
            return prefix + self._stream.read()
        if n <= len(prefix):
            self._prefix = prefix[n:]
            return prefix[:n]
        self._prefix = b""
        return prefix + self._stream.read(n - len(prefix))


def peek(stream: BinaryIO, n: int = HEADER_SIZE) -> tuple[bytes, BinaryIO]:
    """The first `n` bytes of `stream` (fewer if it is shorter), and a stream that still starts at the
    beginning."""
    parts = []
    size = 0
    while size < n:
        data = stream.read(n - size)
        if not data:
            break
        parts.append(data)
        size += len(data)
    header = b"".join(parts)
    return header, _Prefixed(header, stream)


def _gunzip(stream: BinaryIO, threaded: bool) -> BinaryIO:
    if igzip_threaded is not None and threaded:
        return igzip_threaded.open(stream, "rb", threads=1)
    if igzip is not None:
        return igzip.IGzipFile(fileobj=stream, mode="rb")
    return gzip.GzipFile(fileobj=stream, mode="rb")


def _is_tar(header: bytes) -> bool:
    return header[TAR_MAGIC_OFFSET : TAR_MAGIC_OFFSET + 5] == b"ustar"


@contextmanager
def open_members(path: str, name: str | None = None) -> Iterator[Iterator[tuple[str, BinaryIO]]]:
    """Yields an iterator of ``(member name, uncompressed stream)``.

    `path` is a file or ``-`` for stdin. Gzip (single or concatenated members) and tar are recognised by
    their content, not their name; a tar member may itself be gzipped.
    """
    with ExitStack() as stack:
        if path == "-":
            raw: BinaryIO = sys.stdin.buffer
            name = name or "-"
        else:
            raw = stack.enter_context(open(path, "rb"))
            name = name or path.rsplit("/", 1)[-1]
        header, stream = peek(raw)
        if header.startswith(GZIP_MAGIC):
            stream = stack.enter_context(_gunzip(stream, threaded=True))
            header, stream = peek(stream)

        if not _is_tar(header):
            yield iter([(name, stream)])
            return

        def members() -> Iterator[tuple[str, BinaryIO]]:
            for member_name, member in iter_tar(stream):
                h, s = peek(member)
                if h.startswith(GZIP_MAGIC):
                    s = _gunzip(s, threaded=False)
                yield member_name, s

        yield members()


def _read_exact(stream: BinaryIO, n: int) -> bytes:
    parts, size = [], 0
    while size < n:
        data = stream.read(min(n - size, 1 << 20))
        if not data:
            break
        parts.append(data)
        size += len(data)
    return b"".join(parts)


def _skip(stream: BinaryIO, n: int) -> None:
    while n > 0:
        data = stream.read(min(n, 1 << 20))
        if not data:
            raise tarfile.ReadError("unexpected end of the tar archive: the input is truncated")
        n -= len(data)


def _pax_records(data: bytes) -> dict[str, str]:
    """``key=value`` records of a pax extended header: ``"<length> <key>=<value>\\n"``."""
    out, pos = {}, 0
    while pos < len(data):
        sp = data.find(b" ", pos)
        if sp < 0:
            break
        length = int(data[pos:sp])
        key, _, value = data[sp + 1 : pos + length - 1].partition(b"=")
        out[key.decode("utf-8", "surrogateescape")] = value.decode("utf-8", "surrogateescape")
        pos += length
    return out


class _Member:
    """The data of one tar member, read straight from the archive stream."""

    def __init__(self, stream: BinaryIO, size: int):
        self._stream = stream
        self.remaining = size

    def readable(self) -> bool:
        return True

    def read(self, n: int | None = -1) -> bytes:
        if self.remaining <= 0:
            return b""
        if n is None or n < 0 or n > self.remaining:
            n = self.remaining
        data = self._stream.read(n)
        if not data:
            raise tarfile.ReadError("unexpected end of the tar archive: the input is truncated")
        self.remaining -= len(data)
        return data


def iter_tar(stream: BinaryIO) -> Iterator[tuple[str, BinaryIO]]:
    """Regular-file members of a tar stream (ustar, GNU or pax), as ``(name, stream)``.

    Python's `tarfile` copies the data several times in stream mode; this reads member data straight from
    `stream`. Headers are still parsed and checksummed by `tarfile.TarInfo`. Each member stream must be read
    before asking for the next member; what is left of it is skipped.
    """
    long_name: str | None = None
    pax: dict[str, str] = {}
    while True:
        header = _read_exact(stream, tarfile.BLOCKSIZE)
        if not header:
            return  # no end-of-archive marker, but nothing missing either
        if len(header) < tarfile.BLOCKSIZE:
            raise tarfile.ReadError("unexpected end of the tar archive: the input is truncated")
        if not header.strip(b"\0"):
            # End of archive. Only zero padding may follow; reading to the end also has gzip check its CRC.
            while chunk := stream.read(1 << 20):
                if chunk.strip(b"\0"):
                    raise tarfile.ReadError("data after the end of the tar archive: the input is corrupt")
            return
        try:
            info = tarfile.TarInfo.frombuf(header, "utf-8", "surrogateescape")
        except tarfile.HeaderError as e:
            raise tarfile.ReadError(f"invalid tar header ({e}): the input is corrupt") from None
        size = info.size
        if info.type in (tarfile.XHDTYPE, tarfile.XGLTYPE, tarfile.GNUTYPE_LONGNAME):
            data = _read_exact(stream, size)
            _skip(stream, -size % tarfile.BLOCKSIZE)
            if info.type == tarfile.GNUTYPE_LONGNAME:
                long_name = data.rstrip(b"\0").decode("utf-8", "surrogateescape")
            elif info.type == tarfile.XHDTYPE:
                pax = _pax_records(data)
            continue
        name = pax.get("path") or long_name or info.name
        if "size" in pax:
            size = int(pax["size"])
        long_name, pax = None, {}
        if info.type in tarfile.REGULAR_TYPES:
            member = _Member(stream, size)
            yield name, member
            _skip(stream, member.remaining)
        else:
            _skip(stream, size)
        _skip(stream, -size % tarfile.BLOCKSIZE)


def iter_blocks(
    stream: BinaryIO, block_size: int = DEFAULT_BLOCK_SIZE, max_line: int = MAX_LINE
) -> Iterator[bytes]:
    """Blocks of about `block_size` bytes, each ending at a newline. A missing final newline is added.

    A line longer than `max_line` is cut, so a file without newlines can't exhaust memory.
    """
    rest = b""
    while True:
        chunk = stream.read(block_size)
        if not chunk:
            break
        buf = rest + chunk if rest else chunk
        cut = buf.rfind(b"\n")
        if cut < 0:
            rest = buf
            if len(buf) > max_line:
                log.warning("line longer than %d bytes cut", max_line)
                yield buf + b"\n"
                rest = b""
            continue
        yield buf[: cut + 1]
        rest = buf[cut + 1 :]
    if rest:
        yield rest + b"\n"
