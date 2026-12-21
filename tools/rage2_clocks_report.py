#!/usr/bin/env python3
"""The clocks a device-tests/rage2_clocks.py run measured, card by card.

    tools/rage2_clocks_report.py RUN...

RUN is a run's directory (every card in it is reported) or one card's. "by the registers" takes the PLL registers
with a 14.318 MHz crystal, "with the measured crystal" the same dividers with the crystal the frames gave. The
engine's own speed shows in the walk: pixels a second, and pixels per clock if the engine runs from its own clock
or from the memory's. Cards of one design should need the same clocks per pixel, so the column that agrees between
them names the clock the engine really runs from.
"""
import argparse
import glob
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from rage2_fields_report import load, table  # noqa: E402

NOMINAL = 14.31818
POST = (1, 2, 4, 8, 3, 5, 6, 12)                # the VCLK post dividers (atyfb)
MCLK_POST = {0: 1, 1: 2, 2: 4, 3: 8, 4: 3}      # PLL_GEN_CNTL 6:4 and PLL_EXT_CNTL 2:0


def clocks(pll, ref=NOMINAL):
    """(engine, memory, VCLK 0) in MHz from the PLL registers; None for a source other than the PLLs."""
    vco = lambda fb: 2 * ref * fb / pll[0x02]    # noqa: E731
    memory = MCLK_POST.get(pll[0x0B] & 7)
    source = pll[0x03] >> 4 & 7
    if source == 6:                              # SCLK: SCLK_FB_DIV and SPLL_CNTL2's post divider (bits 6:4)
        engine = vco(pll[0x15]) / (1 << (pll[0x17] >> 4 & 3))
    else:
        engine = MCLK_POST.get(source) and vco(pll[0x04]) / MCLK_POST[source]
    vclk = vco(pll[0x07]) / POST[pll[0x06] & 3 | pll[0x0B] >> 2 & 4]
    return engine, memory and vco(pll[0x04]) / memory, vclk


def frame_rate(times, guess=59.94):
    """Frames a second, from times whole numbers of frames after the first: each gives the next one's count."""
    for t in times:
        guess = round(t * guess) / t
    return guess


def slope(points):
    """Least squares: (seconds a row, the largest distance from the line in seconds)."""
    n = len(points)
    mx, my = sum(x for x, _ in points) / n, sum(y for _, y in points) / n
    k = sum((x - mx) * (y - my) for x, y in points) / sum((x - mx) ** 2 for x, _ in points)
    return k, max(abs(y - my - k * (x - mx)) for x, y in points)


def card(path):
    data = load(path)
    out = {"name": os.path.basename(path.rstrip("/"))}
    pll = next((r["pll"]["value"] for r in data.values() if "pll" in r), None)
    out["pll"] = pll
    crystal, walk = data.get(("rage2_clock_crystal", None), {}), data.get(("rage2_clock_walk", None), {})
    if pll and "frames" in crystal:
        f = crystal["frames"]
        out["vclk"] = frame_rate(f["value"]) * f["frame_clocks"] / 1e6
        out["crystal"] = NOMINAL * out["vclk"] / clocks(crystal["pll"]["value"])[2]
    if "walk" in walk:
        k, out["off"] = slope(walk["walk"]["value"])
        out["rate"] = walk["walk"]["row_pixels"] / k / 1e6
    return out


def mhz(v, digits=2):
    return "" if v is None else f"{v:.{digits}f}"


def report(cards):
    out, rows = [], []
    for c in cards:
        if not c["pll"]:
            out.append(f"{c['name']}: no PLL registers in this run")
            continue
        engine, memory, _ = clocks(c["pll"])
        me, mm, _ = clocks(c["pll"], c["crystal"]) if "crystal" in c else (None, None, None)
        c["engine"], c["memory"] = me or engine, mm or memory
        rows.append([c["name"], mhz(engine), mhz(memory), mhz(c.get("crystal"), 4) or "not measured", mhz(me), mhz(mm)])
    out += ["## Clocks, MHz\n", table(["card", "engine by the registers", "memory by the registers", "crystal measured",
                                       "engine with the measured crystal", "memory with the measured crystal"], rows), ""]
    walked = [c for c in cards if "rate" in c and c.get("engine")]
    if walked:
        out += ["## The engine's walk\n", table(
            ["card", "million pixels a second", "ns a pixel", "pixels per engine clock", "pixels per memory clock", "worst fit, ms"],
            [[c["name"], f"{c['rate']:.3f}", f"{1000 / c['rate']:.3f}", f"{c['rate'] / c['engine']:.4f}",
              f"{c['rate'] / c['memory']:.4f}", f"{c['off'] * 1000:.2f}"] for c in walked]), ""]
    if len(walked) > 1:
        a, b = sorted(walked, key=lambda c: c["rate"])[::len(walked) - 1]
        out += [f"{b['name']} walks {b['rate'] / a['rate']:.4f} times as fast as {a['name']}; engine clocks "
                f"{b['engine'] / a['engine']:.4f}, memory clocks {b['memory'] / a['memory']:.4f}.", ""]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("runs", nargs="+")
    for path in ap.parse_args().runs:
        dirs = [path] if os.path.exists(os.path.join(path, "results.jsonl")) else sorted(
            os.path.dirname(f) for f in glob.glob(os.path.join(path, "*", "results.jsonl")))
        if not dirs:
            sys.exit(f"{path}: no results")
        print(report([card(d) for d in dirs]))


if __name__ == "__main__":
    main()
