"""Guard: the tests hold no real log data.

Every IPv4 address under tests/ must be in a documentation, private or loopback range, or in one of the
networks the shipped configs filter (public FCCN and monitoring ranges). IPv6 addresses must be documentation
(2001:db8::/32), private or the configs' FCCN prefixes.
"""

import ipaddress
import re
from pathlib import Path

from arquivo_log_metrics.config import load_config
from conftest import CONFIG_DIR

TESTS = Path(__file__).parent
IPV4 = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])")
IPV6 = re.compile(
    r"(?<![\w:])((?:[0-9a-fA-F]{1,4}:){2,7}[0-9a-fA-F]{0,4}|(?:[0-9a-fA-F]{1,4}:)+:[0-9a-fA-F:]*)(?![\w:])"
)
ALLOWED = [
    ipaddress.ip_network(n)
    for n in (
        "192.0.2.0/24",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "2001:db8::/32",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "127.0.0.0/8",
        "0.0.0.0/8",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
        "::ffff:0:0/96",
    )
]
# Public addresses chosen to test a range boundary, not taken from logs.
BOUNDARY_EXAMPLES = {"172.32.0.1"}
for path in CONFIG_DIR.glob("*.toml"):
    c = load_config(path)
    ALLOWED += c.internal_networks + c.monitoring_networks


def allowed(text: str) -> bool:
    if text in BOUNDARY_EXAMPLES:
        return True
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return True  # not an address (a version number, a time)
    return any(addr in n for n in ALLOWED if n.version == addr.version)


def test_no_real_addresses_in_the_tests():
    offending = []
    for path in sorted(TESTS.rglob("*")):
        if (
            path == Path(__file__)
            or not path.is_file()
            or path.suffix not in (".py", ".json", ".txt", ".toml")
        ):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for m in (*IPV4.finditer(text), *IPV6.finditer(text)):
            if not allowed(m.group(1)):
                offending.append(f"{path.relative_to(TESTS)}: {m.group(1)}")
    assert not offending, "use documentation addresses (192.0.2.0/24, 2001:db8::/32):\n" + "\n".join(
        offending
    )


def test_the_guard_catches_a_real_looking_address():
    assert not allowed("8.8.8.8") and not allowed("2a00:1450::1")
    assert allowed("192.0.2.10") and allowed("2001:db8::7") and allowed("1.2")
