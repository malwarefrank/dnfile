"""
Build small synthetic .NET assemblies for tests of malformed input.
"""

import struct
from typing import Dict, List, Tuple, Optional

FILE_ALIGN = 0x200
SECT_ALIGN = 0x1000
CLR_HEADER_SIZE = 0x48

# table numbers (ECMA-335 II.22)
MODULE = 0x00
TYPEREF = 0x01
TYPEDEF = 0x02
FIELD = 0x04
METHODDEF = 0x06
STANDALONESIG = 0x11
MODULEREF = 0x1A
MANIFESTRESOURCE = 0x28

# HeapSizes bits of the #~ header
WIDE_STRINGS = 0x01
WIDE_BLOBS = 0x04

# "<Module>"-free minimal strings heap: index 1 = "x.dll", index 7 = "r.resources"
STRINGS = b"\0x.dll\0r.resources\0\0"
MODULE_ROW = struct.pack("<HHHHH", 0, 1, 0, 0, 0)


def _align(x: int, a: int) -> int:
    return (x + a - 1) // a * a


def compressed(n: int) -> bytes:
    """ECMA-335 II.23.2 compressed unsigned integer."""
    if n < 0x80:
        return bytes([n])
    if n < 0x4000:
        return struct.pack(">H", 0x8000 | n)
    return struct.pack(">I", 0xC0000000 | n)


def tables_stream(rows: Dict[int, int], row_data: bytes, heap_sizes: int = 0) -> bytes:
    """A #~ stream: header, one row count per table in `rows`, then `row_data`."""
    valid = 0
    for t in rows:
        valid |= 1 << t
    out = struct.pack("<IBBBBQQ", 0, 2, 0, heap_sizes, 1, valid, 0)
    for t in sorted(rows):
        out += struct.pack("<I", rows[t])
    out += row_data
    out += b"\0" * (-len(out) % 4)
    return out


def metadata(streams: List[Tuple[bytes, bytes]], extra_headers: Optional[List[Tuple[bytes, int, int]]] = None,
             tail: bytes = b"") -> bytes:
    """
    A metadata root with the given streams (name, data), laid out in order.

    `extra_headers` adds stream headers (name, offset, size) that point at
    arbitrary offsets instead of data of their own.  `tail` is appended after
    the stream data and counts as part of the metadata.
    """
    version = b"v4.0.30319\0\0"
    extra_headers = extra_headers or []
    head_len = 16 + len(version) + 4
    hdr_len = sum(8 + _align(len(n) + 1, 4) for n, _ in streams)
    hdr_len += sum(8 + _align(len(n) + 1, 4) for n, _, _ in extra_headers)
    n_streams = len(streams) + len(extra_headers)
    parts = [b"BSJB" + struct.pack("<HHII", 1, 1, 0, len(version)) + version + struct.pack("<HH", 0, n_streams)]
    off = head_len + hdr_len
    body = []
    body_len = 0
    for name, data in streams:
        parts.append(struct.pack("<II", off + body_len, len(data)) + name + b"\0" * (_align(len(name) + 1, 4) - len(name)))
        body.append(data + b"\0" * (-len(data) % 4))
        body_len += len(body[-1])
    for name, h_off, h_size in extra_headers:
        parts.append(struct.pack("<II", h_off, h_size) + name + b"\0" * (_align(len(name) + 1, 4) - len(name)))
    md = b"".join(parts)
    assert len(md) == head_len + hdr_len
    return md + b"".join(body) + tail


