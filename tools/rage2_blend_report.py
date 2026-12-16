#!/usr/bin/env python3
"""Tables from a device-tests/rage2_blend.py run.

    tools/rage2_blend_report.py RESULTS_DIR [--json] [--write-table FILE]

Every pixel is a sample (channel, s, d, alpha, out): s the source colour, d the background read back
before the blend (X in every channel), alpha from the row, out the blended channel.

  backgrounds  cases whose background didn't read back as d = X
  curves       the factor as the card applies it: SRCALPHA/ZERO with s = 255 (red) gives out(alpha), and
               ZERO/INVSRCALPHA at d = 255 gives out(255 - alpha); listed where they differ from the
               plain factor
  terms        single-term cases against candidate products x * f (rounding and alpha-width variants)
  models       every blend case (and fog, with the fog colour or the destination as "d") against:
               the two terms added and clamped (each by the best term formula), the measured single
               terms added (where the same source colour has them), and sum-then-normalise forms
  codes        rage2_blend_codes: per factor code 6 and 7, which meaning (codes 0..5's, or the pixel's own
               colour / one minus it) explains the most samples
  table        the product T(x, f) the card applies to a colour x and a factor f, read off the single-term
               cases (ZERO/INVSRCALPHA gives every pair), and every case checked against
               out = min(255, T(s, Fsrc) + T(d, Fdst)) with factor codes 0..5 as documented, 6 = alpha OR
               the other side's colour, 7 = 255 - (alpha AND the other side's colour), and fog using the
               fog colour (DP_FRGD_CLR) in place of d. --write-table FILE writes T as 256 lines of 256
               two-digit hex values (line x, column f)

--json prints the analysis as JSON.
"""
import argparse
import json
import os
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from rage2_fields_report import table  # noqa: E402
from rage2_dither_report import load  # noqa: E402

TERMS = {
    "(x f + 127) / 255": lambda x, f: (x * f + 127) // 255,
    "x f / 255": lambda x, f: (x * f) // 255,
    "x f >> 8": lambda x, f: (x * f) >> 8,
    "(x f + 128) >> 8": lambda x, f: (x * f + 128) >> 8,
    "x (f + 1) >> 8": lambda x, f: (x * (f + 1)) >> 8,
    "x (f + f>>7) >> 8": lambda x, f: (x * (f + (f >> 7))) >> 8,
    "x (f>>1) >> 7": lambda x, f: (x * (f >> 1)) >> 7,
    "x (f>>1 + 1) >> 7": lambda x, f: (x * ((f >> 1) + 1)) >> 7,
    "x (f>>1 + f>>7) >> 7": lambda x, f: (x * ((f >> 1) + (f >> 7))) >> 7,
}
SUMS = {
    "(s fs + d fd + 127) / 255": lambda v: (v + 127) // 255,
    "(s fs + d fd) / 255": lambda v: v // 255,
    "(s fs + d fd) >> 8": lambda v: v >> 8,
    "(s fs + d fd + 128) >> 8": lambda v: (v + 128) >> 8,
}
MEANINGS = ["zero", "one", "other", "inv other", "alpha", "inv alpha", "own", "inv own"]


def table_of(fn):
    return [[fn(x, f) for f in range(256)] for x in range(256)]


def factor(meaning, own, other, a):
    return {"zero": 0, "one": 255, "other": other, "inv other": 255 - other, "alpha": a, "inv alpha": 255 - a,
            "own": own, "inv own": 255 - own}[meaning]


def code_meaning(code):
    return MEANINGS[code] if code < 6 else None


def raw32(results, test, case, name):
    path = os.path.join(results, "files", f"{test}_{case}_{name}.zlib")
    if not os.path.exists(path):
        return None
    data = zlib.decompress(open(path, "rb").read())
    return struct.unpack(f"<{len(data) // 4}I", data)


def samples(results, test, case, s):
    """[(ch, s, d, a, out)], and the number of background pixels that weren't d = X."""
    bg, bl = raw32(results, test, case, "background"), raw32(results, test, case, "blended")
    if bg is None or bl is None:
        return None, None
    rows, pitch, inc = s["rows"], s["pitch"], s["alpha_y_inc"]
    out, bad = [], 0
    for y in range(rows):
        a = min(255, (y * inc) >> 16)
        for x in range(pitch):
            b, p = bg[y * pitch + x], bl[y * pitch + x]
            bad += (b & 0xFFFFFF) != x * 0x010101
            for ch, sh in enumerate((16, 8, 0)):
                out.append((ch, s["source"][ch], (b >> sh) & 255, a, (p >> sh) & 255))
    return out, bad


def fit(smp, pred):
    return sum(pred(c, s, d, a) == o for c, s, d, a, o in smp)


def code_factor(code, own, other, a):
    if code == 6:
        return a | other
    if code == 7:
        return 255 - (a & other)
    return factor(MEANINGS[code], own, other, a)


