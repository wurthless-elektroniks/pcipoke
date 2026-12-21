#!/usr/bin/env python3
"""Fits for a device-tests/rage2_lines.py run.

    tools/rage2_lines_report.py RESULTS_DIR... [-v]

Each table counts the lines a reading explains whole, out of the lines it was tried on:

  pixels    which pixels a line covers: what an error of exactly 0 does (steps while DST_BRES_SIGN is clear, never,
            always, or by DST_BRES_SIGN and the octant as on the Rage 128) and how many pixels LNTH and
            DST_LAST_PEL give
  colour    how colours and S/T step: X_INC on every X step and Y_INC on every Y step, or the major axis's
            increment alone, or X_INC every pixel
  after     at which pixel of the walk the position, the error and the interpolators are left
  dither    what adds to the dither carry along a line, and what DITHER_INIT restarts
  2D        patterns by screen position or along the line; DST_POLYGON_EN

Lines that no reading explains are listed; -v lists every line with its fits. The walk (walk() below) knows
nothing of registers or surfaces: a start, the error terms, the directions and a length go in, positions come
out. It gives every pixel of run 20261221-100709 on both cards, and the lines and points of the macrun replay (prims
cases).
"""
import argparse
import collections
import os
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from rage2_dither_report import _expand, m_full  # noqa: E402
from rage2_fields_report import load, table  # noqa: E402

TIES = ("SIGN clear", "never", "always", "SIGN clear or octant")
COUNTS = ("LNTH, -1 without LAST_PEL", "LNTH", "LNTH, +1 with LAST_PEL")
POLYGON = "Y-major: all; X-major: a pixel the next step of Y follows"
STEPS = ("each axis", "major axis only", "X_INC a pixel")


def signed(v, bits):
    v &= (1 << bits) - 1
    return v - (1 << bits) if v >> (bits - 1) else v


# ---------------------------------------------------------------- the walk

def walk(x, y, err, inc, dec, xs, ys, ymaj, n, three_d, tie="SIGN clear", sign=True):
    """[(x, y, X steps so far, Y steps so far, error)] for pixels 0 to n of a Bresenham line, as the cards draw it.

    2D: at an error above 0 step both axes and add DEC, else step the major axis and add INC.
    3D: the same with INC added once before the first pixel and again after DEC, except where DEC leaves the error
    above 0: then DEC is added a second time instead of INC.
    tie: what an error of exactly 0 does (TIES)."""
    steps_at_0 = {"never": False, "always": True, "SIGN clear": not sign,
                  "SIGN clear or octant": not (sign and (xs > 0 if ymaj else ys > 0))}[tie]
    nx = ny = 0
    if three_d:
        err = signed(err + inc, 18)
    out = [(x, y, nx, ny, err)]
    for _ in range(n):
        minor = err > 0 or err == 0 and steps_at_0
        err = signed(err + (dec if minor else inc), 18)
        if minor and three_d:
            err = signed(err + (dec if err > 0 else inc), 18)
        if minor or not ymaj:
            x, nx = signed(x + xs, 13), nx + 1
        if minor or ymaj:
            y, ny = signed(y + ys, 15), ny + 1
        out.append((x, y, nx, ny, err))
    return out


def pixel_count(ln, count):
    n = ln["lnth"] & 0x7FFF
    if count == COUNTS[0] and not ln.get("last", True):
        return max(0, n - 1)
    if count == COUNTS[2] and ln.get("last", True):
        return n + 1
    return n


def walk_line(ln, tie, count=None, start=None):
    """The pixels a reading draws; without a count, those of LNTH and two more."""
    x, y = start or (ln["x"], ln["y"])
    n = (ln["lnth"] & 0x7FFF) + 2 if count is None else pixel_count(ln, count)
    return walk(signed(x, 13), signed(y, 15), signed(ln["err"], 18), ln["inc"], ln["dec"], ln["xs"], ln["ys"], ln["ymaj"],
                n, ln.get("mode", "3d") == "3d", tie, ln.get("sign", True))[:n]


def end_of(ln, tie, start=None):
    """The pixel the registers are left at: the last of LNTH, drawn or not (the first if LNTH is 0)."""
    return walk_line(ln, tie, None, start)[max(0, (ln["lnth"] & 0x7FFF) - 1)]