def pe32(md: bytes, resources: bytes = b"", va: int = 0x2000, md_size: Optional[int] = None,
         trailer: bytes = b"") -> bytes:
    """
    Wrap metadata (and resources) in a PE32 DLL with one section at `va`.

    `md_size` overrides the MetaDataSize field of the CLR header.  `trailer`
    is placed in the section after the metadata and resources.
    """
    md_rva = va + CLR_HEADER_SIZE
    res_rva = md_rva + len(md) if resources else 0
    clr = struct.pack("<IHHIIIIII", CLR_HEADER_SIZE, 2, 5, md_rva, len(md) if md_size is None else md_size,
                      1, 0, res_rva, len(resources))
    clr += b"\0" * (CLR_HEADER_SIZE - len(clr))
    body = clr + md + resources + trailer
    raw_size = _align(len(body), FILE_ALIGN)
    dirs = [(0, 0)] * 16
    dirs[14] = (va, CLR_HEADER_SIZE)
    dos = b"MZ" + b"\0" * 0x3A + struct.pack("<I", 0x40)
    coff = b"PE\0\0" + struct.pack("<HHIIIHH", 0x14C, 1, 0, 0, 0, 0xE0, 0x2102)
    opt = struct.pack("<HBBIIIIIIIIIHHHHHHIIIIHHIIIIII",
                      0x10B, 8, 0, raw_size, 0, 0, 0, va, va, 0x10000000, SECT_ALIGN, FILE_ALIGN,
                      4, 0, 0, 0, 4, 0, 0, _align(va + len(body), SECT_ALIGN), FILE_ALIGN, 0, 3, 0x8540,
                      0x100000, 0x1000, 0x100000, 0x1000, 0, 16)
    opt += b"".join(struct.pack("<II", a, s) for a, s in dirs)
    sect = b".text\0\0\0" + struct.pack("<IIIIIIHHI", len(body), va, raw_size, FILE_ALIGN, 0, 0, 0, 0, 0x60000020)
    head = dos + coff + opt + sect
    head += b"\0" * (FILE_ALIGN - len(head))
    return head + body + b"\0" * (raw_size - len(body))


def minimal(module_rows: int = 1, va: int = 0x2000) -> bytes:
    """Module table that declares `module_rows` rows and holds one."""
    t = tables_stream({MODULE: module_rows}, MODULE_ROW)
    return pe32(metadata([(b"#~", t), (b"#Strings", STRINGS)]), va=va)


def short_tail_tables() -> bytes:
    """
    One Module row; TypeRef declares one 6-byte row but only 2 bytes remain;
    StandAloneSig declares one 2-byte row.  By the declared counts the
    StandAloneSig row lies beyond the stream.
    """
    t = tables_stream({MODULE: 1, TYPEREF: 1, STANDALONESIG: 1}, MODULE_ROW + b"\x07")
    return pe32(metadata([(b"#~", t), (b"#Strings", STRINGS), (b"#Blob", b"\0" * 8)]))


def consistent_rows(n: int) -> bytes:
    """`n` StandAloneSig rows (2 bytes each) that are all backed by data."""
    t = tables_stream({MODULE: 1, STANDALONESIG: n}, MODULE_ROW + b"\0" * (2 * n))
    return pe32(metadata([(b"#~", t), (b"#Strings", STRINGS)]))


def typerefs(n: int) -> bytes:
    """`n` TypeRef rows named "x.dll": a large but well-formed table."""
    # ResolutionScope is a coded index with two tag bits: four bytes above 2**14 rows
    row = struct.pack("<IHH" if n >= 1 << 14 else "<HHH", 0, 1, 0)
    t = tables_stream({MODULE: 1, TYPEREF: n}, MODULE_ROW + row * n)
    return pe32(metadata([(b"#~", t), (b"#Strings", STRINGS)]))


def stream_headers(n: int, region: int, inside: bool = True) -> bytes:
    """
    A valid assembly plus `n` stream headers named "#Z", each covering
    `region` bytes from metadata offset 0.

    With `inside`, the region is padding inside the metadata block; otherwise
    MetaDataSize covers only the root and the headers, and the region lies
    behind it in the section.
    """
    t = tables_stream({MODULE: 1}, MODULE_ROW)
    extra = [(b"#Z", 0, region)] * n
    if inside:
        md = metadata([(b"#~", t), (b"#Strings", STRINGS)], extra, tail=b"\0" * region)
        return pe32(md)
    md = metadata([(b"#~", t), (b"#Strings", STRINGS)], extra)
    return pe32(md, md_size=len(md), trailer=b"\0" * region)


def stream_headers_distinct(n: int, region: int) -> bytes:
    """
    A valid assembly plus `n` stream headers named "#Z" that point behind
    MetaDataSize, each with a different size, so that no two share a copy.
    """
    t = tables_stream({MODULE: 1}, MODULE_ROW)
    extra = [(b"#Z", 0, region - i) for i in range(n)]
    md = metadata([(b"#~", t), (b"#Strings", STRINGS)], extra)
    return pe32(md, md_size=len(md), trailer=b"\0" * region)


