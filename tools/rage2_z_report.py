#!/usr/bin/env python3
"""Tables from a device-tests/rage2_z.py run.

    tools/rage2_z_report.py RESULTS_DIR [--rows CASE ...] [--json]

Every pixel the trapezoid drew (colour not 0) has a Z value. Models, with s = +1 when DST_CNTL bit 0
(DST_X_DIR) is set and -1 when not, and the S.16.12 sum taken in its 29-bit field:

  plane          Z_START + row Z_Y_INC + (x - lead X) s Z_X_INC, integer part truncated (86Box); lead X is
                 DST_Y_X's X, so a lead step counts as s Z_X_INC
  plane, round   the same rounded to the nearest integer
  no lead steps  Z_START + row Z_Y_INC + (x - the row's first pixel) s Z_X_INC: Z ignores the lead's steps

summary  per case: pixels drawn and how many each model gives exactly
rows     (--rows CASE or all) per row: first and last pixel, and card minus the plane per pixel
"""
import argparse
import json
import os
import re
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from rage2_fields_report import table  # noqa: E402
from rage2_dither_report import load  # noqa: E402


def sx29(v):
    v &= 0x1FFFFFFF
    return v - (1 << 29) if v & (1 << 28) else v


def depth(v, rnd=False):
    v = sx29(v) + (0x800 if rnd else 0)
    i = v >> 12
    return 0 if i < 0 else min(i, 0xFFFF)


def words(results, test, case, name):
    path = os.path.join(results, "files", re.sub(r"[^A-Za-z0-9._-]", "_", f"{test}_{case}_{name}.zlib"))
    if not os.path.exists(path):
        return None
    data = zlib.decompress(open(path, "rb").read())
    return struct.unpack(f"<{len(data) // 2}H", data)


def analyse_case(results, case, recs):
    s = recs["setup"]["value"]
    colour, zbuf = words(results, "rage2_z_plane", case, "colour"), words(results, "rage2_z_plane", case, "z")
    out = {"mode": s["mode"], "pattern": s["pattern"], "zset": s["zset"]}
    if "after" in recs and recs["after"].get("stuck") is not None:
        out["stuck"] = True
    if colour is None or zbuf is None:
        return out
    pitch, y0 = s["pitch"], s["y"]
    z = {k: v for k, v in s["z"].items()}
    sgn = 1 if s["dst_cntl"] & 1 else -1
    counts = dict(drawn=0, plane=0, plane_round=0, no_lead_steps=0)
    rows = []
    for r in range(s["rows"] + 2):
        y = y0 + r
        xs = [x for x in range(pitch) if colour[y * pitch + x]]
        if not xs:
            continue
        first = min(xs)
        diffs = []
        for x in xs:
            got = zbuf[y * pitch + x]
            base = z["Z_START"] + r * sx29(z["Z_Y_INC"])
            plane = base + (x - s["lead_x"]) * sgn * sx29(z["Z_X_INC"])
            nols = base + (x - first) * sgn * sx29(z["Z_X_INC"])
            counts["drawn"] += 1
            counts["plane"] += got == depth(plane)
            counts["plane_round"] += got == depth(plane, True)
            counts["no_lead_steps"] += got == depth(nols)
            diffs.append(got - depth(plane))
        rows.append({"row": r, "first": first, "last": max(xs), "diff": diffs})
    out.update(counts, rows=rows)
    return out


def analyse(results):
    data = load(results)
    return {case: analyse_case(results, case, recs) for (test, case), recs in sorted(data.items(), key=lambda kv: str(kv[0]))
            if test == "rage2_z_plane" and "setup" in recs}


def report(a, rows=()):
    out = ["## Z written against the plane (pixels drawn; exact per model)\n"]
    body = []
    for case, d in a.items():
        if "drawn" not in d:
            body.append([case, "STUCK" if d.get("stuck") else "no data", "", "", ""])
            continue
        body.append([case, str(d["drawn"]), str(d["plane"]), str(d["plane_round"]), str(d["no_lead_steps"])])
    out.append(table(["case", "drawn", "plane (trunc)", "plane (round)", "no lead steps"], body))
    tot = {k: sum(d.get(k, 0) for d in a.values()) for k in ("drawn", "plane", "plane_round", "no_lead_steps")}
    out.append(f"\nAll cases: {tot['drawn']} drawn; plane {tot['plane']}, rounded {tot['plane_round']}, "
               f"no lead steps {tot['no_lead_steps']}")
    for mode in sorted({d["mode"] for d in a.values()}):
        sub = [d for d in a.values() if d["mode"] == mode and "drawn" in d]
        out.append(f"  {mode}: {sum(d['drawn'] for d in sub)} drawn, plane {sum(d['plane'] for d in sub)}")
    for case, d in a.items():
        if "rows" not in d or not (rows == ("all",) or case in rows):
            continue
        out.append(f"\n### {case}")
        for r in d["rows"]:
            text = "".join("." if e == 0 else (str(e) if 0 < e < 10 else ("-" if e < 0 else "+")) for e in r["diff"])
            out.append(f"  row {r['row']}  x {r['first']:2d}..{r['last']:2d}  {text}")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("results")
    ap.add_argument("--rows", nargs="*", default=())
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    a = analyse(args.results)
    if args.json:
        json.dump(a, sys.stdout, indent=1)
        print()
    else:
        print(report(a, tuple(args.rows)))


if __name__ == "__main__":
    main()
