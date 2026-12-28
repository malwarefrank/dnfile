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


def test_alternating_list_columns():
    # TypeDef.MethodList 1, 0xFFFF, 1, ...: every second type would own all methods
    r = parse_isolated("alternating_lists", 12000)
    assert r["tables"]["TypeDef"] == 12000
    # runs are built as before until 1,000,000 list entries, then kept in order
    assert r["list_entries"] <= 1000000 + 12000
    assert warned(r, "list start below the")


def test_large_table_parses_in_linear_time():
    # quadratic before: 50,000 rows took 5.3 s on x86-64, 150,000 rows take
    # about nine times as long
    r = parse_isolated("typerefs", 150000)
    assert r["tables"]["TypeRef"] == 150000


def test_list_runs_of_valid_tables():
    import synthetic

    import dnfile

    dn = dnfile.dnPE(data=synthetic.alternating_lists(6, alternate=False))
    runs = [[m.row_index for m in row.MethodList] for row in dn.net.mdtables.TypeDef]
    assert runs == [[1], [2], [3], [4], [5], [6]]


def test_list_runs_of_unordered_columns():
    import synthetic

    import dnfile

    # within the budget, runs are what they were before: each row's run ends
    # where the next row's starts
    dn = dnfile.dnPE(data=synthetic.alternating_lists(6))
    runs = [[m.row_index for m in row.MethodList] for row in dn.net.mdtables.TypeDef]
    assert runs == [[1, 2, 3, 4, 5, 6], [], [1, 2, 3, 4, 5, 6], [], [1, 2, 3, 4, 5, 6], []]


def test_list_runs_kept_in_order_after_the_budget(monkeypatch):
    import synthetic

    import dnfile

    # with no budget left, a start below the previous start (0xFFFF) is raised
    # to it, past the end of the table
    monkeypatch.setattr(dnfile.stream, "MAX_LIST_ENTRIES", 0)
    dn = dnfile.dnPE(data=synthetic.alternating_lists(6))
    runs = [[m.row_index for m in row.MethodList] for row in dn.net.mdtables.TypeDef]
    assert runs == [[1, 2, 3, 4, 5, 6], [], [], [], [], []]


def test_list_budget_is_shared_by_tables_streams(monkeypatch):
    import synthetic

    import dnfile

    # two "#~" headers over the same rows.  the first stream uses up the
    # budget in its third row, so the second stream keeps its runs in order
    # from the start
    monkeypatch.setattr(dnfile.stream, "MAX_LIST_ENTRIES", 7)
    dn = dnfile.dnPE(data=synthetic.alternating_lists(6, streams=2))
    tables_streams = [s for s in dn.net.metadata.streams_list if isinstance(s, dnfile.stream.MetaDataTables)]
    runs = [[[m.row_index for m in row.MethodList] for row in s.TypeDef] for s in tables_streams]
    assert runs[0] == [[1, 2, 3, 4, 5, 6], [], [1, 2, 3, 4, 5, 6], [], [], []]
    assert runs[1] == [[1, 2, 3, 4, 5, 6], [], [], [], [], []]


def test_alternating_list_columns_in_many_tables_streams():
    # four "#~" headers over 6,000 TypeDef and 6,000 MethodDef rows: 18 million
    # list entries per stream without a budget
    r = parse_isolated("alternating_lists", 6000, True, 4)
    assert r["streams"] == 5
    assert r["tables"]["TypeDef"] == 6000
    # the first stream uses up the budget; mdtables is the last one
    assert r["list_entries"] <= 6000


def test_rows_sharing_one_large_blob():
    r = parse_isolated("shared_blob", 1000, 1000000)
    assert r["tables"]["Field"] == 1000


def test_rows_sharing_one_large_string():
    r = parse_isolated("shared_string", 2000, 1000000)
    assert r["tables"]["ModuleRef"] == 2000


def test_strings_heap_without_terminator():
    r = parse_isolated("shared_string", 2000, 4000000, False)
    assert r["tables"]["ModuleRef"] == 2000


def test_rows_referencing_overlapping_strings():
    # 4,000 different suffixes of one 1 MB string
    r = parse_isolated("suffix_strings", 4000, 1000000)
    assert r["tables"]["ModuleRef"] == 4000
    assert warned(r, "exceed the budget")


def test_small_blob_at_the_start_of_a_large_heap():
    # each lookup used to copy the heap from the index to its end:
    # 20,000 rows on 8 MB took 9.8 s on x86-64, this input four times as long
    r = parse_isolated("blob_scan", 40000, 16000000)
    assert r["tables"]["Field"] == 40000


def test_walking_the_user_strings_heap():
    r = parse_isolated("user_strings", 400000, action="walk_user_strings")
    assert r["user_strings"] == 400000


def test_shared_heap_items_are_separate_objects():
    import synthetic

    import dnfile

    dn = dnfile.dnPE(data=synthetic.shared_blob(3, 100))
    signatures = [row.Signature for row in dn.net.mdtables.Field]
    assert all(s.value == b"A" * 100 for s in signatures)
    assert len(set(id(s) for s in signatures)) == 3
    item = dn.net.blobs.get(1)
    assert item.value == b"A" * 100
    assert item.raw_size == 101