def alternating_lists(n: int, alternate: bool = True, streams: int = 1) -> bytes:
    """
    Module, `n` TypeDef and `n` MethodDef rows.  With `alternate`, the
    TypeDef.MethodList column is 1, 0xFFFF, 1, 0xFFFF, ...; otherwise it is
    1, 2, 3, ... (one method per type).  `streams` "#~" headers cover the
    rows.
    """
    rows = MODULE_ROW
    for r in range(n):
        ml = (1 if r % 2 == 0 else 0xFFFF) if alternate else r + 1
        rows += struct.pack("<IHHHHH", 0, 1, 0, 0, 1, ml)
    rows += b"\0" * (14 * n)
    t = tables_stream({MODULE: 1, TYPEDEF: n, METHODDEF: n}, rows)
    return pe32(repeat_tables_stream([(b"#~", t), (b"#Strings", STRINGS)], streams))


def duplicate_tables_stream(bad_rows: int = 0x7FFFFFF) -> bytes:
    """
    Two #~ streams: the first declares `bad_rows` MethodDef rows without
    data, the second is a valid one-row Module table.
    """
    bad = tables_stream({MODULE: 1, METHODDEF: bad_rows}, MODULE_ROW)
    good = tables_stream({MODULE: 1}, MODULE_ROW)
    return pe32(metadata([(b"#~", bad), (b"#Strings", STRINGS), (b"#~", good)]))


def repeat_tables_stream(streams: List[Tuple[bytes, bytes]], n: int) -> bytes:
    """
    metadata() of `streams`, whose first stream is "#~", with `n` "#~"
    headers in total that all cover the data of that stream.
    """
    # the stream data follows the root (32 bytes) and the headers
    offset = 32 + sum(8 + _align(len(name) + 1, 4) for name, _ in streams) + 12 * (n - 1)
    return metadata(streams, [(b"#~", offset, len(streams[0][1]))] * (n - 1))


def tables_stream_headers(n: int, rows: int) -> bytes:
    """`n` "#~" headers that all cover one stream of a Module row and `rows` StandAloneSig rows."""
    t = tables_stream({MODULE: 1, STANDALONESIG: rows}, MODULE_ROW + b"\0" * (2 * rows))
    return pe32(repeat_tables_stream([(b"#~", t), (b"#Strings", STRINGS), (b"#Blob", b"\0" * 4)], n))


def _field_rows(k: int, blob_index: int, wide_blob: bool) -> bytes:
    idx = struct.pack("<I", blob_index) if wide_blob else struct.pack("<H", blob_index)
    return (struct.pack("<HH", 0, 1) + idx) * k


def shared_blob(k: int, size: int) -> bytes:
    """`k` Field rows whose Signature all reference one blob of `size` bytes."""
    blob = b"\0" + compressed(size) + b"A" * size
    wide = len(blob) > 0xFFFF
    t = tables_stream({MODULE: 1, FIELD: k}, MODULE_ROW + _field_rows(k, 1, wide), WIDE_BLOBS if wide else 0)
    return pe32(metadata([(b"#~", t), (b"#Strings", STRINGS), (b"#Blob", blob)]))


def blob_scan(k: int, size: int) -> bytes:
    """`k` Field rows that reference a 1-byte blob at the start of a `size`-byte #Blob heap."""
    blob = b"\0\x01A" + b"\0" * (size - 3)
    wide = len(blob) > 0xFFFF
    t = tables_stream({MODULE: 1, FIELD: k}, MODULE_ROW + _field_rows(k, 1, wide), WIDE_BLOBS if wide else 0)
    return pe32(metadata([(b"#~", t), (b"#Strings", STRINGS), (b"#Blob", blob)]))


def _moduleref_tables(indexes: List[int], wide: bool) -> bytes:
    fmt = "<I" if wide else "<H"
    module = struct.pack("<H", 0) + struct.pack(fmt, 0) + b"\0" * 6
    rows = b"".join(struct.pack(fmt, i) for i in indexes)
    return tables_stream({MODULE: 1, MODULEREF: len(indexes)}, module + rows, WIDE_STRINGS if wide else 0)


