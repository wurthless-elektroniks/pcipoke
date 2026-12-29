#!/usr/bin/env python3
"""Tables of a run of device-tests/rage128_2d_time.py.

    python3 tools/rage128_2d_time_report.py results/RUN
"""
import collections
import json
import os
import sys


def plain(v):
    if isinstance(v, dict):
        return v["value"] if set(v) == {"value", "hex"} else {k: plain(x) for k, x in v.items()}
    return [plain(x) for x in v] if isinstance(v, list) else v


def table(head, rows):
    rows = [[str(c) for c in r] for r in [head, *rows]]
    width = [max(len(r[i]) for r in rows) for i in range(len(head))]
    lines = ["| " + " | ".join(c.ljust(w) for c, w in zip(r, width)) + " |" for r in rows]
    return "\n".join([lines[0], "|" + "|".join("-" * (w + 2) for w in width) + "|", *lines[1:]])


def main():
    got = collections.defaultdict(dict)
    with open(os.path.join(sys.argv[1], "results.jsonl")) as f:
        for r in map(json.loads, f):
            if r["test"].startswith("r128_2dt_"):
                got[r["test"][9:], str(r["case"])][r["what"]] = plain(r["value"])
    for test in dict.fromkeys(k for k, _ in got):
        cases = {c: v for (k, c), v in got.items() if k == test and "time" in v}
        print(f"\n{test}\n")
        if test in ("big", "bus"):
            print(table(["case", "us", "Mpixels/s", "MB/s", "pixels a clock"], [[c, f"{v['time']['us']:.1f}"] + [f"{v['time'][k]:.{n}f}" if k in v["time"] else "" for k, n in (("Mpixels/s", 0), ("MB/s", 0), ("pixels a clock", 2))]
                                                                               for c, v in cases.items()]))
        else:
            print(table(["case", "clocks each", "+/-", "us each", "pixels"], [[c, f"{v['time']['clocks each']:.0f}", f"{v['time']['give or take, clocks']:.0f}", f"{v['time']['us each']:.2f}", v.get("pixels", "")] for c, v in cases.items()]))


if __name__ == "__main__":
    main()
