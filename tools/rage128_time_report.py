#!/usr/bin/env python3
"""Tables of a device-tests/rage128_3d_time.py or rage128_3d_dma_time.py run.

    tools/rage128_time_report.py RUN
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rage2_fields_report import table  # noqa: E402


def plain(v):
    """A logged value without the hex next to each number."""
    if isinstance(v, dict):
        return v["value"] if set(v) == {"value", "hex"} else {k: plain(x) for k, x in v.items()}
    return [plain(x) for x in v] if isinstance(v, list) else v


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    found = {}
    with open(os.path.join(sys.argv[1], "results.jsonl")) as f:
        for r in map(json.loads, f):
            found.setdefault(r["test"], {}).setdefault(str(r["case"]), {})[r["what"]] = plain(r["value"])
    clocks = found.get("r128_time_clocks", {})
    mhz = clocks.get("pll", {}).get("clocks, MHz", {})
    engine, memory = mhz.get("engine"), mhz.get("memory")
    print(f"engine {engine} MHz, memory {memory} MHz, a line {clocks.get('pll', {}).get('line, us', 0):.3f} us")
    for case in ("nops", "registers"):
        if "time" in clocks.get(case, {}):
            print(f"{case}: {clocks[case]['time']['us a dword']:.3f} us a dword")

    def rows(test, make):
        return [[case, *make(got["time"])] for case, got in found.get(test, {}).items() if "time" in got]

    def per(us, n, clock):
        return f"{us * clock / n:.2f}" if clock else ""

    size = 640 * 480
    for test in ("r128_time_fill", "r128_time_2d"):
        print("\n" + table(["640x480", "Mpixels/s", "us", "engine clocks a pixel", "memory clocks a pixel"],
                           rows(test, lambda v: [f"{v['Mpixels/s']:.1f}", f"{v['us']:.0f}", per(v["us"], size, engine), per(v["us"], size, memory)])))
    print("\n" + table(["triangles", "pixels", "us each", "pixels alone, us", "besides, us", "engine clocks"], rows("r128_time_shape", lambda v: [
        f"{v['pixels']:g}", f"{v['us a triangle']:.2f}", f"{v['us for the pixels alone']:.2f}", f"{v['us a triangle'] - v['us for the pixels alone']:.2f}",
        per(v["us a triangle"], 1, engine)])))
    print("\n" + table(["lines and points", "pixels", "us each", "engine clocks"], rows("r128_time_line", lambda v: [
        str(v["pixels"]), f"{v['us each']:.2f}", per(v["us each"], 1, engine)])))
    state = found.get("r128_time_state", {})

    def besides(case, v):
        base = state.get(case.split("-")[0] + "-nothing", {}).get("time")
        return f"{v['us each'] - base['us each']:+.2f}" if base else ""

    print("\n" + table(["written before a rectangle", "us each", "against nothing"],
                       [[case, f"{got['time']['us each']:.2f}", besides(case, got["time"])] for case, got in state.items() if "time" in got]))
    print("\n" + table(["between textured triangles", "us each", "engine clocks", "triangles"], rows("r128_time_change", lambda v: [
        f"{v['us each']:.2f}", per(v["us each"], 1, engine), str(v["triangles"][1])])))
    print("\n" + table(["scene", "ms", "draws", "dwords", "pieces timed"], rows("r128_time_scene", lambda v: [
        f"{v['ms']:.1f}", str(v["draws"]), str(v["dwords"]), f"{v['pieces timed']} of {v['of']}"])))
    dma = [[case, *(f"{got['time'][k]['ms']:.2f}" for k in ("whole", "no uploads", "uploads", "bus")), f"{got['time']['whole']['ms'] - got['time']['no uploads']['ms']:.2f}",
            f"{got['time']['bus']['MB/s']:.0f}", f"{4 * got['scene']['upload dwords'] / 1024:.0f}", f"{4 * got['time']['whole']['dwords'] / 1024:.0f}"]
           for case, got in found.get("r128_time_dma", {}).items() if "time" in got]
    if dma:
        print("\n" + table(["fetched by the card", "whole, ms", "no uploads", "uploads", "bus alone", "uploads add", "bus, MB/s", "uploads, KB", "all, KB"], dma))


if __name__ == "__main__":
    main()
