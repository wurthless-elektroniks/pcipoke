#!/usr/bin/env python3
"""Tables from a device-tests/rage2_dither_carry.py run.

    tools/rage2_dither_carry_report.py RESULTS_DIR... [--rows] [--json]

  steps    per case: the carry (R G B) each probe found before and after the case's action, and which
           rules give the second from the first: every pixel of the action's spans adds to it ("all"; M, or
           with dither off the same without its
           v >> 4 term, 2v + (v >> 7) or 4v + (v >> 6)), only the pixels drawn ("drawn"),
           nothing changes ("unchanged"), the carry is 0 afterwards ("cleared"), it restarts at 0 with every
           trapezoid or span, or, in ordered mode, it's the rank of the last pixel walked ("last rank") or
           drawn ("last drawn rank"). A dash: the probe's pixels fit no starting carry
  draws    channel values explained by the carry never restarting, restarting with every trapezoid, and
           with every span; and pixels drawn or left out against the walk
  narrow   per case and drawing: slips, the places where the carry jumps by some amount and the rule then goes
           on from there (what macrun's slivers do), and the channel values no jump explains. --rows lists
           the rows they're in

The rule (yosemite-slop atirage/rage2dvd-hardware.md, "Dithering"): per channel, M = the scaled component,
level = min(top, (M + carry) >> 4), carry = (M + carry) & 15.

--json prints the analysis as JSON.
"""
import argparse
import collections
import json
import os
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from rage2_dither_report import RAGE_PRO, _bits, _expand, channels, load, m_full  # noqa: E402
from rage2_fields_report import table  # noqa: E402

TOP = {5: 31, 6: 63}


# ---------------------------------------------------------------- the walk

def signed(v, bits):
    v &= (1 << bits) - 1
    return v - (1 << bits) if v >> (bits - 1) else v


def component(raw):
    """An interpolator's drawn 8-bit value: 16.16 with one more integer bit, clamped. Where "past 255"
    becomes "below 0" isn't measured; M & 15 is 0 at both ends, so the carry doesn't depend on it."""
    v = (raw >> 16) & 0x1FF
    return 0 if v >= 0x180 else min(v, 255)


def walk(d, pitch, rows, background):
    """The rows of one drawing, in order: [(y, [(x, (r, g, b), drawn)])], pixels in fill order. r, g, b
    are the 8-bit components that reach the quantizer."""
    sc = d.get("scissor") or [0, pitch - 1, 0, rows - 1]
    step = -1 if d.get("rtl") else 1
    lead, trail = d["x"], d["trail"]
    inc, dec = d.get("slope") or (0, -2)
    err = -1
    xi = [signed(v & ~15, 25) for v in d.get("x_inc") or (0, 0, 0)]
    yi = [signed(v & ~15, 25) for v in d.get("y_inc") or (0, 0, 0)]
    colour = [v & 0x1FFFFF0 for v in d["rgb"]]
    bits = [_bits(d["fmt"], ch) for ch in range(3)]
    out = []
    for y in range(d["y"], d["y"] + d["rows"]):
        while err > 0:
            lead, trail, err = lead + 1, trail + 1, err + dec
            colour = [c + i for c, i in zip(colour, xi)]
        width = (trail - lead) * step
        if width < 0:
            width += 8192                   # crossed: right round the 13-bit X
        row = []
        for n in range(width):
            x = signed(lead + n * step, 13)
            v = tuple(component(c + n * i) for c, i in zip(colour, xi))
            drawn = sc[0] <= x <= sc[1] and sc[2] <= y <= sc[3] and d.get("write_mask") != 0
            z = d.get("z") or 0
            if z & 0x70 == 0x00 and z & 1:
                drawn = False                                       # NEVER
            elif z & 0x71 == 0x11:                                  # LESS: columns < 11 hold 0xFFFF, the rest 0
                drawn = drawn and x < 11
            tex = d.get("tex")
            if tex:
                t = tex["texels"][n % 8]
                v = tuple(_expand((t >> s) & 31, 5, "replicate") for s in (10, 5, 0))
                if tex.get("amask") and not t >> 15:
                    drawn = False
                if tex.get("key") is not None and (v[0] << 16) | (v[1] << 8) | v[2] == tex["key"]:
                    drawn = False
            if d.get("blend"):                                      # black added to the background
                v = tuple(_expand(lv, b, "replicate") for lv, b in zip(background, bits))
            row.append((x, v, drawn))
        out.append((y, row))
        colour = [c + i for c, i in zip(colour, yi)]
        err += inc
    return out


def scaled(v, fmt):
    return tuple(m_full(v[ch], _bits(fmt, ch), fmt == "555" and ch == 1) for ch in range(3))