def visible(ln, x, y, size):
    sc = ln.get("scissor") or [0, size - 1, 0, size - 1]
    return sc[0] <= x <= sc[1] and sc[2] <= y <= sc[3]


def axis_steps(ln, how, i, nx, ny):
    """(X_INCs, Y_INCs) added before pixel i."""
    if how == "each axis":
        return nx, ny
    if how == "major axis only":
        return (0, ny) if ln["ymaj"] else (nx, 0)
    return i, 0


def interpolate(start, xi, yi, sx, sy):
    return (start + sx * xi + sy * yi) & 0x1FFFFFF


def colour(ln, how, i, nx, ny, d):
    """The 8-bit components of pixel i. d: the suite's default colours."""
    sx, sy = axis_steps(ln, how, i, nx, ny)
    if ln.get("tex"):
        t = ln["tex"]
        u, v = (((t["%s_START" % c] + sx * t.get("%s_XINC_START" % c, 0) + sy * t.get("%s_Y_INC" % c, 0)) >> 21) & 31 for c in "ST")
        return tuple(_expand(c, 5, "replicate") for c in (u, v, u ^ v))
    raw = [interpolate(s, x, y, sx, sy) >> 16 & 0x1FF
           for s, x, y in zip(ln.get("rgb", d["rgb"]), ln.get("x_inc", d["x_inc"]), ln.get("y_inc", d["y_inc"]))]
    return tuple(0 if v >= 0x180 else min(v, 255) for v in raw)


DEFAULT = dict(rgb=[0x400000, 0x500000, 0x600000], x_inc=[0x018000, 0, 0x008000], y_inc=[0, 0x00C000, 0x010000])


# ---------------------------------------------------------------- loading