def shared_string(k: int, size: int, nul: bool = True) -> bytes:
    """
    `k` ModuleRef rows whose Name all reference one `size`-byte string.
    With nul=False the #Strings heap does not end with a NUL.
    """
    heap = b"\0" + b"A" * size + (b"\0" if nul else b"")
    wide = len(heap) > 0xFFFF
    return pe32(metadata([(b"#~", _moduleref_tables([1] * k, wide)), (b"#Strings", heap)]))


def suffix_strings(k: int, size: int, streams: int = 1) -> bytes:
    """
    `k` ModuleRef rows whose Name reference offsets 1..k of one `size`-byte
    string.  `streams` "#~" headers cover the rows.
    """
    heap = b"\0" + b"A" * size + b"\0"
    wide = len(heap) > 0xFFFF
    t = _moduleref_tables(list(range(1, k + 1)), wide)
    return pe32(repeat_tables_stream([(b"#~", t), (b"#Strings", heap)], streams))


def _manifest_rows(offsets: List[int]) -> bytes:
    # Offset, Flags (Public), Name ("r.resources"), Implementation (0: this file)
    return b"".join(struct.pack("<IIHH", o, 1, 7, 0) for o in offsets)


def shared_resource(m: int, size: int) -> bytes:
    """`m` ManifestResource rows that all point at one raw resource of `size` bytes."""
    res = struct.pack("<I", size) + b"B" * size
    t = tables_stream({MODULE: 1, MANIFESTRESOURCE: m}, MODULE_ROW + _manifest_rows([0] * m))
    return pe32(metadata([(b"#~", t), (b"#Strings", STRINGS)]), resources=res)