def adds(v, d):
    """What a pixel of drawing d adds to the carry: M, or with dither off v scaled to 16ths of a level by
    repeating its top bits, M without the v >> 4 taken off (run 20261221-094559)."""
    if d.get("mode") == "off":
        return tuple((v[ch] << b - 4) + (v[ch] >> 12 - b) for ch, b in ((ch, _bits(d["fmt"], ch)) for ch in range(3)))
    return scaled(v, d["fmt"])


def level(m, carry, bits):
    return min(TOP[bits], (m + carry) >> 4)


def surface(results, case, test, name):
    path = os.path.join(results, "files", f"{test}_{case}_{name}.zlib".replace(":", "_"))
    if not os.path.exists(path):
        return None
    with open(path, "rb") as f:
        data = zlib.decompress(f.read())
    return struct.unpack(f"<{len(data) // 2}H", data)


# ---------------------------------------------------------------- steps

def read_probe(px, pitch, y, fmt, rgb):
    """The carry a probe row started with, per channel; None where no carry gives its pixels."""
    m = scaled([c >> 16 for c in rgb], fmt)
    out = []
    for ch in range(3):
        bits, fits = _bits(fmt, ch), []
        got = [channels(px[y * pitch + x], fmt)[ch] for x in range(64)]
        for start in range(16):
            carry, ok = start, True
            for g in got:
                ok = ok and level(m[ch], carry, bits) == g
                carry = (carry + m[ch]) & 15
            if ok:
                fits.append(start)
        out.append(fits[0] if len(fits) == 1 else None)
    return out


def rules(before, draws, pitch, rows, background):
    """{rule: the carry after draws, starting from before}."""
    walked = [(walk(d, pitch, rows, background), d) for d in draws]

    def total(part, only_drawn=False):
        t = [0, 0, 0]
        for lines, d in part:
            for _, row in lines:
                for _, v, drawn in row:
                    if drawn or not only_drawn:
                        t = [a + b for a, b in zip(t, adds(v, d))]
        return t

    def plus(a, b):
        return [(x + y) & 15 for x, y in zip(a, b)]
    zero = [0, 0, 0]
    out = {"unchanged": list(before), "cleared": zero}
    if walked and draws[-1].get("mode") == "ordered":
        pixels = [(x, y, drawn) for y, row in walked[-1][0] for x, _, drawn in row]
        for name, part in (("last rank", pixels), ("last drawn rank", [p for p in pixels if p[2]])):
            if part:
                out[name] = [RAGE_PRO[part[-1][1] % 8][part[-1][0] % 4]] * 3
    elif walked:
        out["all"] = plus(before, total(walked))
        out["drawn"] = plus(before, total(walked, True))
        out["restarts per trapezoid"] = plus(zero, total(walked[-1:]))
        lines, d = walked[-1]
        out["restarts per span"] = plus(zero, total([(lines[-1:], d)]))
    return out


def steps(results, data):
    out = collections.OrderedDict()
    for (test, case), recs in data.items():
        if test != "rage2_carry_step" or "setup" not in recs:
            continue
        s = recs["setup"]["value"]
        px = surface(results, case, test, "surface")
        if px is None:
            out[case] = {"stuck": True}
            continue
        probes = [p for p in s["steps"] if p["op"] == "probe"]
        before, after = (read_probe(px, s["pitch"], p["y"], s["format"], p["rgb"]) for p in probes)
        draws = [d for d in s["steps"][2:-1] if d["op"] == "draw"]
        seed = rules([0, 0, 0], s["steps"][:1], s["pitch"], s["rows"], s["background"])["all"]
        r = {"seed": seed, "before": before, "after": after, "fits": []}
        if None not in before and None not in after:
            by_rule = rules(before, draws, s["pitch"], s["rows"], s["background"])
            r["fits"] = [k for k, v in by_rule.items() if v == after]
        out[case] = r
    return out


# ---------------------------------------------------------------- whole drawings

def pixels_in_order(s):
    """[(trapezoid, row in it, y, [(x, M per channel, drawn)])] of a case's drawings."""
    return [(n, i, y, [(x, scaled(v, d["fmt"]), drawn) for x, v, drawn in row])
            for n, d in enumerate(s["steps"]) for i, (y, row) in enumerate(walk(d, s["pitch"], s["rows"], None))]


def coverage(px, s, lines):
    want = {(x, y) for _, _, y, row in lines for x, _, drawn in row if drawn}
    return sum(((x, y) in want) != (px[y * s["pitch"] + x] != 0) for y in range(s["rows"]) for x in range(s["pitch"]))


