"""Streaming input: tar members, gzip, plain files and stdin, cut into blocks of whole lines.

Nothing is written to disk. Gzip is decompressed with ISA-L (`isal`) when it is installed, in a separate
thread so decompression overlaps the rest of the work, and with the standard library otherwise.
"""

import gzip
import io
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


class _Prefixed(io.RawIOBase):
    """Bytes already read from a stream, followed by the rest of the stream."""

    def __init__(self, prefix: bytes, stream: BinaryIO):
        self._prefix = prefix
        self._stream = stream

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:
        if self._prefix:
            n = min(len(b), len(self._prefix))
            b[:n] = self._prefix[:n]
            self._prefix = self._prefix[n:]
            return n
        data = self._stream.read(len(b))
        b[: len(data)] = data
        return len(data)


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
    return header, io.BufferedReader(_Prefixed(header, stream), buffer_size=1024 * 1024)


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

        tar = stack.enter_context(tarfile.open(fileobj=stream, mode="r|"))

        def members() -> Iterator[tuple[str, BinaryIO]]:
            for member in tar:
                if not member.isfile():
                    continue
                f = tar.extractfile(member)
                if f is None:
                    continue
                h, s = peek(f)
                if h.startswith(GZIP_MAGIC):
                    s = _gunzip(s, threaded=False)
                yield member.name, s
            # In stream mode an invalid header reads as the end of the archive. Only zero padding may
            # follow it; reading to the end also has gzip check its CRC and length.
            while chunk := stream.read(1 << 20):
                if chunk.strip(b"\0"):
                    raise tarfile.ReadError("data after the end of the tar archive: the input is corrupt")

        yield members()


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
