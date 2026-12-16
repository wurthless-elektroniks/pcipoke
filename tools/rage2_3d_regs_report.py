#!/usr/bin/env python3
"""Tables from a device-tests/rage2_3d_regs.py run.

    tools/rage2_3d_regs_report.py RESULTS_DIR [--json]

  readback  per 3D register and SCALE_3D_FCN pass: what it reads after all ones, 0xAAAAAAAA,
            0x55555555 and 0, whether the patterns agree with one mask, and which other registers
            changed with it (aliases); registers whose readback differs between the passes
  live      per trapezoid case: the edges after it (DST_X, DST_Y, the errors, TRAIL_X) beside 86Box's
            walker; each colour/alpha/Z interpolator's change split into rows x Y_INC plus lead steps x
            X_INC (the rest is what the simple model misses), and S/T beside 86Box's second-order
            walk. Values are taken as raw register integers: colours sign-extended from bit 24, Z from
            bit 28, edge errors from bit 17, everything else from bit 31.

--json prints the analysis as JSON.
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from rage2_fields_report import plain, table  # noqa: E402

COLOURS = ("RED", "GREEN", "BLUE", "ALPHA")
WIDTH = dict({f"{c}_{k}": 25 for c in COLOURS for k in ("START", "X_INC", "Y_INC")},
             Z_START=29, Z_X_INC=29, Z_Y_INC=29, DST_BRES_ERR=18, DST_BRES_INC=18, DST_BRES_DEC=18,
             TRAIL_BRES_ERR=18, TRAIL_BRES_INC=18, TRAIL_BRES_DEC=18)


def sx(v, bits):
    v &= (1 << bits) - 1
    return v - (1 << bits) if v >> (bits - 1) else v


def val(regs, name):
    return sx(regs[name], WIDTH.get(name, 32))


def load(results):
    out = {}
    with open(os.path.join(results, "results.jsonl")) as f:
        for line in f:
            r = json.loads(line)
            out.setdefault((r["test"], r.get("case")), {})[r["what"]] = {k: plain(v) for k, v in r.items()}
    return out


# ---------------------------------------------------------------- readback

def readback(data):
    out = {}
    for (test, case), recs in data.items():
        if test != "rage2_3d_readback":
            continue
        entry = {}
        for label in ("fcn0", "fcn3"):
            zero = recs.get(f"{label} after zeroed")
            if not zero:
                continue
            zero = zero["value"]
            reads, changed = {}, {}
            for what, rec in recs.items():
                if what.startswith(f"{label} after 0x"):
                    snap = rec["value"]
                    reads[what.split()[-1]] = snap[case]
                    for n, v in snap.items():
                        if n not in (case, "GUI_STAT") and v != zero[n]:
                            changed[n] = v
            ones = reads.get("0xffffffff")
            consistent = ones is not None and all((int(p, 16) & ones) == v for p, v in reads.items()
                                                  if p != "0xffffffff")
            entry[label] = {"reads": reads, "mask": ones, "pattern_and_mask": consistent,
                            "also_changed": changed}
        out[case] = entry
    return out


# ---------------------------------------------------------------- 86Box's walk (raw integers)

def edge_step(x, err, inc, dec, d, zneg):
    old, steps = x, 0
    err += inc
    while (err > 0 or (err == 0 and not zneg)) and steps < 8192:
        x += d
        err += dec
        steps += 1
        if dec >= 0 and (err > 0 or (err == 0 and not zneg)):
            break
    return x, err, x - old


def model(setup, before):
    """86Box's trapezoid walk on the registers as read before the start: edges and interpolators after."""
    cntl, rows = setup["cntl"], setup["rows"]
    lead, trail = setup["lead_x"], setup["trail_x"]
    lead_err, lead_inc, lead_dec = setup["lead"]
    trail_err, trail_inc, trail_dec = setup["trail"]
    ld = 1 if cntl & 0x1 else -1
    yd = 1 if cntl & 0x2 else -1
    td = 1 if cntl & 0x2000 else -1
    lz, tz = bool(cntl & 0x800), bool(cntl & 0x8000)
    y = setup["y"]
    p = {n: val(before, n) for n in before if n.startswith(COLOURS + ("Z_",)) or n[:2] in ("S_", "T_")}

    def step_x(k):
        for _ in range(k):
            for c in COLOURS + ("Z",):
                p[f"{c}_START"] += p[f"{c}_X_INC"]
            for c in "ST":
                p[f"{c}_START"] += p[f"{c}_XINC_START"]
                p[f"{c}_XINC_START"] += p[f"{c}_X_INC2"]
                p[f"{c}_Y_INC"] += p[f"{c}_XY_INC2"]

    def step_y():
        for c in COLOURS + ("Z",):
            p[f"{c}_START"] += p[f"{c}_Y_INC"]
        for c in "ST":
            p[f"{c}_START"] += p[f"{c}_Y_INC"]
            p[f"{c}_Y_INC"] += p[f"{c}_Y_INC2"]
            p[f"{c}_XINC_START"] += p[f"{c}_XY_INC2"]

    initial = 0
    if lead_dec < 0:
        lead, lead_err, initial = edge_step(lead, lead_err, 0, lead_dec, ld, lz)
    if trail_dec < 0:
        trail, trail_err, _ = edge_step(trail, trail_err, 0, trail_dec, td, tz)
    step_x(abs(initial))
    lead_steps = abs(initial)
    for _ in range(rows):
        lead, lead_err, s = edge_step(lead, lead_err, lead_inc, lead_dec, ld, lz)
        trail, trail_err, _ = edge_step(trail, trail_err, trail_inc, trail_dec, td, tz)
        step_y()
        step_x(abs(s))
        lead_steps += abs(s)
        y += yd
    return {"DST_X": lead, "DST_Y": y, "DST_BRES_ERR": lead_err, "TRAIL_X": trail, "TRAIL_BRES_ERR": trail_err,
            "lead_steps": lead_steps, "interp": p}


