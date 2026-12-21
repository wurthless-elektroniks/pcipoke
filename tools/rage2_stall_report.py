#!/usr/bin/env python3
"""Tables from a device-tests/rage2_stall.py run.

    tools/rage2_stall_report.py RESULTS_DIR [--json] [--rows CASE]

Per case: whether it stalled (GUI_STAT at the timeout), how many rows it drew and which, the registers
after (an engine reset follows a stall: DST_X/DST_Y/DST_BRES_LNTH/errors as the reset left them). For the
variants and the small trapezoids, also 86Box's edge walk for the same registers: its per-row span
[lead, trail) and the first row where the card's drawn span differs ("crossed" where 86Box's edges have
crossed: 86Box draws nothing there, the card the wrapped span). --rows CASE prints that case's rows.
rage2_stall_patience: when the engine went idle (GUI_STAT sampled every "10 ms" by the agent, whose sleeps take 12: scaled to the wall clock; then polled),
and for the calibration cases the time per pixel walked.

--json prints the analysis as JSON.
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from rage2_fields_report import plain, table  # noqa: E402
from rage2_3d_regs_report import edge_step, sx  # noqa: E402


def load(results):
    out = {}
    with open(os.path.join(results, "results.jsonl")) as f:
        for line in f:
            r = json.loads(line)
            out.setdefault((r["test"], r.get("case")), {})[r["what"]] = {k: plain(v) for k, v in r.items()}
    return out


def walk(lead_x, y, trail_x, lead, trail, cntl, rows):
    """86Box's walk: {row: (lead, trail)} for each drawn row, and the edges after."""
    ld = 1 if cntl & 0x1 else -1
    yd = 1 if cntl & 0x2 else -1
    td = 1 if cntl & 0x2000 else -1
    lz, tz = bool(cntl & 0x800), bool(cntl & 0x8000)
    (le, li, lde), (te, ti, tde) = lead, trail
    if lde < 0:
        lead_x, le, _ = edge_step(lead_x, le, 0, lde, ld, lz)
    if tde < 0:
        trail_x, te, _ = edge_step(trail_x, te, 0, tde, td, tz)
    out = {}
    for _ in range(rows):
        out[y] = (lead_x, trail_x)
        lead_x, le, _ = edge_step(lead_x, le, li, lde, ld, lz)
        trail_x, te, _ = edge_step(trail_x, te, ti, tde, td, tz)
        y += yd
    return out, (lead_x, y, le, trail_x, te)


def from_writes(writes):
    """The trapezoid registers as last written in a logged write list ([reg, value] pairs)."""
    last = {}
    for reg, v in writes:
        last[reg] = v
    lnth = last[0x120]
    return dict(lead_x=sx(last[0x134] >> 16, 13), y=sx(last[0x134], 15), trail_x=sx(lnth >> 16, 13),
                lead=[sx(last[0x124], 18), sx(last[0x128], 18), sx(last[0x12C], 18)],
                trail=[sx(last[0x138], 18), sx(last[0x13C], 18), sx(last[0x140], 18)],
                cntl=last[0x130], rows=lnth & 0x7FFF)


def compare(spans, model, width):
    """First row where the card's span differs from 86Box's (inclusive columns, scissor 0..width-1)."""
    rows = sorted(set(map(int, spans)) | set(model))
    for y in rows:
        card = spans.get(str(y))
        if y in model:
            a, b = model[y]
            if a < b:
                want = [max(a, 0), min(b - 1, width - 1)]
            else:
                want = None
        else:
            want = None
        got = card[:2] if card else None
        if got != want:
            return {"row": y, "card": got, "86box": want, "crossed": y in model and model[y][0] >= model[y][1]}
    return None


