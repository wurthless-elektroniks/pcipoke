#!/usr/bin/env python3
"""Tables from a device-tests/rage2_fields.py run, with the coordinate and scissor width models that fit.

    tools/rage2_fields_report.py RESULTS_DIR [--json]

RESULTS_DIR is a pcipoke results directory holding results.jsonl. Sections, as far as the run has them:

  readback   per register written: what it reads back after all ones, 0xAAAAAAAA and 0x55555555,
             and which other registers changed with it (aliases)
  flags      GUI_STAT at each position against the 100..199 scissor, and its difference from
             "inside": the scissor flag bits, if they follow DST without a draw
  compare    for each sweep, the (DST width, scissor width) models whose comparisons reproduce every
             GUI_STAT flag in the grid; a model is bits and s(igned) or u(nsigned), applied to the
             value as written (the packed registers' 16-bit halves, the single registers' 32 bits)
  scissors   pixels drawn by each engine per scissor case, beside what each scissor model predicts,
             and the models that match all of an engine's horizontal or vertical cases
  coords     what each coordinate case drew (runs per row), per engine; trail_x the same

--json prints the analysis as JSON instead (used by harness-tests/rage2_fields_test.py).
"""
import argparse
import json
import os
import re
import sys

MODELS = [(b, s) for b in (12, 13, 14, 15, 16) for s in (True, False)]
SCISSOR_MODELS = [(13, True), (14, True), (15, True), (16, False)]


def plain(v):
    """results.jsonl's logged values back to Python ones ({"value", "hex"} to int)."""
    if isinstance(v, dict):
        if set(v) == {"value", "hex"}:
            return v["value"]
        return {k: plain(x) for k, x in v.items()}
    if isinstance(v, list):
        return [plain(x) for x in v]
    return v


def load(results):
    out = {}
    with open(os.path.join(results, "results.jsonl")) as f:
        for line in f:
            r = json.loads(line)
            rec = {k: plain(v) for k, v in r.items()}
            out.setdefault((r["test"], r.get("case")), {})[r["what"]] = rec
    return out


def field(v, bits, signed):
    v &= (1 << bits) - 1
    return v - (1 << bits) if signed and v >> (bits - 1) else v


def mname(m):
    return "none" if m is None else f"{m[0]}{'s' if m[1] else 'u'}"


def table(headers, rows):
    """A markdown table padded to line up as plain text."""
    rows = [[str(c) for c in r] for r in rows]
    widths = [max(len(h), *(len(r[i]) for r in rows)) if rows else len(h) for i, h in enumerate(headers)]
    line = lambda cells: "| " + " | ".join(c.ljust(w) for c, w in zip(cells, widths)) + " |"  # noqa: E731
    return "\n".join([line(headers), "|" + "|".join("-" * (w + 2) for w in widths) + "|"] + [line(r) for r in rows])


# ---------------------------------------------------------------- readback

def readback(data):
    out = {}
    for (test, case), recs in sorted(data.items(), key=lambda kv: str(kv[0])):
        if test != "rage2_field_readback":
            continue
        zeroed = recs.get("after zeroed", {}).get("value")
        if zeroed is None:
            continue
        reads, changed = {}, set()
        for what, rec in recs.items():
            if what.startswith("after 0x"):
                snap = rec["value"]
                reads[what[6:]] = snap.get(case)
                changed |= {n for n, v in snap.items() if n not in (case, "GUI_STAT") and v != zeroed.get(n)}
        out[case] = {"reads": reads, "also_changed": sorted(changed), "zeroed": zeroed.get(case)}
    return out


# ---------------------------------------------------------------- flags

def flags(data):
    recs = data.get(("rage2_gui_stat_flags", None)) or data.get(("rage2_gui_stat_flags", "")) or {}
    positions = {what[len("no draw: "):]: rec for what, rec in recs.items() if what.startswith("no draw: ")}
    drawn = {what[len("after a 1x1 fill: "):]: rec for what, rec in recs.items()
             if what.startswith("after a 1x1 fill: ")}
    if "inside" not in positions:
        return None
    inside = positions["inside"]["value"]
    diff = {n: r["value"] ^ inside for n, r in positions.items()}
    bits = {side: diff.get(pos, 0) for side, pos in (("left", "left_by_1"), ("right", "right_by_1"),
                                                      ("top", "above_by_1"), ("bottom", "below_by_1"))}
    follows = all(bits.values()) and len(set(bits.values())) == 4
    d_in = drawn.get("inside", {}).get("value")
    drawn_diff = {n: r["value"] ^ d_in for n, r in drawn.items()} if d_in is not None else {}
    return {"inside": inside, "positions": {n: r["value"] for n, r in positions.items()}, "diff": diff,
            "bits": bits, "follow_dst": follows, "words": {n: r.get("words") for n, r in positions.items()},
            "bytes": {n: r.get("bytes") for n, r in positions.items()},
            "after_fill": {n: r["value"] for n, r in drawn.items()}, "after_fill_diff": drawn_diff}


