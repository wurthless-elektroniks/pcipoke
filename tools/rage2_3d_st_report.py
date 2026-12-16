#!/usr/bin/env python3
"""Tables from a device-tests/rage2_3d_st.py run.

    tools/rage2_3d_st_report.py RESULTS_DIR [--json]

  isolate   per mode (shade, tex) and lead pattern: for each S/T register set alone (or none), what
            every S/T register moved by (after - before, raw, wrapped to 32 bits); a blank is no change.
            The lead steps each pattern takes are in the column header line.
  overflow  per case and row: each pixel's channels (ARGB1555: red, green, blue as 0..31) along the span,
            and the Z buffer's values where the Z buffer was on.

--json prints the analysis as JSON.
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from rage2_fields_report import plain, table  # noqa: E402

ST = ("S_X_INC2", "S_Y_INC2", "S_XY_INC2", "S_XINC_START", "S_Y_INC", "S_START",
      "T_X_INC2", "T_Y_INC2", "T_XY_INC2", "T_XINC_START", "T_Y_INC", "T_START")
SHORT = {n: n.replace("_INC2", "2").replace("XINC_START", "XI").replace("_Y_INC", "_YI").replace("_START", "")
         for n in ST}


def load(results):
    out = {}
    with open(os.path.join(results, "results.jsonl")) as f:
        for line in f:
            r = json.loads(line)
            out.setdefault((r["test"], r.get("case")), {})[r["what"]] = {k: plain(v) for k, v in r.items()}
    return out


def s32(v):
    v &= 0xFFFFFFFF
    return v - (1 << 32) if v >> 31 else v


def isolate(data):
    out = {}
    for (test, case), recs in data.items():
        if test != "rage2_st_isolate" or "after" not in recs or "before" not in recs:
            continue
        mode, reg, pattern = case.split(":")
        b, a = recs["before"]["value"], recs["after"]["value"]
        out[case] = {"mode": mode, "set": reg, "pattern": pattern,
                     "before_set": b.get(reg) if reg != "none" else None,
                     "delta": {n: s32(a[n] - b[n]) for n in ST},
                     "lead_steps": abs(((a["DST_X"] ^ 0x1000) - 0x1000) - recs["setup"]["value"]["lead_x"]),
                     "colour_moved": [n for n in ("RED_START", "GREEN_START", "BLUE_START", "ALPHA_START",
                                                  "Z_START") if a[n] != b[n]],
                     "pixels": recs.get("drawn", {}).get("value", {}).get("pixels"),
                     "stuck": recs["after"].get("stuck")}
    return out


def overflow(data):
    out = {}
    for (test, case), recs in data.items():
        if test != "rage2_3d_overflow" or "pixels" not in recs:
            continue
        s = recs["setup"]["value"]
        lo, hi = s["lead_x"], s["trail_x"]
        rows = {}
        for y, px in recs["pixels"]["value"].items():
            rows[y] = [((v >> 10) & 31, (v >> 5) & 31, v & 31) for v in px[lo:hi]]
        z = {y: v[lo:hi] for y, v in recs["z"]["value"].items()} if "z" in recs else None
        out[case] = {"interp": s["interp"], "span": [lo, hi], "rgb": rows, "z": z,
                     "after": {k: v for k, v in recs["after"]["value"].items() if k.endswith("START")}}
    return out


def analyse(results):
    data = load(results)
    return {"isolate": isolate(data), "overflow": overflow(data)}


def _h(v):
    return "" if v == 0 else (f"{v:#x}" if v > 0 else f"-{-v:#x}")


def report(a):
    out = []
    iso = a["isolate"]
    if iso:
        for mode in ("shade", "tex"):
            for pattern in ("vert3", "right1", "half3", "left3", "two1", "init1"):
                cases = [c for c in iso.values() if c["mode"] == mode and c["pattern"] == pattern]
                if not cases:
                    continue
                steps = cases[0]["lead_steps"]
                out.append(f"### {mode}, {pattern} (lead steps {steps}): change in each S/T register\n")
                order = {r: i for i, r in enumerate(("none",) + ST)}
                rows = [[SHORT.get(c["set"], c["set"])] + [_h(c["delta"][n]) for n in ST]
                        + [",".join(x.replace("_START", "") for x in c["colour_moved"]) or "",
                           f"{c['stuck']:#x}" if c["stuck"] else ""]
                        for c in sorted(cases, key=lambda c: order[c["set"]])]
                out.append(table(["set"] + [SHORT[n] for n in ST] + ["colours moved", "stuck"], rows))
                out.append("")
    ov = a["overflow"]
    if ov:
        out.append("## Overflow cases (per row: span pixels as r/g/b 0..31; Z buffer values)\n")
        for case, d in ov.items():
            out.append(f"### {case}: {', '.join(f'{k} {v:#x}' for k, v in d['interp'].items())}\n")
            for y, px in d["rgb"].items():
                out.append(f"row {y} rgb: " + " ".join(f"{r}/{g}/{b}" for r, g, b in px))
                if d["z"]:
                    out.append(f"row {y} z:   " + " ".join(f"{v:#06x}" for v in d["z"][y]))
            out.append("")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("results")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    a = analyse(args.results)
    if args.json:
        json.dump(a, sys.stdout, indent=1, default=str)
        print()
    else:
        print(report(a))


if __name__ == "__main__":
    main()
