#!/usr/bin/env python3
"""Engine clocks a pixel, by mode, from a device-tests/rage2_time.py run.

    tools/rage2_time_report.py RUN [-v]

RUN is a run's directory (its cards side by side) or one card's. A time is the difference between 4 n draws and n
draws, the middle one of three, in clocks of the engine's own clock (from the PLL registers; rage2_clocks.py checked
them against a real clock). -v adds nanoseconds and how far the three apart lie. "late" marks a timing whose draws were
queued after the plug had ended: too long, so not to be used.
"""
import argparse
import glob
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from rage2_clocks_report import clocks  # noqa: E402
from rage2_fields_report import load, table  # noqa: E402

TITLES = {"rage2_time_shade": "Untextured", "rage2_time_tex": "Textured (256 x 256 map)",
          "rage2_time_cut": "Outside the scissor (8,191 pixels a row)", "rage2_time_2d": "2D engine"}


def measure(rec):
    """One case: clocks and ns a draw and the spread of the three, or a word saying why not."""
    t = rec.get("times")
    if not t or t["stuck"] or not t["value"]:
        return "stuck"
    pairs = list(zip(t["value"][::2], t["value"][1::2]))
    if not all(busy for pair in pairs for _, _, busy in pair):
        return "late"
    each = [(b[1] - a[1]) / (b[0] - a[0]) for a, b in pairs]
    mhz = clocks(rec["pll"]["value"])[0]
    s = rec["setup"]["value"]
    pixels = s["rows"] * s["row_pixels"]
    mid = statistics.median(each)
    return dict(rows=s["rows"], pixels=pixels, row_pixels=s["row_pixels"], row=mid * mhz * 1e6 / s["rows"],
                pixel=pixels and mid * mhz * 1e6 / pixels, ns=pixels and mid * 1e9 / pixels,
                spread=(max(each) - min(each)) / mid if mid > 0 else 0,
                drawn=rec["drawn"]["value"]["changed_dwords"] / rec["drawn"]["value"]["of"])


def card(path):
    return {key: measure(rec) for key, rec in load(path).items() if key[0].startswith("rage2_time_")}


def show(m, key, digits=2):
    return m if isinstance(m, str) else "-" if m is None else f"{m[key]:.{digits}f}"


def report(names, cards, verbose=False):
    out = []
    cases = list(dict.fromkeys(k for c in cards for k in c))
    for test, title in TITLES.items():
        rows = []
        for key in (k for k in cases if k[0] == test):
            got = [c.get(key) for c in cards]
            row = [key[1]] + [show(m, "pixel") for m in got]
            if verbose:
                row += [show(m, "ns", 1) for m in got] + [m if isinstance(m, str) else "" if m is None else f"{100 * m['spread']:.1f}%"
                                                          for m in got]
            first = next((m for m in got if isinstance(m, dict)), None)
            rows.append(row + ["" if first is None else "yes" if first["drawn"] else "no"])
        if rows:
            heads = ["mode"] + [f"clocks a pixel, {n}" for n in names]
            if verbose:
                heads += [f"ns, {n}" for n in names] + [f"spread, {n}" for n in names]
            out += [f"## {title}\n", table(heads + ["pixels changed"], rows), ""]
    for n, c in zip(names, cards):
        kinds = {}
        for (test, case), m in c.items():
            if test == "rage2_time_width":
                kind, width = case.rsplit("_", 1)
                kinds.setdefault(kind, {})[int(width)] = m
        if kinds:
            widths = sorted({w for k in kinds.values() for w in k})
            out += [f"## Clocks a row by its width, {n}\n",
                    table(["mode"] + [str(w) for w in widths],
                          [[k] + [show(v.get(w), "row", 1) for w in widths] for k, v in kinds.items()]), ""]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("run")
    ap.add_argument("-v", action="store_true")
    args = ap.parse_args()
    dirs = [args.run] if os.path.exists(os.path.join(args.run, "results.jsonl")) else sorted(
        os.path.dirname(f) for f in glob.glob(os.path.join(args.run, "*", "results.jsonl")))
    if not dirs:
        sys.exit(f"{args.run}: no results")
    print(report([os.path.basename(d.rstrip("/"))[5:9] for d in dirs], [card(d) for d in dirs], args.v))


if __name__ == "__main__":
    main()