# ---------------------------------------------------------------- comparator sweep

# sweep: (axis, which scissor varies, the fixed opposite scissor as written)
SWEEP_AXES = {"x_right": ("x", "right", 0), "x_left": ("x", "left", 0x0FFF), "y_bottom": ("y", "bottom", 0),
              "y_top": ("y", "top", 0x3FFF), "x_right_single": ("x", "right", 0),
              "x_left_single": ("x", "left", 0x0FFF), "y_bottom_single": ("y", "bottom", 0),
              "y_top_single": ("y", "top", 0x3FFF), "x_right_alias": ("x", "right", 0),
              "x_right_xy": ("x", "right", 0)}


def compare(data, flagbits):
    if not flagbits or not all(flagbits.values()):
        return None
    lo_name = {"x": "left", "y": "top"}
    hi_name = {"x": "right", "y": "bottom"}
    out = {}
    for (test, case), recs in data.items():
        if test != "rage2_scissor_compare" or "gui_stat" not in recs:
            continue
        rec = recs["gui_stat"]
        grid, values = rec["value"], rec["values"]
        axis, varied, fixed = SWEEP_AXES[case]
        lo_bit, hi_bit = flagbits[lo_name[axis]], flagbits[hi_name[axis]]
        fits = []
        for dm in MODELS:
            dvals = [field(v, *dm) for v in values]
            for sm in MODELS:
                svals = [field(s, *sm) for s in values]
                fixed_v = field(fixed, *sm)
                bad = 0
                for i, d in enumerate(dvals):
                    for j, s in enumerate(svals):
                        lo, hi = (s, fixed_v) if varied in ("left", "top") else (fixed_v, s)
                        want = (lo_bit if d < lo else 0) | (hi_bit if d > hi else 0)
                        bad += (grid[i][j] & (lo_bit | hi_bit)) != want
                fits.append((bad, mname(dm), mname(sm)))
        fits.sort()
        best = fits[0][0]
        out[case] = {"cells": len(values) ** 2, "best_mismatches": best,
                     "best": [(d, s) for b, d, s in fits if b == best],
                     "86box": next(b for b, d, s in fits if (d, s) == ("13s", "14s" if axis == "x" else "15s"))}
    return out


# ---------------------------------------------------------------- scissor draws

def _case_sc(case):
    """(left, right, top, bottom) as written, for a rage2_fields.py SCISSORS case name."""
    left, right, top, bottom = 0, 15, 0, 15
    if case == "touchmaster":
        return 0x3FFF, 0x1FFF, top, bottom
    m = re.fullmatch(r"(right|left|top|bottom)_([0-9a-f]{4})", case)
    if m:
        v = int(m.group(2), 16)
        left, right, top, bottom = {"right": (left, v, top, bottom), "left": (v, right, top, bottom),
                                    "top": (left, right, v, bottom), "bottom": (left, right, top, v)}[m.group(1)]
    return left, right, top, bottom


def predict(case, model):
    """Pixels a 16 x 16 rectangle at (0, 0) draws under the scissor model (None = not scissored)."""
    if model is None:
        return 256
    left, right, top, bottom = (field(v, *model) for v in _case_sc(case))
    vertical = case.startswith(("top", "bottom"))
    if vertical:
        left, right = 0, 15
    else:
        top, bottom = 0, 15
    cols = sum(1 for x in range(16) if left <= x <= right)
    rows = sum(1 for y in range(16) if top <= y <= bottom)
    return cols * rows


def scissors(data):
    engines = ("2d", "3d", "scaler")
    cases, counts = [], {}
    for (test, case), recs in data.items():
        m = re.fullmatch(r"rage2_scissor_(2d|3d|scaler)", test)
        if not m or "drawn" not in recs:
            continue
        counts[(m.group(1), case)] = recs["drawn"]["value"]["pixels"]
        if case not in cases:
            cases.append(case)
    if not cases:
        return None
    models = SCISSOR_MODELS + [None]
    matches = {}
    for e in engines:
        for axis, sel in (("horizontal", lambda c: not c.startswith(("top", "bottom"))),
                          ("vertical", lambda c: c.startswith(("top", "bottom")) or c == "control")):
            mine = [c for c in cases if sel(c) and (e, c) in counts]
            if mine:
                matches[f"{e} {axis}"] = [mname(md) for md in models
                                          if all(predict(c, md) == counts[(e, c)] for c in mine)]
    rows = [[c] + [counts.get((e, c), "") for e in engines] + [predict(c, md) for md in models] for c in cases]
    return {"cases": cases, "counts": {f"{e} {c}": n for (e, c), n in counts.items()}, "matches": matches,
            "table": rows, "headers": ["case"] + list(engines) + [mname(md) for md in models]}