def live(data):
    out = {}
    for (test, case), recs in data.items():
        if test != "rage2_3d_live" or "after" not in recs or "before" not in recs:
            continue
        setup, before, after = recs["setup"]["value"], recs["before"]["value"], recs["after"]["value"]
        m = model(setup, before)
        lead_x = setup["lead_x"]
        dst_x = sx(after["DST_X"], 13)
        steps = abs(dst_x - lead_x)
        edges = {"DST_X": (dst_x, m["DST_X"]), "DST_Y": (sx(after["DST_Y"], 15), m["DST_Y"]),
                 "DST_BRES_ERR": (val(after, "DST_BRES_ERR"), m["DST_BRES_ERR"]),
                 "TRAIL_X": (sx(after["DST_BRES_LNTH"] >> 16, 13), m["TRAIL_X"]),
                 "TRAIL_BRES_ERR": (val(after, "TRAIL_BRES_ERR"), m["TRAIL_BRES_ERR"])}
        interp = {}
        for c in COLOURS + ("Z",):
            n = f"{c}_START"
            b, a = val(before, n), val(after, n)
            xi, yi = val(before, f"{c}_X_INC"), val(before, f"{c}_Y_INC")
            bits = WIDTH[n]
            resid = sx(a - b - setup["rows"] * yi - steps * xi, bits)
            interp[n] = {"before": b, "after": a, "after_raw": after[n], "rows_x_y_inc": setup["rows"] * yi,
                         "steps_x_x_inc": steps * xi, "residual": resid,
                         "86box": sx(m["interp"][n], bits), "86box_raw": m["interp"][n] & ((1 << bits) - 1)}
            for k in ("X_INC", "Y_INC"):
                if after[f"{c}_{k}"] != before[f"{c}_{k}"]:
                    interp[n][f"{k}_changed"] = [before[f"{c}_{k}"], after[f"{c}_{k}"]]
        st = {}
        for c in "ST":
            for k in ("START", "XINC_START", "Y_INC"):
                n = f"{c}_{k}"
                st[n] = {"before": before[n], "after": after[n], "86box": m["interp"][n] & 0xFFFFFFFF}
        drawn = recs.get("drawn", {}).get("value", {})
        out[case] = {"rows": setup["rows"], "lead_steps_measured": steps, "lead_steps_86box": m["lead_steps"],
                     "edges": edges, "interp": interp, "st": st, "pixels": drawn.get("pixels"),
                     "bbox": drawn.get("bbox"), "stuck": recs["after"].get("stuck")}
    return out