def overlapping_resources(m: int, size: int) -> bytes:
    """
    `m` ManifestResource rows at offsets 0, 4, 8, ...: each reads a length
    field from the previous resource's body and covers most of the region.
    """
    res = struct.pack("<I", size) * (size // 4 + m + 1)
    t = tables_stream({MODULE: 1, MANIFESTRESOURCE: m}, MODULE_ROW + _manifest_rows([4 * i for i in range(m)]))
    return pe32(metadata([(b"#~", t), (b"#Strings", STRINGS)]), resources=res)


def unreadable_then_raw_resource() -> bytes:
    """Two ManifestResource rows: the first declares a size larger than the file, the second is a 4-byte resource."""
    res = struct.pack("<I", 0xFFFFFFF0) + struct.pack("<I", 4) + b"DATA"
    t = tables_stream({MODULE: 1, MANIFESTRESOURCE: 2}, MODULE_ROW + _manifest_rows([0, 4]))
    return pe32(metadata([(b"#~", t), (b"#Strings", STRINGS)]), resources=res)


def _resource_set_header(n: int) -> bytes:
    reader = b"System.Resources.ResourceReader"
    rs = struct.pack("<III", 0xBEEFCACE, 1, len(reader) + 1) + bytes([len(reader)]) + reader
    rs += struct.pack("<III", 2, n, 0)
    rs += b"\0" * (-len(rs) % 8)
    return rs


def _one_resource(rs: bytes) -> bytes:
    res = struct.pack("<I", len(rs)) + rs
    t = tables_stream({MODULE: 1, MANIFESTRESOURCE: 1}, MODULE_ROW + _manifest_rows([0]))
    return pe32(metadata([(b"#~", t), (b"#Strings", STRINGS)]), resources=res)


def resource_set_count(n: int) -> bytes:
    """One ResourceSet that declares `n` entries and holds none."""
    return _one_resource(_resource_set_header(n) + struct.pack("<I", 0))


def resource_set(names: List[str], values: List[bytes]) -> bytes:
    """A well-formed ResourceSet with ByteArray values."""
    n = len(names)
    rs = _resource_set_header(n)
    rs += b"\0\0\0\0" * n                       # name hashes (not checked by dnfile)
    name_sect = b""
    data_sect = b""
    ptrs = []
    for name, value in zip(names, values):
        ptrs.append(len(name_sect))
        enc = name.encode("utf-16-le")
        name_sect += compressed(len(enc)) + enc + struct.pack("<I", len(data_sect))
        data_sect += bytes([0x20]) + struct.pack("<I", len(value)) + value
    rs += b"".join(struct.pack("<I", p) for p in ptrs)
    rs += struct.pack("<I", len(rs) + 4 + len(name_sect))
    return _one_resource(rs + name_sect + data_sect)


def resource_set_shared(n: int, size: int, mode: str = "name") -> bytes:
    """
    One ResourceSet with `n` entries that all share one name (mode "name",
    a UTF-16 name of `size` bytes) or one ByteArray value of `size` bytes
    (mode "value").
    """
    rs = _resource_set_header(n)
    rs += b"\0\0\0\0" * n                       # name hashes
    rs += b"\0\0\0\0" * n                       # name offsets: all 0
    if mode == "name":
        names = compressed(size) + ("A" * (size // 2)).encode("utf-16-le") + struct.pack("<I", 0)
        rs += struct.pack("<I", len(rs) + 4 + len(names)) + names + bytes([0])
    else:
        names = compressed(2) + b"a\0" + struct.pack("<I", 0)
        rs += struct.pack("<I", len(rs) + 4 + len(names)) + names
        rs += bytes([0x20]) + struct.pack("<I", size) + b"C" * size
    return _one_resource(rs)


def resource_set_decimals(parts: List[Tuple[int, int]]) -> bytes:
    """One ResourceSet with a Decimal per (96-bit integer, flags) pair, named "0", "1", ..."""
    rs = _resource_set_header(len(parts))
    rs += b"\0\0\0\0" * len(parts)              # name hashes
    name_sect = b""
    data_sect = b""
    ptrs = []
    for i, (number, flags) in enumerate(parts):
        ptrs.append(len(name_sect))
        enc = str(i).encode("utf-16-le")
        name_sect += compressed(len(enc)) + enc + struct.pack("<I", len(data_sect))
        data_sect += bytes([0x0E]) + number.to_bytes(12, "little") + struct.pack("<I", flags)
    rs += b"".join(struct.pack("<I", p) for p in ptrs)
    rs += struct.pack("<I", len(rs) + 4 + len(name_sect))
    return _one_resource(rs + name_sect + data_sect)


def many_decimals(n: int, flags: int) -> bytes:
    """One ResourceSet with `n` Decimals at different offsets, all with the same flags."""
    return resource_set_decimals([(i, flags) for i in range(n)])


def resource_set_overlapping_names(n: int, size: int) -> bytes:
    """
    One ResourceSet with `n` entries whose names start at offsets 0, 4, 8, ...
    of a `size`-byte name section; every offset reads a four-byte length that
    covers most of the section.
    """
    rs = _resource_set_header(n)
    rs += b"\0\0\0\0" * n                                     # name hashes
    rs += b"".join(struct.pack("<I", 4 * i) for i in range(n))   # name offsets
    names = compressed(size) * (size // 4)
    rs += struct.pack("<I", len(rs) + 4 + len(names)) + names
    return _one_resource(rs)


def user_strings(n: int) -> bytes:
    """A #US heap of `n` eight-character strings."""
    us = b"\0" + (b"\x11" + "abcdefgh".encode("utf-16-le") + b"\0") * n
    t = tables_stream({MODULE: 1}, MODULE_ROW)
    return pe32(metadata([(b"#~", t), (b"#Strings", STRINGS), (b"#US", us)]))


def damaged_stream_header(region: int) -> bytes:
    """
    A valid assembly whose second stream header is overwritten, followed by
    `region` bytes of metadata padding that contain no stream name.
    """
    t = tables_stream({MODULE: 1}, MODULE_ROW)
    md = bytearray(metadata([(b"#~", t), (b"#Strings", STRINGS)], tail=b"\x01" * region))
    second_header = 16 + 12 + 4 + 12
    md[second_header:second_header + 20] = b"\xff" * 20
    return pe32(bytes(md))


def minimal_many_streams() -> bytes:
    """minimal() with NumberOfStreams set to 0xFFFF; only two headers exist."""
    data = bytearray(minimal())
    root = data.find(b"BSJB")
    struct.pack_into("<H", data, root + 16 + 12 + 2, 0xFFFF)
    return bytes(data)
