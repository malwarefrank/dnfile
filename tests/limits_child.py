"""
Parse one synthetic input under a memory limit, for test_resource_limits.py.

usage: limits_child.py <memory limit> <builder> <json args> [action]
"""

import os
import sys
import json
import time
import logging
import resource

limit = int(sys.argv[1])
resource.setrlimit(resource.RLIMIT_AS, (limit, limit))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import synthetic  # noqa: E402

import dnfile  # noqa: E402


class _Collect(logging.Handler):
    def __init__(self):
        super().__init__(logging.WARNING)
        self.count = 0
        self.messages = []

    def emit(self, record):
        self.count += 1
        if len(self.messages) < 50:
            self.messages.append(record.getMessage()[:300])


def summarize(dn, action):
    out = {"tables": {}, "declared": {}, "list_entries": 0, "resources": -1, "entries": 0, "streams": -1}
    net = dn.net
    if net is None:
        return out
    if net.metadata is not None:
        out["streams"] = len(net.metadata.streams_list)
    if net.mdtables is not None:
        for t in net.mdtables.tables_list:
            out["tables"][t.name] = len(t.rows)
            out["declared"][t.name] = t.num_rows
        for t, cols in ((net.mdtables.TypeDef, ("FieldList", "MethodList")), (net.mdtables.MethodDef, ("ParamList",))):
            if t is None:
                continue
            for row in t.rows:
                for col in cols:
                    if row is not None:
                        out["list_entries"] += len(getattr(row, col, None) or [])
    try:
        resources = net.resources
    except AttributeError:
        # dnfile 0.17.0 and earlier: no resources when the metadata failed to parse
        resources = []
    out["resources"] = len(resources)
    for r in resources:
        entries = getattr(r.data, "entries", None)
        if entries is not None:
            out["entries"] += len(entries)
    if action == "walk_user_strings" and net.user_strings is not None:
        heap = net.user_strings
        offset, n = 1, 0
        while offset < heap.sizeof():
            item = heap.get(offset)
            if item is None:
                break
            offset += item.raw_size
            n += 1
        out["user_strings"] = n
    return out


def main():
    builder = getattr(synthetic, sys.argv[2])
    args = json.loads(sys.argv[3])
    action = sys.argv[4] if len(sys.argv) > 4 else ""
    collect = _Collect()
    root = logging.getLogger()
    root.addHandler(collect)
    root.setLevel(logging.WARNING)
    result = {}
    try:
        data = builder(*args)
        result["size"] = len(data)
        start = time.perf_counter()
        dn = dnfile.dnPE(data=data)
        result.update(summarize(dn, action))
        result["elapsed"] = time.perf_counter() - start
        result["pe_warnings"] = [w[:300] for w in dn.get_warnings()[:50]]
    except MemoryError:
        result["error"] = "MemoryError"
    result["warning_count"] = collect.count
    result["warnings"] = collect.messages
    result["maxrss_mb"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