# ---------------------------------------------------------------- coordinates, trail X

def drawings(data, pattern):
    out = {}
    for (test, case), recs in sorted(data.items(), key=lambda kv: str(kv[0])):
        if not re.fullmatch(pattern, test) or "drawn" not in recs:
            continue
        drawn = recs["drawn"]["value"]
        after = recs.get("registers after", {}).get("value", {})
        rows = {}
        for r, a, b in drawn["runs"]:
            rows.setdefault(r, []).append(f"{a}-{b}" if a != b else f"{a}")
        out[f"{test} {case}"] = {"pixels": drawn["pixels"], "bbox": drawn["bbox"],
                                 "rows": {str(r): ",".join(v) for r, v in rows.items()},
                                 "dst_after": (after.get("DST_X"), after.get("DST_Y")) if "DST_X" in after
                                 else None,
                                 "stuck": recs["drawn"].get("stuck")}
    return out


def _rows_text(rows, limit=6):
    items = list(rows.items())
    text = "; ".join(f"row {r}: {v}" for r, v in items[:limit])
    return text + (f"; ... {len(items) - limit} more rows" if len(items) > limit else "")


def analyse(results):
    data = load(results)
    fl = flags(data)
    return {"readback": readback(data), "flags": fl, "compare": compare(data, fl and fl["bits"]),
            "scissors": scissors(data), "coords": drawings(data, r"rage2_coord_(2d|3d|scaler)"),
            "trail_x": drawings(data, r"rage2_trail_x")}


def report(a):
    out = []
    if a["readback"]:
        out.append("## Readback (register written: what it reads after each pattern)\n")
        out.append(table(["register", "zeroed", "after 0xffffffff", "after 0xaaaaaaaa", "after 0x55555555",
                          "other registers that changed"],
                         [[n, f"{r['zeroed']:#010x}"] + [f"{v:#010x}" if v is not None else "" for v in r["reads"].values()]
                          + [", ".join(r["also_changed"]) or "-"] for n, r in a["readback"].items()]))
        out.append("\n(DST_BRES_LNTH is written 0xffff7fff/0xaaaa2aaa/0xd5555555: bit 31 set, bit 15 clear.)\n")
    fl = a["flags"]
    if fl:
        out.append("## GUI_STAT against a 100..199 scissor, no draw\n")
        out.append(table(["position", "GUI_STAT", "xor inside", "words", "bytes"],
                         [[n, f"{v:#010x}", f"{fl['diff'][n]:#010x}",
                           " ".join(f"{w:#06x}" for w in fl["words"][n] or []),
                           " ".join(f"{b:#04x}" for b in fl["bytes"][n] or [])] for n, v in fl["positions"].items()]))
        out.append("\nflag bits: " + ", ".join(f"{k} {v:#x}" for k, v in fl["bits"].items())
                   + ("" if fl["follow_dst"] else "  -> the flags do NOT follow DST without a draw (sweep not fitted)"))
        if fl["after_fill"]:
            out.append("after a 1x1 fill (xor inside): " + ", ".join(f"{n} {v:#x}" for n, v in fl["after_fill_diff"].items()))
        out.append("")
    if a["compare"]:
        out.append("## Comparator sweep: models reproducing every flag (DST model, scissor model)\n")
        out.append(table(["sweep", "cells", "fewest wrong", "models with that many", "86Box (13s, 14s/15s) wrong"],
                         [[n, c["cells"], c["best_mismatches"], " ".join(f"{d}/{s}" for d, s in c["best"][:8])
                           + (" ..." if len(c["best"]) > 8 else ""), c["86box"]] for n, c in sorted(a["compare"].items())]))
        out.append("")
    sc = a["scissors"]
    if sc:
        out.append("## Scissor cases: pixels drawn of a 16 x 16 at (0, 0), then each model's prediction\n")
        out.append(table(sc["headers"], sc["table"]))
        out.append("\nmodels matching all cases: " + "; ".join(f"{k}: {', '.join(v) or 'none'}" for k, v in sc["matches"].items()))
        out.append("")
    for title, key in (("Coordinate cases", "coords"), ("TRAIL_X cases", "trail_x")):
        if a[key]:
            out.append(f"## {title} (rows relative to the surface, columns 0..63)\n")
            out.append(table(["test case", "pixels", "drawn", "DST_X, DST_Y after", "stuck"],
                             [[n, d["pixels"], _rows_text(d["rows"]) or "nothing",
                               f"{d['dst_after'][0]:#x}, {d['dst_after'][1]:#x}" if d["dst_after"] else "",
                               f"{d['stuck']:#x}" if d["stuck"] else ""] for n, d in a[key].items()]))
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
