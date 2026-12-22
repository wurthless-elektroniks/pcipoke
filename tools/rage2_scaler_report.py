#!/usr/bin/env python3
"""The front-end scaler's rules, from a device-tests/rage2_scaler.py run.

    tools/rage2_scaler_report.py RUN... [-v]

RUN... are one card's results directories. Each case is drawn again from its set-up and source by a model whose open questions
are RULES: how much of an increment and a start counts, whether the source's last pixel repeats, the filter's weights and
rounding, what direction does, the dither. The rules are fitted to all cases together, one after the other until none gets
better; the first table then shows how many cases each value explains whole, with the others at their best. A value that ties
with the best one isn't settled. The values listed first are the ones runs 20261222-091435 and -092943 settled (both cards alike). After it come the cases one by one, readings of the mode and start cases (which of the
registers set apply to a scaled pixel), and what a draw leaves in the registers. -v prints every value of the filter rule, and
for the stripe cases what was drawn along the first row or column.
"""
import argparse
import os
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from rage2_fields_report import load, table  # noqa: E402

ORDERED, DITHER_EN, DITHER_INIT, REPLICATE = 1 << 1, 1 << 2, 1 << 3, 1 << 8
MASK, MAP_AEN = 1 << 28, 1 << 30
ALPHA, FOG_COLOUR, FRGD = 0x93, (0x4C, 0x99, 0xE6), 0xFF4C99E6
SAMPLE = 600                                # pixels a case is judged by while fitting

FILTERS = [(bits, how) for bits in (4, 3, 5, 6, 8) for how in (
    "down, then across, as the texture filter", "across, then down, as the texture filter",
    "down, then across, each rounded", "across, then down, each rounded", "down, then across, each cut", "across, then down, each cut",
    "at once, rounded", "at once, cut")]
RULES = {
    "low 4 bits": ("dropped", "count"),
    "an accumulator's remainder": ("signed, 21 bits", "signed, 20 bits", "signed, 22 bits", "signed, 25 bits", "signed, 32 bits"),
    "past the source": ("the edge pixel repeats", "reads on"),
    "a pixel's sample": ("at its accumulators", "half a source pixel before"),
    "filter": FILTERS,
    "DST_X_DIR, DST_Y_DIR clear": ("the first pixel drawn gets the start (a mirror image)", "the leftmost and top one gets it"),
    "5 and 6 bit source": ("top bits repeated below", "zeros below"),
    "dither": ("one carry, as in 3D", "the carry restarts at each row", "none"),
    "mask of a filtered pixel": ("the source pixel closest to it", "the source pixel at its accumulators"),
    "alpha for the blender": ("the next source pixel's", "the source pixel's", "filtered"),
}
# Cases the model isn't meant to give: what they showed instead
ASIDE = {
    "edge/width_0": "no source: a pixel of something else",
    "format/8888_diffused": "dither at 32 bpp scales the channels down; not modelled",
}
BEST = {k: v[0] for k, v in RULES.items()}


# ---------------------------------------------------------------- arithmetic (as rage2_render.c)

def sext(v, bit):
    v &= (2 << bit) - 1
    return v - (2 << bit) if v >> bit else v


def product(x, f):
    f += 1
    return ((x * (f >> 4) >> 3) + (x * (f & 15) >> 7)) >> 1


def mix(p, q, f, bits, how):
    """p and q weighted 2^bits - f and f."""
    if how == "texture":
        return ((p * ((1 << bits) - f) >> bits - 1) + (q * f >> bits - 1) + 1) >> 1
    return (p * ((1 << bits) - f) + q * f + ((1 << bits - 1) if how == "rounded" else 0)) >> bits


def filtered(a, b, d, e, fx, fy, rule):
    """a b over d e, one channel; fx and fy 16-bit fractions."""
    bits, how = rule
    x, y, n = fx >> 16 - bits, fy >> 16 - bits, 1 << bits
    if how.startswith("at once"):
        total = (a * (n - x) + b * x) * (n - y) + (d * (n - x) + e * x) * y
        return (total + ((n * n >> 1) if how.endswith("rounded") else 0)) >> 2 * bits
    kind = "texture" if how.endswith("texture filter") else "rounded" if how.endswith("rounded") else "cut"
    if how.startswith("down"):
        return mix(mix(a, d, y, bits, kind), mix(b, e, y, bits, kind), x, bits, kind)
    return mix(mix(a, b, x, bits, kind), mix(d, e, x, bits, kind), y, bits, kind)


def widen(v, bits, repeat):
    out = v << 8 - bits
    if repeat:
        k = 8 - bits
        while k > 0:
            out |= v << k - bits if k >= bits else v >> bits - k
            k -= bits
    return out