class Image:
    def __init__(self, test, case, n, setup, after, px):
        self.test, self.case, self.n = test, case, n
        self.size, self.fmt, self.before = setup["size"], setup["format"], setup.get("before") or 0
        self.lines, self.after, self.px = setup["images"][n], after, px
        self.name = f"{case} #{n}"

    def drawn(self):
        """{(x, y): value} of the pixels that changed."""
        return {(i % self.size, i // self.size): v for i, v in enumerate(self.px) if v != self.before}


def pixels(results, name, fmt):
    path = os.path.join(results, "files", name + ".zlib")
    if not os.path.exists(path):
        return None
    with open(path, "rb") as f:
        data = zlib.decompress(f.read())
    return struct.unpack(f"<{len(data) // 4}I" if fmt == "8888" else f"<{len(data) // 2}H", data)


def images(results, data):
    out, stuck = [], []
    for (test, case), recs in data.items():
        if "setup" not in recs or "images" not in recs["setup"]["value"]:
            continue
        s = recs["setup"]["value"]
        for n in range(len(s["images"])):
            px = pixels(results, f"{test}_{case}_image{n}", s["format"])
            if px is None:
                stuck.append(f"{test} {case} #{n}")
            else:
                out.append(Image(test, case, n, s, recs[f"after {n}"]["value"], px))
    return out, stuck


# ---------------------------------------------------------------- fits

def geometry(im):
    """The (tie, count) readings whose pixels are the image's (single lines; polygon lines apart)."""
    got, ln = set(im.drawn()), im.lines[0]
    return [(t, c) for t in TIES for c in COUNTS
            if {(x, y) for x, y, *_ in walk_line(ln, t, c) if visible(ln, x, y, im.size)} == got]


def colours(im, reading):
    got, ln, fits = im.drawn(), im.lines[0], []
    pts = walk_line(ln, *reading)
    for how in STEPS:
        want = {}
        for i, (x, y, nx, ny, _) in enumerate(pts):
            if visible(ln, x, y, im.size):
                r, g, b = colour(ln, how, i, nx, ny, DEFAULT)
                want[x, y] = r << 16 | g << 8 | b
        if want == got:
            fits.append(how)
    return fits


def afterwards(im, reading):
    """Where the position, the error and the interpolators ended, against the walk: by pixel of LNTH."""
    ln, a = im.lines[0], im.after[0]
    pts = walk_line(ln, reading[0])
    last = max(0, (ln["lnth"] & 0x7FFF) - 1)

    def where(test):
        for name, i in (("last pixel", last), ("one after", last + 1), ("one before", last - 1)):
            if i >= 0 and test(pts[i]):
                return name
        return "elsewhere"

    def interpolators(p):
        nx, ny = p[2:4]
        want = {c + "_START": (v + nx * xi + ny * yi) & 0x1FFFFFF for c, v, xi, yi in zip(("RED", "GREEN", "BLUE"), *(
            ln.get(k, DEFAULT[k]) for k in ("rgb", "x_inc", "y_inc")))}
        want["Z_START"] = (ln.get("z_start", 0x4000000) + nx * ln.get("z_x_inc", 0x5000) + ny * ln.get("z_y_inc", 0x30000)) & 0x1FFFFFFF
        for c in "ST" if ln.get("tex") else "":
            t = ln["tex"]
            want[c + "_START"] = (t[c + "_START"] + nx * t[c + "_XINC_START"] + ny * t[c + "_Y_INC"]) & 0x3FFFFE0
        return all(a[k] == v for k, v in want.items())

    return (where(lambda p: p[:2] == (signed(a["DST_X"], 13), signed(a["DST_Y"], 15))),
            where(lambda p: p[4] == signed(a["DST_BRES_ERR"], 18)),
            where(interpolators) if ln.get("mode", "3d") == "3d" else "")


def dither(im, reading):
    """Which rule for the carry gives both lines of a dithered image."""
    fits = []
    for name in ("every pixel adds", "drawn pixels add", "DITHER_INIT restarts it per line", "DITHER_INIT restarts it per minor step",
                 "DITHER_INIT restarts it per pixel", "DITHER_INIT restarts it per row"):
        carry, want = [0, 0, 0], {}
        for ln in im.lines:
            pts = walk_line(ln, *reading)
            for i, (x, y, nx, ny, _) in enumerate(pts):
                px, py = pts[i - 1][:2] if i else (None, None)
                minor = i and ((x != px) if ln["ymaj"] else (y != py))
                if ln.get("init") and (name.endswith("per line") and i == 0 or name.endswith("per minor step") and (i == 0 or minor)
                                       or name.endswith("per pixel") or name.endswith("per row") and (i == 0 or y != py)):
                    carry = [0, 0, 0]
                v = colour(ln, "each axis", i, nx, ny, DEFAULT)
                m = [m_full(v[k], 5, k == 1) for k in range(3)]
                q = [min(31, (a + c) >> 4) for a, c in zip(m, carry)]
                ok = visible(ln, x, y, im.size)
                if ln.get("z"):
                    ok = ok and (ln["z_start"] + nx * ln["z_x_inc"] + ny * ln["z_y_inc"]) >> 12 < 0x4800
                if ok:
                    want[x, y] = q[0] << 10 | q[1] << 5 | q[2]
                if ok or name != "drawn pixels add":
                    carry = [(c + a) & 15 for c, a in zip(carry, m)]
        if {p: v for p, v in want.items() if v} == im.drawn():
            fits.append(name)
    return fits


def z_line(im, reading):
    got, ln = set(im.drawn()), im.lines[0]
    pts, fits = walk_line(ln, *reading), []
    for how in STEPS:
        want = set()
        for i, (x, y, nx, ny, _) in enumerate(pts):
            sx, sy = axis_steps(ln, how, i, nx, ny)
            if (ln["z_start"] + sx * ln["z_x_inc"] + sy * ln["z_y_inc"]) >> 12 < 0x4800:
                want.add((x, y))
        if want == got:
            fits.append(how)
    return fits


def polygon(im):
    """DST_POLYGON_EN: which pixels of the line are drawn."""
    ln, got, fits = im.lines[0], set(im.drawn()), []
    for tie in TIES:
        for count in COUNTS:
            pts = walk_line(ln, tie, count)
            body = [p[:2] for p in pts]
            before_step = {p[:2] for p, q in zip(pts, walk_line(ln, tie)[1:]) if q[3] != p[3]}
            runs = collections.OrderedDict()
            for p in body:
                runs.setdefault(p[1], []).append(p)
            first, last = {r[0] for r in runs.values()}, {r[-1] for r in runs.values()}
            for name, want in ((POLYGON, set(body) if ln["ymaj"] else before_step), ("the whole line", set(body)),
                               ("each row's first pixel", first), ("each row's last pixel", last),
                               ("each row's leftmost pixel", {min(r) for r in runs.values()}),
                               ("each row's rightmost pixel", {max(r) for r in runs.values()})):
                if want == got:
                    fits.append(f"{name} (0 steps {tie}; {count})")
    return fits


def pattern_of(results, data):
    """The 8 x 8 pattern as the fill laid it on the screen: pat[y % 8][x % 8] is True for foreground."""
    rec = data.get(("rage2_line_pattern_fill", None), {}).get("done")
    if not rec or rec["stuck"] is not None:
        return None, "no fill"
    px, n, x0, y0 = pixels(results, "rage2_line_pattern_fill_fill", "8888"), rec["size"], rec["x"], rec["y"]
    pat = [[None] * 8 for _ in range(8)]
    for y in range(y0, y0 + rec["height"]):
        for x in range(x0, x0 + rec["width"]):
            fg = px[y * n + x] == 0x00C0A080
            if pat[y % 8][x % 8] not in (None, fg):
                return None, "the fill doesn't repeat every 8 pixels"
            pat[y % 8][x % 8] = fg
    return pat, None


def pattern(im, pat, reading):
    """Readings of a mono pattern on the image's lines, and what the line looks like (F and B along it)."""
    px, n, fits = im.px, im.size, []
    pts, start = [], None
    for ln in im.lines:
        start = start if ln.get("go_on") else None
        pts.append([q[:2] for q in walk_line(ln, *reading, start=start)])
        start = end_of(ln, reading[0], start)[:2]
    text = " / ".join("".join({0x00C0A080: "F", 0x00203040: "B", im.before: "."}.get(px[y * n + x], "?") for x, y in p) for p in pts)
    flat = text.replace(" / ", "").replace(".", "B")
    if pat:
        bits = ["".join("F" if pat[r][c] else "B" for c in range(8)) for r in range(8)]
        if flat == "".join(bits[y % 8][x % 8] for p in pts for x, y in p):
            fits.append("by screen position")
        for r in range(8):
            for s in range(8):
                for name, seq in (("carried on", "".join(bits[r][(s + i) % 8] for i in range(len(flat)))),
                                  ("afresh each line", "".join(bits[r][(s + i) % 8] for p in pts for i in range(len(p))))):
                    if flat == seq and (name == "carried on" or len(pts) > 1):
                        fits.append(f"along the line, row {r} from column {s}" + (f", {name}" if len(pts) > 1 else ""))
    return fits, text


# ---------------------------------------------------------------- output

def tally(title, names, results, out):
    """results: [(group, image name, fits)]. A table of how many images each reading explains, by group."""
    groups = list(dict.fromkeys(g for g, _, _ in results))
    if not groups:
        return
    rows = []
    for g in groups:
        mine = [f for gg, _, f in results if gg == g]
        rows.append([g, str(len(mine))] + [str(sum(n in f for f in mine)) for n in names] + [str(sum(not f for f in mine))])
    heads = [n if isinstance(n, str) else f"0 steps {n[0]}; {n[1]}" for n in names]
    out += [f"## {title}\n", table(["lines", "of"] + heads + ["none fits"], rows), ""]
    odd = [name for _, name, f in results if not f]
    if odd:
        out += ["  none fits: " + ", ".join(odd[:12]) + (f", ... ({len(odd)})" if len(odd) > 12 else ""), ""]


def report(results, verbose=False):
    data = load(results)
    ims, stuck = images(results, data)
    out = []
    if stuck:
        out += ["Engine reset during: " + ", ".join(stuck), ""]
    plain = [im for im in ims if len(im.lines) == 1 and not im.lines[0].get("poly") and not im.lines[0].get("pattern")
             and not im.lines[0].get("z") and "bit31" not in im.case and "chain" not in im.case]
    geo = [(im, geometry(im)) for im in plain]
    readings = [(t, c) for t in TIES for c in COUNTS]
    grouped = []
    for im, f in geo:
        ln = im.lines[0]
        group = f"{im.test[len('rage2_line_'):]} {ln.get('mode', '3d')}" + ("" if ln.get("last", True) else ", no LAST_PEL")
        if im.test.endswith("octants") and not ln.get("sign", True):
            group += ", SIGN clear"
        grouped.append((group, im.name, f))
    totals = collections.Counter(r for _, f in geo for r in f)
    best = max(readings, key=lambda r: totals[r]) if geo else (TIES[0], COUNTS[0])
    shown = sorted((r for r in readings if totals[r]), key=lambda r: -totals[r])[:5] or readings[:1]
    tally("Pixels", shown, grouped, out)
    out += [f"The readings below use the one that explains most: an error of 0 steps {best[0]}; {best[1]} "
            f"({totals[best]} of {len(geo)}).\n"]
    fit3d = [im for im, f in geo if best in f and im.lines[0].get("mode", "3d") == "3d" and im.fmt == "8888"]
    tally("Colour and S/T", STEPS, [(im.test[len("rage2_line_"):], im.name, colours(im, best)) for im in fit3d], out)
    tally("Z along the line", STEPS, [("clip z", im.name, z_line(im, best)) for im in ims if im.case == "z"], out)
    rows = collections.Counter()
    for im, f in geo:
        if best in f:
            ln = im.lines[0]
            rows[(ln.get("mode", "3d"), "LAST_PEL" if ln.get("last", True) else "no LAST_PEL", *afterwards(im, best))] += 1
    if rows:
        rows = [list(k) + [str(v)] for k, v in sorted(rows.items())]
        out += ["## Registers after a line: at which pixel of LNTH\n",
                table(["mode", "", "DST_X/DST_Y", "DST_BRES_ERR", "colour, Z, S/T", "lines"], rows), ""]
    rows = []
    for im in ims:
        if im.test.endswith("length") and ("chain" in im.case or "bit31" in im.case):
            want, start = set(), None
            for ln in im.lines:
                want |= {p[:2] for p in walk_line(ln, *best, start=start)}
                start = end_of(ln, best[0], start)[:2]
            got = set(im.drawn())
            rows.append([im.name, "LAST_PEL" if im.lines[0].get("last", True) else "no LAST_PEL", str(len(got)),
                         "yes" if got == want else "nothing drawn" if not got else f"no ({len(got ^ want)} pixels off)"])
    if rows:
        out += ["## Carried on from the last pixel of the line before; LNTH bit 31\n",
                table(["image", "", "pixels", "as the walk"], rows), ""]
    names = ("every pixel adds", "drawn pixels add", "DITHER_INIT restarts it per line", "DITHER_INIT restarts it per minor step",
             "DITHER_INIT restarts it per row", "DITHER_INIT restarts it per pixel")
    tally("The dither carry along lines", names, [(im.case, im.name, dither(im, best)) for im in ims if im.fmt == "555"], out)
    poly = [(im, polygon(im)) for im in ims if im.lines[0].get("poly")]
    if poly:
        c = collections.Counter(n for _, f in poly for n in f)
        rows = [[n, str(k)] for n, k in c.most_common(8)] or [["no reading", "0"]]
        out += ["## DST_POLYGON_EN\n", table(["drawn", f"lines of {len(poly)}"], rows), ""]
        out += [f"  {im.name}: {'; '.join(f) or 'none fits'}" for im, f in poly if verbose or not f]
    pats = [im for im in ims if im.lines[0].get("pattern")]
    if pats:
        pat, why = pattern_of(results, data)
        out += ["## A mono pattern on lines\n"]
        if why:
            out.append(f"  screen pattern: {why}")
        else:
            out.append("  the fill's 8 x 8, rows from Y 0: " + " ".join("".join("F" if v else "B" for v in r) for r in pat))
        for im in pats:
            fits, text = pattern(im, pat, best)
            out += [f"  {im.name}: {text}", f"      {'; '.join(fits[:4]) or 'none fits'}"]
        out.append("")
    if verbose:
        out += ["## Every line\n"] + [f"  {im.test} {im.name}: " + ("; ".join(f"0 {t}, {c}" for t, c in f) or "none fits") for im, f in geo]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("results", nargs="+")
    ap.add_argument("-v", action="store_true")
    args = ap.parse_args()
    for path in args.results:
        if len(args.results) > 1:
            print(f"# {path}\n")
        print(report(path, args.v))


if __name__ == "__main__":
    main()