def product_table(full):
    """T[(x, f)] from the single-term cases; conflicts counted."""
    single = {"zero_invsrcalpha": lambda s, d, a: (d, 255 - a), "srcalpha_zero": lambda s, d, a: (s, a),
              "zero_other": lambda s, d, a: (d, s), "other_zero": lambda s, d, a: (s, d)}
    t, conflicts = {}, 0
    for case, xf in single.items():
        if case not in full:
            continue
        for c, s, d, a, o in full[case]["samples"]:
            k = xf(s, d, a)
            conflicts += k in t and t[k] != o
            t[k] = o
    return t, conflicts


def table_check(cases, t):
    out = {}
    for (test, case), v in cases.items():
        if not v["samples"]:
            continue
        fc = v["setup"].get("fog_colour", 0)
        n, missing = 0, 0
        for c, s, d, a, o in v["samples"]:
            dd = (fc >> (16 - 8 * c)) & 255 if v["fog"] == 2 else d
            ks, kd = (s, code_factor(v["src"], s, dd, a)), (dd, code_factor(v["dst"], dd, s, a))
            if ks not in t or kd not in t:
                missing += 1
                continue
            n += o == min(255, t[ks] + t[kd])
        out[f"{test.split('_')[-1]}:{case}"] = {"explained": n, "of": len(v["samples"]), "no_table_entry": missing}
    return out


def analyse(results):
    data = load(results)
    cases = {}
    for (test, case), recs in data.items():
        if test in ("rage2_blend_full", "rage2_blend_codes") and "setup" in recs:
            s = recs["setup"]["value"]
            smp, bad = samples(results, test, case, s)
            cntl = s["scale_3d_cntl"]
            cases[(test, case)] = dict(setup=s, samples=smp, bad_background=bad, fog=(cntl >> 11) & 3,
                                       src=(cntl >> 16) & 7, dst=(cntl >> 19) & 7)
    out = {"backgrounds": {f"{t}:{c}": v["bad_background"] for (t, c), v in cases.items()
                           if v["bad_background"]},
           "missing": [f"{t}:{c}" for (t, c), v in cases.items() if v["samples"] is None]}
    full = {c: v for (t, c), v in cases.items() if t == "rage2_blend_full" and v["samples"]}

    # factor curves
    curves = {}
    if "srcalpha_zero" in full:
        got = {a: o for ch, s, d, a, o in full["srcalpha_zero"]["samples"] if ch == 0 and d == 0}
        curves["SRCALPHA at s = 255"] = {a: o for a, o in sorted(got.items()) if o != a}
    if "zero_invsrcalpha" in full:
        got = {a: o for ch, s, d, a, o in full["zero_invsrcalpha"]["samples"] if ch == 0 and d == 255}
        curves["INVSRCALPHA at d = 255"] = {a: o for a, o in sorted(got.items()) if o != 255 - a}
    out["curves"] = curves

    # single terms: which x and f each one multiplies
    single = {"srcalpha_zero": lambda c, s, d, a: (s, a), "zero_invsrcalpha": lambda c, s, d, a: (d, 255 - a),
              "other_zero": lambda c, s, d, a: (s, d), "zero_other": lambda c, s, d, a: (d, s),
              "one_zero": lambda c, s, d, a: (s, 255), "zero_one": lambda c, s, d, a: (d, 255)}
    tabs = {name: table_of(fn) for name, fn in TERMS.items()}
    terms = {}
    for case, xf in single.items():
        if case not in full:
            continue
        smp = full[case]["samples"]
        terms[case] = {name: fit(smp, lambda c, s, d, a, t=tab: t[xf(c, s, d, a)[0]][xf(c, s, d, a)[1]] )
                       for name, tab in tabs.items()}
        terms[case]["of"] = len(smp)
    out["terms"] = terms
    score = {n: sum(t[n] for t in terms.values()) for n in TERMS}
    best_term = max(score, key=score.get) if terms else "(x f + 127) / 255"
    out["best_term"] = best_term
    bt = tabs[best_term]

    # models for every full blend / fog case
    measured = {}
    for case in ("srcalpha_zero", "zero_invsrcalpha"):
        if case in full:
            measured[case] = {(c, d, a): o for c, s, d, a, o in full[case]["samples"]}
    models = {}
    for case, v in full.items():
        smp = v["samples"]
        ms, md = code_meaning(v["src"]), code_meaning(v["dst"])
        if ms is None or md is None:
            continue
        variants = {"d": lambda c, d: d}
        if v["fog"] == 2:
            fogc = v["setup"]["fog_colour"]
            variants = {"fog colour": lambda c, d, f=fogc: (f >> (16 - 8 * c)) & 255, "d": lambda c, d: d}
        res = {}
        for vname, dv in variants.items():
            def terms_added(c, s, d, a, dv=dv):
                dd = dv(c, d)
                return min(255, bt[s][factor(ms, s, dd, a)] + bt[dd][factor(md, dd, s, a)])
            res[f"terms added ({best_term}), d = {vname}"] = fit(smp, terms_added)
            for sname, norm in SUMS.items():
                def summed(c, s, d, a, dv=dv, norm=norm):
                    dd = dv(c, d)
                    return min(255, norm(s * factor(ms, s, dd, a) + dd * factor(md, dd, s, a)))
                res[f"{sname}, d = {vname}"] = fit(smp, summed)
        if v["src"] == 4 and v["dst"] == 5 and v["setup"]["source"] == full.get("srcalpha_zero", {}).get(
                "setup", {}).get("source") and len(measured) == 2 and v["fog"] == 1:
            res["measured single terms added"] = fit(smp, lambda c, s, d, a: min(
                255, measured["srcalpha_zero"][(c, d, a)] + measured["zero_invsrcalpha"][(c, d, a)]))
        res = dict(sorted(res.items(), key=lambda kv: -kv[1]))
        res["of"] = len(smp)
        models[case] = res
    out["models"] = models

    # factor codes 6 and 7
    codes = {}
    cc = {c: v for (t, c), v in cases.items() if t == "rage2_blend_codes" and v["samples"]}
    for case, v in cc.items():
        ms, md = code_meaning(v["src"]), code_meaning(v["dst"])
        cand_s = [ms] if ms else MEANINGS
        cand_d = [md] if md else MEANINGS
        best = None
        for a_m in cand_s:
            for b_m in cand_d:
                n = fit(v["samples"], lambda c, s, d, a: min(255, bt[s][factor(a_m, s, d, a)] + bt[d][factor(b_m, d, s, a)]))
                if best is None or n > best[0]:
                    best = (n, a_m, b_m)
        codes[case] = {"best": best[0], "of": len(v["samples"]), "src": best[1], "dst": best[2]}
    out["codes"] = dict(sorted(codes.items(), key=lambda kv: [int(p[1:]) for p in kv[0].split("_")]))

    t, conflicts = product_table(full)
    ref = sum(t.get((x, f)) == (x * (f + 1)) >> 8 for x in range(256) for f in range(256))
    below = sum(t.get((x, f)) == ((x * (f + 1)) >> 8) - 1 for x in range(256) for f in range(256))
    out["table"] = {"entries": len(t), "conflicts": conflicts, "equal_x(f+1)>>8": ref, "one_below": below,
                    "check": table_check(cases, t)}
    out["_T"] = t
    return out