FIELDS = {"555": ((10, 5), (5, 5), (0, 5)), "565": ((11, 5), (5, 6), (0, 5)), "332": ((5, 3), (2, 3), (0, 2))}


def decode(v, fmt, repeat=True):
    """(red, green, blue, alpha, the alpha's lowest bit)."""
    if fmt == "8888":
        return v >> 16 & 255, v >> 8 & 255, v & 255, v >> 24, v >> 24 & 1
    if fmt == "4444":
        return tuple((v >> s & 15) * (17 if repeat else 16) for s in (8, 4, 0, 12)) + (v >> 12 & 1,)
    alpha = v >> 15 if fmt == "555" else 1
    return tuple(widen(v >> s & (1 << b) - 1, b, repeat) for s, b in FIELDS[fmt]) + (255 * alpha, alpha)


RANK = ((15, 7, 13, 5), (3, 11, 1, 9), (12, 4, 14, 6), (0, 8, 2, 10), (13, 5, 15, 7), (1, 9, 3, 11), (14, 6, 12, 4), (2, 10, 0, 8))


def quantize(v, k, bits, x, y, cntl, carry):
    six = bits == 6
    m = 4 * v - (v >> 4) + (v >> 6) if six else 2 * v - (v >> 4) + (v >> 7) - ((v >> 3) & ~(v >> 6) & 1 if k == 1 else 0)
    if not cntl & DITHER_EN:
        carry[k] = (carry[k] + (4 * v + (v >> 6) if six else 2 * v + (v >> 7))) & 15
        return v >> 8 - bits
    add = RANK[y & 7][x & 3] if cntl & ORDERED else carry[k]
    carry[k] = add if cntl & ORDERED else (m + add) & 15
    return min((m + add) >> 4, (1 << bits) - 1)


# ---------------------------------------------------------------- the model

