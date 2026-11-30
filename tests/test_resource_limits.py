"""
Malformed metadata must not use memory or time out of proportion to its size.

Each input is parsed in a child process with a 1 GiB limit, Linux only.
"""

import os
import sys
import json
import subprocess

import pytest

ADDRESS_SPACE_LIMIT = 1 << 30   # bytes, per child process
PARSE_TIME_LIMIT = 20.0         # seconds for dnPE() on one input; the unbounded cases take longer or run out of memory
CHILD_TIMEOUT = 120             # seconds for the whole child, including building the input

CHILD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "limits_child.py")

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="needs RLIMIT_AS to bound the child process"
)


def parse_isolated(builder, *args, action=""):
    """Build `builder(*args)` and parse it in a memory-limited child; return its summary."""
    cmd = [sys.executable, CHILD, str(ADDRESS_SPACE_LIMIT), builder, json.dumps(args)]
    if action:
        cmd.append(action)
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=CHILD_TIMEOUT)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")[-2000:]
    result = json.loads(proc.stdout.decode("utf-8").splitlines()[-1])
    assert "error" not in result, "{}{}: {} after {} MB".format(builder, args, result["error"], result["maxrss_mb"])
    assert result["elapsed"] < PARSE_TIME_LIMIT, "{}{}: {:.1f} s".format(builder, args, result["elapsed"])
    return result


def warned(result, text):
    return any(text in w for w in result["warnings"])


def test_valid_minimal_assembly():
    r = parse_isolated("minimal", 1)
    assert r["tables"] == {"Module": 1}
    assert not warned(r, "remain in the stream")


def test_row_count_larger_than_stream():
    r = parse_isolated("minimal", 0xFFFFFFFF)
    assert r["declared"]["Module"] == 0xFFFFFFFF
    assert r["tables"]["Module"] <= 1
    assert warned(r, "remain in the stream")


def test_row_count_larger_than_stream_at_high_rva():
    # the table fits below the stream's RVA plus size, but not in the stream
    r = parse_isolated("minimal", 0x06000000, 0x40000000)
    assert r["tables"]["Module"] <= 1
    assert warned(r, "remain in the stream")


def test_tables_after_a_table_without_rows():
    import synthetic

    import dnfile

    # TypeRef gets no rows, but its declared row still comes before
    # StandAloneSig, which therefore lies beyond the stream
    dn = dnfile.dnPE(data=synthetic.short_tail_tables())
    sig = dn.net.mdtables.StandAloneSig
    assert sig is None or len(sig.rows) == 0


def test_row_count_keeps_rows_that_fit():
    r = parse_isolated("minimal", 3)
    assert r["declared"]["Module"] == 3
    assert r["tables"]["Module"] == 1