def report(a):
    out = []
    if a["missing"]:
        out.append("Missing surfaces: " + ", ".join(a["missing"]))
    if a["backgrounds"]:
        out.append("Backgrounds not d = X: " + ", ".join(f"{k} ({n})" for k, n in a["backgrounds"].items()))
    out.append("## Factor curves (only where the result isn't the plain factor)\n")
    for name, diffs in a["curves"].items():
        if not diffs:
            out.append(f"{name}: exactly the factor at every alpha")
        else:
            out.append(f"{name}: {len(diffs)} of 256 differ: " + ", ".join(f"{k}->{v}" for k, v in diffs.items()))
    out.append("\n## Single terms: samples explained\n")
    names = list(TERMS)
    out.append(table(["case"] + names, [[c] + [f"{t[n]}" for n in names] for c, t in a["terms"].items()]))
    out.append(f"\nBest term formula overall: {a['best_term']}")
    out.append("\n## Blend and fog models: samples explained (best first)\n")
    for case, res in a["models"].items():
        of = res["of"]
        out.append(f"### {case} ({of} samples)")
        for name, n in list(res.items())[:6]:
            if name != "of":
                out.append(f"  {n:7d}  {100 * n / of:6.2f}%  {name}")
    out.append("\n## Factor codes (rage2_blend_codes): best meaning, terms added by the best formula\n")
    out.append(table(["case", "explained", "source factor", "destination factor"],
                     [[c, f"{v['best']} / {v['of']}", v["src"], v["dst"]] for c, v in a["codes"].items()]))
    tb = a["table"]
    out.append("\n## The card's product table T(colour, factor), and every case against it\n")
    out.append(f"{tb['entries']} of 65536 entries from the single-term cases, {tb['conflicts']} conflicting; "
               f"{tb['equal_x(f+1)>>8']} equal (x (f + 1)) >> 8, {tb['one_below']} one below it")
    ch = tb["check"]
    tot, ok = sum(v["of"] for v in ch.values()), sum(v["explained"] for v in ch.values())
    out.append(f"out = min(255, T(s, Fsrc) + T(d, Fdst)), codes 6 = a | other, 7 = 255 - (a & other), fog with the "
               f"fog colour as d: {ok} of {tot} channel values")
    miss = [[k, f"{v['explained']} / {v['of']}", str(v["no_table_entry"])] for k, v in ch.items() if v["explained"] != v["of"]]
    if miss:
        out.append(table(["case", "explained", "no table entry"], miss))
    return "\n".join(out)


def write_table(t, path):
    with open(path, "w") as f:
        for x in range(256):
            f.write("".join(f"{t[(x, v)]:02x}" if (x, v) in t else "--" for v in range(256)) + "\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("results")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--write-table", metavar="FILE")
    args = ap.parse_args()
    a = analyse(args.results)
    if args.write_table:
        write_table(a["_T"], args.write_table)
    a.pop("_T")
    if args.json:
        json.dump(a, sys.stdout, indent=1, default=str)
        print()
    else:
        print(report(a))


if __name__ == "__main__":
    main()