def drawings(results, data):
    out = collections.OrderedDict()
    for (test, case), recs in data.items():
        if test != "rage2_carry_draw" or "setup" not in recs:
            continue
        s = recs["setup"]["value"]
        px = surface(results, case, test, "surface0")
        if px is None:
            out[case] = {"stuck": True}
            continue
        lines, fmt = pixels_in_order(s), s["format"]
        r = {"coverage": coverage(px, s, lines)}
        for rule in ("never", "trapezoid", "span"):
            carry, hit, of = [0, 0, 0], 0, 0
            for _, i, y, row in lines:
                if rule == "span" or rule == "trapezoid" and i == 0:
                    carry = [0, 0, 0]
                for x, m, drawn in row:
                    if drawn:
                        got = channels(px[y * s["pitch"] + x], fmt)
                        hit += sum(level(m[ch], carry[ch], _bits(fmt, ch)) == got[ch] for ch in range(3))
                        of += 3
                    carry = [(c + a) & 15 for c, a in zip(carry, m)]
            r[rule], r["of"] = hit, of
        out[case] = r
    return out


# ---------------------------------------------------------------- narrow spans

def slips(px, s, lines, fmt):
    """Follow the never-restarting carry, letting it be off by a constant. Per channel, keep the offsets
    that explain every pixel since the last slip; when none is left, that's a slip, and all 16 are possible
    again. Returns the rows with a slip in any channel."""
    carry, left, rows = [0, 0, 0], [{0} for _ in range(3)], []
    for _, _, y, row in lines:
        for x, m, drawn in row:
            if drawn:
                got = channels(px[y * s["pitch"] + x], fmt)
                for ch in range(3):
                    fit = {o for o in range(16) if level(m[ch], (carry[ch] + o) & 15, _bits(fmt, ch)) == got[ch]}
                    left[ch] &= fit
                    if not left[ch]:
                        if y not in rows[-1:]:
                            rows.append(y)
                        left[ch] = fit
            carry = [(c + a) & 15 for c, a in zip(carry, m)]
    return rows


def narrow(results, data):
    out = collections.OrderedDict()
    for (test, case), recs in data.items():
        if test != "rage2_carry_narrow" or "setup" not in recs:
            continue
        s = recs["setup"]["value"]
        lines, runs = pixels_in_order(s), []
        for n in range(s["times"]):
            px = surface(results, case, test, f"surface{n}")
            runs.append(None if px is None else
                        {"coverage": coverage(px, s, lines), "slips": slips(px, s, lines, s["format"]), "crc": zlib.crc32(repr(px).encode())})
        good = [r for r in runs if r]
        out[case] = {"runs": runs, "identical": len(good) == len(runs) and len({r["crc"] for r in good}) == 1}
    return out


# ---------------------------------------------------------------- output

def analyse(results):
    data = load(results)
    return {"steps": steps(results, data), "draws": drawings(results, data), "narrow": narrow(results, data)}


def report(a, rows=False):
    out = []

    def carry(c):
        return " ".join("-" if v is None else str(v) for v in c)
    if a["steps"]:
        out.append("## The carry before and after one step\n")
        body = [[c, "stuck", "", ""] if r.get("stuck") else
                [c, carry(r["before"]) + ("" if r["before"] == r["seed"] else f" (seed left {carry(r['seed'])})"),
                 carry(r["after"]), ", ".join(r["fits"]) or "none of them"] for c, r in a["steps"].items()]
        out += [table(["step", "before", "after", "rules that fit"], body), ""]
    if a["draws"]:
        out.append("## Whole drawings: channel values explained, by when the carry restarts\n")
        body = [[c, "stuck", "", "", "", ""] if r.get("stuck") else
                [c, str(r["of"]), str(r["never"]), str(r["trapezoid"]), str(r["span"]), str(r["coverage"])]
                for c, r in a["draws"].items()]
        out += [table(["drawing", "of", "never", "per trapezoid", "per span", "coverage off"], body), ""]
    if a["narrow"]:
        out.append("## Narrow spans: slips per drawing\n")
        body = []
        for c, r in a["narrow"].items():
            runs = ["stuck" if x is None else str(len(x["slips"])) for x in r["runs"]]
            off = "/".join("-" if x is None else str(x["coverage"]) for x in r["runs"])
            body.append([c, " / ".join(runs), off, "yes" if r["identical"] else "no"])
        out += [table(["sliver", "slips", "coverage off", "all alike"], body), ""]
        if rows:
            for c, r in a["narrow"].items():
                for n, x in enumerate(r["runs"]):
                    if x and x["slips"]:
                        out.append(f"  {c} drawing {n}: rows {' '.join(map(str, x['slips'][:40]))}"
                                   + (" ..." if len(x["slips"]) > 40 else ""))
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("results", nargs="+")
    ap.add_argument("--rows", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    for path in args.results:
        a = analyse(path)
        if args.json:
            json.dump(a, sys.stdout, indent=1)
            print()
        else:
            if len(args.results) > 1:
                print(f"# {path}\n")
            print(report(a, args.rows))


if __name__ == "__main__":
    main()