def analyse(results):
    data = load(results)
    out = {}
    for (test, case), recs in sorted(data.items(), key=lambda kv: str(kv[0])):
        if not test.startswith(("rage2_stall_", "rage2_trap_small")) or "drawn" not in recs:
            continue
        d = recs["drawn"]["value"]
        regs = recs.get("registers after", {}).get("value", {})
        e = {"stuck": recs["drawn"].get("stuck"), "rows": d["rows"], "first_row": d["first_row"],
             "last_row": d["last_row"], "after": regs, "spans": d["spans"]}
        setup = recs["setup"]["value"]
        geo = None
        if test == "rage2_stall_variant":
            geo, width = from_writes(setup["writes"]), 640
        elif test == "rage2_trap_small":
            geo, width = dict(dict(trail=[-1, 0, -2]), **setup, y=2), 64  # trail vertical (rage2_stall.py)
        if geo:
            model, end = walk(geo["lead_x"], geo["y"], geo["trail_x"], geo["lead"], geo["trail"], geo["cntl"],
                              geo["rows"])
            e["86box_end"] = {"DST_X": end[0], "DST_Y": end[1], "DST_BRES_ERR": end[2], "TRAIL_X": end[3]}
            e["first_difference"] = compare(d["spans"], model, width)
            e["86box_crossed_rows"] = [y for y, (a, b) in model.items() if a >= b]
        out[f"{test} {case}"] = e
    return out


PIXELS_PER_ROW = {"wrap": 8191, "wide": 4095, "narrow": 32}


def patience(results):
    """rage2_stall_patience: when GUI_STAT went idle, and the implied time per pixel for the calibrations."""
    data = load(results)
    out = {}
    for (test, case), recs in sorted(data.items(), key=lambda kv: str(kv[0])):
        if test != "rage2_stall_patience" or "idle" not in recs:
            continue
        idle = recs["idle"]["value"]
        series = recs["GUI_STAT series (ms, value at change)"]["value"]
        ms = idle["within_6s_ms"]
        if ms is not None and idle["after_6s_s"] is None and idle["wall_s"] > 6:
            ms *= idle["wall_s"] / 6            # the agent's 10 ms sleeps take about 12
        if ms is None and idle["after_6s_s"] is not None:
            ms = 6000 + idle["after_6s_s"] * 1000
        small = recs["setup"]["value"].get("small")
        rate = None
        if small and ms:
            kind = case.split("_")[0]
            rate = ms * 1e6 / (PIXELS_PER_ROW[kind] * small["rows"])          # ns per pixel
        out[case] = {"idle_ms": ms, "gave_up": recs["idle"].get("gave_up"), "ns_per_pixel": rate,
                     "series": series[:12], "changes": len(series)}
    return out


def report(a, rows_for=None, pat=None):
    out = []
    if pat:
        out.append(table(["case", "idle after (ms)", "ns a pixel", "gave up", "GUI_STAT changes (ms: value)"],
                         [[c, f"{d['idle_ms']:.0f}" if d["idle_ms"] is not None else "-",
                           f"{d['ns_per_pixel']:.1f}" if d["ns_per_pixel"] else "", "yes" if d["gave_up"] else "",
                           " ".join(f"{ms}:{v:#x}" for ms, v in d["series"]) + (" ..." if d["changes"] > 12 else "")]
                          for c, d in pat.items()]))
        out.append("")
    out += [table(["test case", "stalled (GUI_STAT)", "rows drawn", "first..last",
                  "DST_X, DST_Y after", "DST_BRES_LNTH", "86Box end X, Y", "first row unlike 86Box"],
                 [[n, f"{e['stuck']:#x}" if e["stuck"] else "no", e["rows"],
                   f"{e['first_row']}..{e['last_row']}" if e["rows"] else "",
                   f"{sx(e['after'].get('DST_X', 0), 13)}, {sx(e['after'].get('DST_Y', 0), 15)}",
                   f"{e['after'].get('DST_BRES_LNTH', 0):#x}",
                   f"{e['86box_end']['DST_X']}, {e['86box_end']['DST_Y']}" if "86box_end" in e else "",
                   ("same" if e.get("first_difference") is None else
                    "row {row}: card {card}, 86Box {86box}{c}".format(
                        c=" (crossed)" if e["first_difference"]["crossed"] else "", **e["first_difference"]))
                   if "86box_end" in e else ""] for n, e in a.items()])]
    if rows_for:
        for n, e in a.items():
            if n.endswith(" " + rows_for):
                out.append(f"\n{n}: row: first..last (count)")
                out += [f"  {y}: {s[0]}..{s[1]} ({s[2]})" for y, s in sorted(e["spans"].items(), key=lambda kv: int(kv[0]))]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("results")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--rows")
    args = ap.parse_args()
    a = analyse(args.results)
    pat = patience(args.results)
    if args.json:
        json.dump({"cases": a, "patience": pat}, sys.stdout, indent=1, default=str)
        print()
    else:
        print(report(a, args.rows, pat))


if __name__ == "__main__":
    main()
