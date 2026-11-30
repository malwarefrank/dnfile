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


def test_many_stream_headers_share_the_metadata():
    # 0xFFFD headers, each covering about 1 MB of the metadata block
    r = parse_isolated("stream_headers", 0xFFFD, 0x100000, True)
    assert r["streams"] == 0xFFFF
    assert r["tables"] == {"Module": 1}


def test_many_stream_headers_outside_the_metadata():
    # the same, with the region behind MetaDataSize: read once, not per header
    r = parse_isolated("stream_headers", 0xFFFD, 0x100000, False)
    assert r["tables"] == {"Module": 1}


def test_many_stream_headers_outside_the_metadata_with_different_sizes():
    # each header covers a different part of the 4 MB region behind MetaDataSize;
    # together the copies may not exceed the file size
    r = parse_isolated("stream_headers_distinct", 0xFFFD, 4000000)
    assert r["tables"] == {"Module": 1}
    assert warned(r, "exceeds the file size")
    assert r["warning_count"] < 100


def test_stream_headers_beyond_the_metadata_are_not_read():
    r = parse_isolated("minimal_many_streams")
    assert r["tables"] == {"Module": 1}
    assert warned(r, "outside the metadata")


def test_damaged_stream_header_recovery_scan():
    # recovering from a bad header scans the rest of the metadata for a stream name
    r = parse_isolated("damaged_stream_header", 4000000)
    assert r["tables"] == {"Module": 1}


def test_duplicate_tables_stream_uses_the_last():
    r = parse_isolated("duplicate_tables_stream", 0x7FFFFFF)
    assert r["tables"] == {"Module": 1}


def test_many_tables_stream_headers_over_the_same_rows():
    # 2,000 "#~" headers that all cover the same 5,001 rows: 10,002,000 rows if every stream is parsed
    r = parse_isolated("tables_stream_headers", 2000, 5000)
    assert r["streams"] == 2002
    assert r["tables"] == {"Module": 1, "StandAloneSig": 5000}
    assert warned(r, "of 2000 metadata tables streams")
    assert r["warning_count"] < 100


def test_extra_tables_streams_are_parsed():
    import synthetic

    import dnfile

    # every tables stream object is parsed, as before, up to MAX_TABLES_STREAMS of them:
    # the last one, which is mdtables, and the first of the others
    limit = dnfile.stream.MAX_TABLES_STREAMS
    dn = dnfile.dnPE(data=synthetic.tables_stream_headers(limit + 1, 10))
    tables_streams = [s for s in dn.net.metadata.streams_list if isinstance(s, dnfile.stream.MetaDataTables)]
    assert [len(s.tables_list) for s in tables_streams] == [2] * (limit - 1) + [0, 2]
    assert dn.net.mdtables is tables_streams[-1]
    assert len(tables_streams[0].StandAloneSig.rows) == 10


def test_stream_data_views_read_like_copies():
    # streams inside the metadata block are views until read; reading gives the same bytes as before
    import synthetic

    import dnfile

    data = synthetic.stream_headers(3, 64, True)
    dn = dnfile.dnPE(data=data)
    root = data.find(b"BSJB")
    md_size = len(dn.net.metadata._block)
    for s in dn.net.metadata.streams_list:
        start = root + s.struct.Offset
        expected = data[start:start + s.struct.Size]
        assert s.sizeof() == len(expected)
        assert s.__data__ == expected
        assert isinstance(s.__data__, bytes)
    assert md_size == len(dn.net.metadata._block)
    assert dn.net.strings.get(1).value == "x.dll"


def test_streams_can_be_pickled():
    import pickle

    import synthetic

    import dnfile

    # streams that were never read hold a memoryview into the metadata block
    dn = dnfile.dnPE(data=synthetic.stream_headers(3, 64, True))
    extra = [s for s in dn.net.metadata.streams_list if s.struct.Name == b"#Z"]
    copies = pickle.loads(pickle.dumps(extra))
    assert [s.__data__ for s in copies] == [s.__data__ for s in extra]