class Source:
    def __init__(self, c, data):
        self.width, self.height = c["src"]
        self.pitch, self.fmt = c["pitch"], c["fmt"]
        size = {"8888": "I", "332": "B"}.get(self.fmt, "H")
        n = struct.calcsize(size)
        self.raw = struct.unpack(f"<{len(data) // n}{size}", data[:len(data) // n * n])
        self.cache = {}

    def at(self, x, y, reads_on, repeat):
        if not reads_on:
            x, y = max(0, min(x, self.width - 1)), max(0, min(y, self.height - 1))
        i = y * self.pitch + x
        if not 0 <= i < len(self.raw):
            return None
        key = i, repeat
        if key not in self.cache:
            self.cache[key] = decode(self.raw[i], self.fmt, repeat)
        return self.cache[key]


def walk(start, inc, n, bits):
    """The positions, 16 fraction bits, of n pixels (or rows): an accumulator is a source pixel and a remainder. The remainder
    starts as the start; whenever it isn't negative its whole pixels go to the source pixel; each step adds the increment.
    While it's negative the source pixel stays, so a start below 0 repeats the first one, and a step of 16 or more stops now
    and then (run 20261222-092943)."""
    out, at, rest = [], 0, sext(start, bits - 1)
    for _ in range(n):
        if rest >= 0:
            at, rest = at + (rest >> 16), rest & 0xFFFF
        out.append(at << 16 | max(rest, 0))
        rest = sext(rest + inc, bits - 1)
    return out


def left(start, inc, n):
    """What an accumulator's register holds after n steps: the last one's fraction, and 1 if that step reached a new row (how
    many rows went by isn't kept). SCALE_VACC only; the start across stays as written."""
    if n < 2:
        return start
    v = (start + (n - 2) * inc & 0xFFFF) + inc
    return min(v >> 16, 1) << 16 | v & 0xFFFF


def draws(c, chain=(False, True)):
    """[(at, start)] of a case's rectangles. chain: whether the second goes on from what the first left, across and down."""
    out = [(c["at"], c["start"])]
    if "again" in c:
        out.append((c["again"], [left(s, i, n) if on else s for s, n, i, on in zip(c["start"], c["out"], c["inc"], chain)]))
    return out


def pixels(c, src, rules, off=(), chain=(False, True), stride=1):
    """{(x, y): value or None (unknown memory)} of a case. off: what doesn't apply to a scaled pixel after all ("mix", "write
    mask", "blend", "mask", "Z"). stride: every so many pixels only, where they don't depend on each other."""
    low, bits = 15 if rules["low 4 bits"] == "dropped" else 0, int(rules["an accumulator's remainder"].split()[1])
    reads_on, rule = rules["past the source"] == "reads on", rules["filter"]
    repeat = rules["5 and 6 bit source"].startswith("top") and c["cntl"] & 1
    back = 0 if rules["a pixel's sample"].startswith("at") else 0x8000
    mirror = rules["DST_X_DIR, DST_Y_DIR clear"].startswith("the first")
    nearest, cntl, dst = c["cntl"] & REPLICATE, c["cntl"], c["dst"]
    alpha_rule, closest = rules["alpha for the blender"], rules["mask of a filtered pixel"].endswith("closest to it")
    texel_alpha = cntl >> 11 & 3 and cntl & MAP_AEN and not cntl & MASK
    if rules["dither"] == "none":
        cntl &= ~DITHER_EN
    width, height = c["out"]
    under = c["background"] if dst == "8888" else c["background"] & 0xFFFF
    chained = dst != "8888" and cntl & DITHER_EN and not cntl & ORDERED
    stride = 1 if chained else stride
    blend, masking = cntl >> 11 & 3, cntl & MASK and "mask" not in off
    if "blend" in off:
        blend = 0
    carry, out = [0, 0, 0], {}
    for (x0, y0), start in draws(c, chain):
        across, below = (walk(s & ~low, i & ~low, n, bits) for s, i, n in zip(start, c["inc"], c["out"]))
        for n in range(0, width * height, stride):
            j, i = divmod(n, width)
            if chained and i == 0 and (cntl & DITHER_INIT or rules["dither"].startswith("the carry")):
                carry = [0, 0, 0]
            x, y = x0 + i * c.get("x_dir", 1), y0 + j * c.get("y_dir", 1)
            si = i if mirror or c.get("x_dir", 1) > 0 else width - 1 - i
            sj = j if mirror or c.get("y_dir", 1) > 0 else height - 1 - j
            h, v = across[si] - back, below[sj] - back
            u, w = h >> 16, v >> 16
            p = src.at(u, w, reads_on, repeat)
            if p is not None and (texel_alpha or not nearest):
                q = [p] + [src.at(u + a, w + b, reads_on, repeat) for a, b in ((1, 0), (0, 1), (1, 1))]
                if None in q:
                    p = None
                else:
                    f = [filtered(*(s[k] for s in q), h & 0xFFFF, v & 0xFFFF, rule) for k in range(4)]
                    alpha = {"filtered": f[3], "the source pixel's": p[3]}.get(
                        alpha_rule, q[3 if not nearest and v & 0xFFFF & -1 << 16 - rule[0] else 1][3])
                    bit = q[(h >> 15 & 1) + 2 * (v >> 15 & 1)][4] if closest and not nearest else p[4]
                    p = (*(p if nearest else f)[:3], alpha, bit)
            if p is None:
                out[x, y] = None
                continue
            r, g, b, a, bit = p
            if masking and cntl & MAP_AEN and not bit:
                out[x, y] = under
                continue
            if blend:
                a = a if cntl & MAP_AEN and not cntl & MASK else ALPHA
                d = decode(under, dst) if blend == 1 else FOG_COLOUR
                r, g, b = (min(255, product(s, a) + product(t, 255 - a)) for s, t in zip((r, g, b), d))
            if dst == "8888":
                value = r << 16 | g << 8 | b
            else:
                six = 6 if dst == "565" else 5
                q = [quantize(s, k, n_, x, y, cntl, carry) for k, (s, n_) in enumerate(((r, 5), (g, six), (b, 5)))]
                value = q[0] << 5 + six | q[1] << 5 | q[2]
            if "z" in c and "Z" not in off and not c["z"] < 0x8000:
                value = under
            elif "mix" in c and "mix" not in off:
                value = {5: under ^ value, 3: under}[c["mix"] & 31]
            m = c.get("write_mask", 0xFFFFFFFF) if "write mask" not in off else 0xFFFFFFFF
            out[x, y] = under & ~m | value & m
    return out


# ---------------------------------------------------------------- a run

class Case:
    def __init__(self, name, c, src, px, after):
        self.name, self.c, self.src, self.px, self.after = name, c, src, px, after
        self.size = c["surface"]
        self.colour = 0xFFFFFF if c["dst"] == "8888" else 0xFFFF
        self.under = c["background"] & self.colour
        self.stride = max(1, c["out"][0] * c["out"][1] // SAMPLE) | 1

    def score(self, rules, full=False, **kw):
        """(right, of, unknown). full: every pixel of the surface, the ones outside the rectangle too."""
        want = pixels(self.c, self.src, rules, stride=1 if full else self.stride, **kw)
        if full:
            want = {(x, y): want.get((x, y), self.under) for y in range(self.c["rows"]) for x in range(self.size)}
        known = {p: v for p, v in want.items() if v is not None}
        right = sum(self.px[y * self.size + x] & self.colour == v & self.colour for (x, y), v in known.items())
        return right, len(known), len(want) - len(known)

    def exact(self, rules, **kw):
        right, of, _ = self.score(rules, **kw)
        return right == of and of > 0

    def changed(self):
        return sum(v & self.colour != self.under for v in self.px)

    def alphas(self):
        """What the alpha byte became, where the scaler drew."""
        if self.c["dst"] != "8888":
            return ""
        x0, y0 = self.c["at"]
        got = {self.px[y * self.size + x] >> 24 for x, y in pixels(self.c, self.src, BEST, stride=self.stride)}
        return " ".join(f"{a:#04x}" for a in sorted(got)) if len(got) < 3 else f"{len(got)} values"


def read(run):
    cases, stuck = [], []
    for (test, case), recs in load(run).items():
        if not str(test).startswith("rage2_scaler_") or "setup" not in recs:
            continue
        name = f"{test[len('rage2_scaler_'):]}/{case}"
        if "file surface.zlib" not in recs:
            stuck.append(name)
            continue
        data = {}
        for f in ("source", "surface"):
            with open(os.path.join(run, recs[f"file {f}.zlib"]["value"]), "rb") as fh:
                data[f] = zlib.decompress(fh.read())
        c = recs["setup"]["value"]
        size = "I" if c["dst"] == "8888" else "H"
        px = struct.unpack(f"<{len(data['surface']) // struct.calcsize(size)}{size}", data["surface"])
        cases.append(Case(name, c, Source(c, data["source"]), px, recs["after"]["value"]))
    return cases, stuck


def concerns(rule, case):
    """Whether a rule can make a difference to a case."""
    c, soft = case.c, not case.c["cntl"] & REPLICATE
    return {"filter": soft, "a pixel's sample": True, "DST_X_DIR, DST_Y_DIR clear": c.get("x_dir", 1) < 0 or c.get("y_dir", 1) < 0,
            "5 and 6 bit source": c["fmt"] != "8888", "dither": c["dst"] != "8888" and bool(c["cntl"] & DITHER_EN),
            "mask of a filtered pixel": soft and bool(c["cntl"] & MASK),
            "alpha for the blender": bool(c["cntl"] >> 11 & 3 and c["cntl"] & MAP_AEN and not c["cntl"] & MASK)}.get(rule, True)


def plain(case):
    """Cases that don't ask anything RULES can't answer."""
    return case.name.split("/")[0] not in ("mode", "start") and case.name not in ASIDE and case.changed()


def fit(cases):
    """(the best rules, {rule: [(value, cases explained, share of pixels right)]}, {rule: cases it concerns})."""
    best, tables, count = dict(BEST), {}, {}
    alpha = {"mask of a filtered pixel", "alpha for the blender"}
    seen = {}
    for _ in range(5):
        before = dict(best)
        for rule, values in RULES.items():
            others = {k: v for k, v in best.items() if k != rule}
            if seen.get(rule) == others:        # nothing it depends on has changed
                continue
            seen[rule] = others
            mine = [c for c in cases if concerns(rule, c) and (rule in alpha or plain(c))]
            count[rule] = len(mine)
            results = []
            for value in values:
                scores = [c.score({**best, rule: value}) for c in mine]
                results.append((value, sum(r == n and n > 0 for r, n, _ in scores),
                                sum(r / n for r, n, _ in scores if n) / max(1, len(scores))))
            tables[rule] = results
            if mine:
                best[rule] = max(results, key=lambda r: (r[1], r[2]))[0]
        if best == before:
            break
    return best, tables, count


def readings(case, best):
    """What a mode or start case shows: names of the readings that explain every pixel."""
    c, out = case.c, []
    if not case.changed():
        return ["nothing drawn"]
    options = {"as set": {}}
    for key, name in (("mix", "mix"), ("write_mask", "write mask"), ("z", "Z")):
        if key in c:
            options[f"{name} doesn't apply"] = dict(off=(name,))
    if c["cntl"] >> 11 & 3:
        options["not blended"] = dict(off=("blend",))
    if c["cntl"] & MASK:
        options["not masked"] = dict(off=("mask",))
    if "again" in c:
        options = {f"the second draw {'goes on' if h else 'starts again'} across and {'goes on' if v else 'starts again'} down":
                   dict(chain=(h, v)) for h in (False, True) for v in (True, False)}
    for name, kw in options.items():
        if case.exact(best, **kw):
            right, of, _ = case.score(best, full=True, **kw)
            out += [name] * (right == of)
    x0, y0 = c["at"]
    inside = {case.px[(y0 + j) * case.size + x0 + i] & case.colour for j in range(c["out"][1]) for i in range(c["out"][0])}
    if inside == {FRGD & case.colour}:
        out.append("a plain fill of DP_FRGD_CLR")
    return out or [f"none fits ({case.changed()} pixels changed)"]


def moved(case):
    """What the draws left in the accumulators, in steps from where they started."""
    c, last, rows = case.c, case.after[-1], []
    start = [sext(s & ~15, 20) for s in c["start"]]
    down = left(start[1], c["inc"][1] & ~15, c["out"][1])
    if "again" in c:
        down = left(down, c["inc"][1] & ~15, c["out"][1])
    for reg, k in (("RED_START", 0), ("SCALE_VACC", 1)):
        new = last[reg]
        rows.append("as written" if new == c["start"][k] & 0x1FFFFF0 else "the last row's fraction, at most 1 row" if k and new == down
                    else f"{new:#x} from {c['start'][k] & 0xFFFFFFFF:#x}")
    at = c.get("again", c["at"])
    x, y = sext(last["DST_X"], 12) - at[0], sext(last["DST_Y"], 14) - at[1]
    return rows + [f"{x:+d}" if x else "as written", f"{y:+d}" if y else "as written"]


def report(run, verbose=False):
    cases, stuck = read(run)
    out = [f"Engine reset during: {', '.join(stuck)}", ""] if stuck else []
    if not cases:
        return "\n".join(out + ["no rage2_scaler results"])
    best, tables, count = fit(cases)
    rows = []
    for rule, results in tables.items():
        shown = results if verbose or rule != "filter" else sorted(results, key=lambda r: (-r[1], -r[2]))[:5]
        for k, (value, whole, share) in enumerate(shown):
            text = f"{value[0]} bits, {value[1]}" if rule == "filter" else str(value)
            rows.append([rule if not k else "", ("* " if value == best[rule] else "  ") + text, f"{whole} of {count[rule]}", f"{100 * share:.2f}%"])
    out += ["## Rules (* the one used below)\n", table(["rule", "value", "cases whole", "pixels right"], rows), ""]
    rows, whole, asked = [], 0, 0
    for case in cases:
        if case.name.split("/")[0] in ("mode", "start"):
            continue
        right, of, unknown = case.score(best, full=True)
        aside = right < of and case.name in ASIDE
        asked, whole = asked + (not aside), whole + (right == of and case.changed() > 0)
        rows.append([case.name, f"{right} / {of}", ASIDE[case.name] if aside else "nothing drawn" if not case.changed() else "exact" if right == of
                     else f"{of - right} wrong", str(unknown or ""), case.alphas()])
    out += ["## Cases\n", table(["case", "pixels right", "", "from unknown memory", "alpha byte"], rows), "", f"exact: {whole} of {asked}", ""]
    rest = [c for c in cases if c.name.split("/")[0] in ("mode", "start")]
    if rest:
        out += ["## What applies to a scaled pixel, and what starts the scaler\n",
                table(["case", "what explains it", "alpha byte"], [[c.name, "; ".join(readings(c, best)), c.alphas()] for c in rest]), ""]
    groups = {}
    for case in cases:
        if case.changed():
            groups.setdefault(tuple(moved(case)), []).append(case.name)
    out += ["## Registers after a draw\n",
            table(["RED_START", "SCALE_VACC", "DST_X", "DST_Y", "cases", "such as"],
                  [[*k, str(len(v)), ", ".join(v[:3])] for k, v in sorted(groups.items(), key=lambda g: -len(g[1]))]), ""]
    if verbose:
        for case in cases:
            if case.c["kind"] == "stripes" and case.changed():
                (x0, y0), (w, h) = case.c["at"], case.c["out"]
                line = [case.px[y0 * case.size + x0 + i] >> 16 & 255 for i in range(w)] if case.c["inc"][0] else \
                    [case.px[(y0 + i) * case.size + x0] >> 8 & 255 for i in range(h)]
                out += [f"{case.name}, {'red across' if case.c['inc'][0] else 'green down'}: {' '.join(map(str, line))}", ""]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("runs", nargs="+")
    ap.add_argument("-v", action="store_true")
    o = ap.parse_args()
    for run in o.runs:
        print(f"## {run}\n")
        print(report(run, o.v))
    return 0


if __name__ == "__main__":
    sys.exit(main())