def test_strings_heap_lookups():
    import dnfile
    from dnfile.base import StreamStruct
    from dnfile.stream import StringsHeap

    def heap(data):
        struct = StreamStruct(("IMAGE_CLR_STREAM", ["I,Offset", "I,Size", "12s,Name"]))
        struct.Offset = 0
        struct.Size = len(data)
        struct.Name = b"#Strings"
        return StringsHeap(0, struct, data)

    h = heap(b"\0abc\0def")
    assert h.get(1).value == "abc"
    assert h.get(2).value == "bc"
    assert h.get(4).value == ""
    # no terminator after offset 5: unchanged behaviour, the last byte is dropped
    assert h.get(5).value == "de"
    assert h.get(1, max_length=2) is None
    assert h.get(1, max_length=3).value == "abc"
    big = heap(b"\0" + b"A" * 20)
    assert big.get(1, max_length=10) is None
    assert big.get(1, max_length=30).value == "A" * 19


def test_heap_lookup_budget_is_shared_by_tables_streams(monkeypatch):
    import synthetic

    import dnfile

    # two "#~" headers over 10 ModuleRef rows that name suffixes of a
    # 100-byte string.  the first stream uses up a budget of 250 bytes, so
    # the second stream resolves no name
    monkeypatch.setattr(dnfile.stream, "HEAP_LOOKUP_FACTOR", 0)
    monkeypatch.setattr(dnfile.stream, "HEAP_LOOKUP_MIN_BYTES", 250)
    dn = dnfile.dnPE(data=synthetic.suffix_strings(10, 100, streams=2))
    tables_streams = [s for s in dn.net.metadata.streams_list if isinstance(s, dnfile.stream.MetaDataTables)]
    names = [[row.Name for row in s.ModuleRef.rows] for s in tables_streams]
    assert [n is not None for n in names[0]] == [True] * 3 + [False] * 7
    assert names[1] == [None] * 10


def test_resource_set_count_larger_than_resource():
    r = parse_isolated("resource_set_count", 0xFFFFFFFF)
    assert r["resources"] == 1
    assert r["entries"] == 0
    assert any("resources need" in w for w in r["pe_warnings"])


def test_rows_sharing_one_resource():
    r = parse_isolated("shared_resource", 2000, 1000000)
    assert r["resources"] == 2000


def test_rows_with_overlapping_resources():
    r = parse_isolated("overlapping_resources", 2000, 1000000)
    assert warned(r, "exceed the file size")


def test_unreadable_resource_does_not_hide_later_ones():
    import synthetic

    import dnfile

    dn = dnfile.dnPE(data=synthetic.unreadable_then_raw_resource())
    assert [r.data for r in dn.net.resources] == [b"DATA"]


def test_resource_entries_sharing_one_name():
    r = parse_isolated("resource_set_shared", 2000, 1000000, "name")
    assert r["entries"] == 2000


def test_resource_entries_sharing_one_value():
    r = parse_isolated("resource_set_shared", 2000, 1000000, "value")
    assert r["entries"] == 2000


def test_resource_entries_with_overlapping_names():
    # 2,000 names of about 1 MB each, all inside one 1 MB section
    r = parse_isolated("resource_set_overlapping_names", 2000, 1000000)
    assert r["entries"] == 2000
    assert any("names and values exceed" in w for w in r["pe_warnings"])


def test_resource_set_entries():
    import synthetic

    import dnfile

    dn = dnfile.dnPE(data=synthetic.resource_set(["one", "two"], [b"1", b"22"]))
    rs = dn.net.resources[0].data
    assert [e.name for e in rs.entries] == ["one", "two"]
    assert [e.value for e in rs.entries] == [b"1", b"22"]
    assert [e.type_name for e in rs.entries] == ["System.ByteArray"] * 2

    dn = dnfile.dnPE(data=synthetic.resource_set_shared(3, 10, "value"))
    entries = dn.net.resources[0].data.entries
    assert [e.value for e in entries] == [b"C" * 10] * 3
    assert len(set(id(e) for e in entries)) == 3


def test_decimal_values():
    import synthetic

    import dnfile

    parts = [
        (15, 1 << 16),                  # 1.5
        (12345, 2 << 16 | 1 << 31),     # -123.45
        (7, 0),
        (1 << 32, 0),                   # needs the second 32 bits
        (1 << 64, 0),                   # needs the third 32 bits
    ]
    dn = dnfile.dnPE(data=synthetic.resource_set_decimals(parts))
    entries = dn.net.resources[0].data.entries
    assert [e.type_name for e in entries] == ["System.Decimal"] * 5
    assert [e.value for e in entries] == [1.5, -123.45, 7, 1 << 32, 1 << 64]


def test_decimal_scale_is_not_used_unshifted():
    # 10 ** 0xFF0000 for each value took minutes for a file of a few KB
    r = parse_isolated("many_decimals", 400, 0x00FF0000)
    assert r["entries"] == 400
