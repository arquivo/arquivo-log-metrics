"""Apache httpd access log formats.

All formats start like ``combined`` and may add ``%v`` after the timestamp and space-separated fields after
the User-Agent::

    %h %l %u %t [%v] "%r" %>s %b "%{Referer}i" "%{User-Agent}i" [%D] [%{ARQUIVO_BLOCK}e]

Lines are split on fixed separators instead of a regular expression. Apache escapes ``"`` and ``\\`` inside
quoted fields, so a space followed by ``"`` only ever opens a quoted field: that finds the Referer and
User-Agent from the end of the line, whatever they contain.
"""

from dataclasses import dataclass

from ..record import FIELD_BLOCK, FIELD_DURATION
from .clock import LocalClock


@dataclass(frozen=True)
class ApacheFormat:
    name: str
    vhost: bool
    trailing: tuple[str, ...]

    @property
    def fields(self) -> frozenset[str]:
        return frozenset(self.trailing)


FORMATS = {
    f.name: f
    for f in (
        ApacheFormat("apache:combinedreqtime", vhost=False, trailing=(FIELD_DURATION, FIELD_BLOCK)),
        ApacheFormat("apache:vhost", vhost=True, trailing=(FIELD_DURATION,)),
        ApacheFormat("apache:reqtime", vhost=False, trailing=(FIELD_DURATION,)),
        ApacheFormat("apache:combined", vhost=False, trailing=()),
    )
}


class ApacheParser:
    def __init__(self, fmt: ApacheFormat, clock: LocalClock, default_vhost: bytes | None = None):
        self.format = fmt
        self.name = fmt.name
        self.fields = fmt.fields
        self.clock = clock
        self.default_vhost = default_vhost
        self._vhost = fmt.vhost
        self._ntrail = len(fmt.trailing)
        self._duration = FIELD_DURATION in fmt.trailing
        self._block = FIELD_BLOCK in fmt.trailing

    def parse(self, line: bytes) -> tuple | str:
        """A record tuple (see `record.Record`), or the reason the line was rejected."""
        sp = line.find(b" ")
        lb = line.find(b" [", sp)
        if sp <= 0 or lb < 0 or line[lb + 28 : lb + 30] != b"] ":
            return "bad_format"
        tv = self.clock.apache(line[lb + 2 : lb + 28])
        if tv is None:
            return "bad_timestamp"
        pos = lb + 30
        vhost = self.default_vhost
        if self._vhost:
            end = line.find(b" ", pos)
            if end < 0:
                return "bad_format"
            vhost = line[pos:end]
            pos = end + 1
        if line[pos : pos + 1] != b'"':
            return "bad_format"

        if self._ntrail:
            parts = line.rsplit(b" ", self._ntrail)
            if len(parts) != self._ntrail + 1:
                return "bad_format"
            rest = parts[0]
        else:
            rest = line
        if not rest.endswith(b'"'):
            return "bad_format"
        ua_open = rest.rfind(b' "', pos, len(rest) - 1)
        if ua_open < 0 or rest[ua_open - 1 : ua_open] != b'"':
            return "bad_format"
        ref_open = rest.rfind(b' "', pos, ua_open - 1)
        if ref_open < 0:
            return "bad_format"
        head = rest[pos + 1 : ref_open].rsplit(b" ", 2)
        if len(head) != 3 or not head[0].endswith(b'"'):
            return "bad_format"
        request, status, nbytes = head

        try:
            status = int(status)
            nbytes = 0 if nbytes == b"-" else int(nbytes)
        except ValueError:
            return "bad_status_or_bytes"

        duration = None
        block = None
        if self._ntrail:
            if self._duration:
                try:
                    duration = int(parts[1])
                except ValueError:
                    return "bad_duration"
            if self._block:
                block = parts[2]
                if block == b"-":
                    block = b""

        # "%r" is normally "METHOD TARGET PROTOCOL". Apache logs "-" when no request line arrived (e.g. a
        # 408 on an idle connection) and the raw bytes when it was malformed: still a request, with no path.
        req = request[:-1].split()
        if len(req) >= 2:
            method = req[0]
            target = req[1] if len(req) <= 3 else b" ".join(req[1:-1])
            if target[:1] != b"/" and b"://" in target:  # absolute form: "GET http://arquivo.pt/x HTTP/1.1"
                slash = target.find(b"/", target.find(b"://") + 3)
                target = target[slash:] if slash >= 0 else b"/"
        else:
            method = target = b""
        path, sep, query = target.partition(b"?")

        return (
            tv[0],
            tv[1],
            line[:sp],
            vhost,
            method,
            path,
            query if sep else None,
            status,
            nbytes,
            duration,
            rest[ua_open + 2 : -1],
            rest[ref_open + 2 : ua_open - 1],
            block,
        )