def analyse(results):
    data = load(results)
    return {"readback": readback(data), "live": live(data)}


def report(a):
    out = []
    rb = a["readback"]
    if rb:
        out.append("## 3D register readback (fcn3 pass; fcn0 shown only where it differs)\n")
        rows = []
        for n, e in rb.items():
            f3, f0 = e.get("fcn3") or e.get("fcn0"), e.get("fcn0")
            r = [n] + [f"{v:#010x}" for v in f3["reads"].values()] + [
                "yes" if f3["pattern_and_mask"] else "NO",
                ", ".join(f"{k}={v:#x}" for k, v in f3["also_changed"].items()) or "-"]
            if f0 and e.get("fcn3") and f0["reads"] != e["fcn3"]["reads"]:
                r.append("fcn0: " + " ".join(f"{v:#x}" for v in f0["reads"].values()))
            else:
                r.append("")
            rows.append(r)
        out.append(table(["register", "after ones", "after aaaa", "after 5555", "after 0", "one mask",
                          "others changed (after the last write)", "SCALE_3D_FCN 0"], rows))
        out.append("")
    lv = a["live"]
    if lv:
        out.append("## Edges after each trapezoid (card / 86Box)\n")
        out.append(table(["case", "rows", "lead steps", "DST_X", "DST_Y", "DST_BRES_ERR", "TRAIL_X", "TRAIL_BRES_ERR",
                          "pixels", "stuck"],
                         [[c, d["rows"], f"{d['lead_steps_measured']} / {d['lead_steps_86box']}"]
                          + [f"{x} / {y}" + ("" if x == y else " *") for x, y in d["edges"].values()]
                          + [d["pixels"], f"{d['stuck']:#x}" if d["stuck"] else ""] for c, d in sorted(lv.items())]))
        out.append("\n## Interpolators: after - before = rows x Y_INC + lead steps x X_INC + residual\n")
        rows = []
        for c, d in sorted(lv.items()):
            for n, i in d["interp"].items():
                rows.append([c, n, f"{i['before']:#x}", f"{i['after_raw']:#x}", f"{i['rows_x_y_inc']:#x}",
                             f"{i['steps_x_x_inc']:#x}", f"{i['residual']:#x}",
                             f"{i['86box_raw']:#x}" + ("" if i["86box_raw"] == i["after_raw"] else " *"),
                             ", ".join(f"{k} {v[0]:#x}->{v[1]:#x}" for k, v in i.items() if k.endswith("_changed"))])
        out.append(table(["case", "register", "before", "after", "rows x Y_INC", "steps x X_INC", "residual",
                          "86Box after", "increments changed"], rows))
        out.append("\n## S/T (raw; 86Box's second-order walk)\n")
        rows = []
        for c, d in sorted(lv.items()):
            for n, i in d["st"].items():
                rows.append([c, n, f"{i['before']:#x}", f"{i['after']:#x}",
                             f"{i['86box']:#x}" + ("" if i["86box"] == i["after"] else " *")])
        out.append(table(["case", "register", "before", "after", "86Box after"], rows))
        out.append("\n(* = card and 86Box differ)")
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
