#!/usr/bin/env python3
"""Turn a mach64_bios_run.py capture into a replay table for _boot.py.

usage: tools/mach64_bios_replay.py bios_init.jsonl [TITLE] > device-tests/_mach64_<chip>_bios_init.py

The BIOS's POST, as captured, is split into three parts:

  PRE       every register write before memory sizing starts (the first byte-0
            write to MEM_CNTL that sets a size code): PLLs, DLL, SGRAM mode set,
            the core registers, engine reset pulses
  MEM_INIT  the block the BIOS runs after setting up each memory configuration
            and before testing it (RAGE II+DVD: PLL_GEN_CNTL, DLL calibration,
            GEN_TEST_CNTL, the SGRAM mode-set sequence on EXT_MEM_CNTL byte 0;
            RAGE IIC: nothing)
  POST      the few writes after sizing that a non-VGA setup still wants
            (BUS_CNTL byte 3, CONFIG_CNTL byte 0, CONFIG_STAT0 byte 0)

SIZING_TRIES lists the configurations the BIOS tested, in its order (size
code, and whichever of MEM_ADDR_CONFIG, HW_DEBUG byte 2 and EXT_MEM_CNTL byte 3
it varied). Sizing itself is done by _boot.py on the card, trying them in that
order (the capture's sizing ran without VRAM behind it). DAC_REGS (palette) and VGA port writes are left out.

Delays: the capture's 8254 runs one tick per instruction and the BIOS times its
waits with it, so an instruction gap of N between writes is about N / 1.19318 us
of real time. Gaps over GAP_INSTRUCTIONS become delays, with MARGIN added, capped
at MAX_DELAY_US: the BIOS's real waits are about 30 ms (PLLs) and 10 ms (DLL,
SGRAM); longer gaps are other work (clearing VGA memory, a mode set).
"""
import json, math, sys

GAP_INSTRUCTIONS = 2000
MARGIN = 1.25
MAX_DELAY_US = 50000
PIT_HZ = 1193182

MEM_CNTL, EXT_MEM_CNTL, MEM_VGA_WP_SEL = 0xB0, 0xAC, 0xB4
MEM_ADDR_CONFIG, HW_DEBUG = 0x34, 0x7C
POST_KEEP = {(0xA0, 3), (0xDC, 0), (0xE4, 0)}       # (register, byte) kept after sizing


def load(path):
    out = []
    for line in open(path):
        e = json.loads(line)
        if e[0] == 'out':
            out.append(e)                          # ['out', offset, value, width, icount]
    return out


def table(events):
    ops, last = [], None
    for _, off, value, width, icount in events:
        delay = 0
        if last is not None and icount - last > GAP_INSTRUCTIONS:
            delay = min(MAX_DELAY_US, math.ceil((icount - last) * 1e6 / PIT_HZ * MARGIN))
        ops.append((delay, off, width, value))
        last = icount
    return ops


SIZING_REGS = {MEM_CNTL: "mem_cntl", MEM_ADDR_CONFIG: "mem_addr_config", HW_DEBUG + 2: "hw_debug_byte2",
               EXT_MEM_CNTL + 3: "ext_mem_cntl_byte3"}


def _sizing_write(e):
    """(name, value) if event e writes one of the sizing registers, else None. MEM_ADDR_CONFIG is
    taken as its low word; the byte registers also count when written as the low byte of a word."""
    off, value, width = e[1], e[2], e[3]
    name = SIZING_REGS.get(off)
    if not name:
        return None
    if off == MEM_ADDR_CONFIG:
        return name, value & 0xFFFF
    return name, value & 0xFF


def sizing_tries(ev, cut, end):
    """The memory configurations the BIOS tested, in its order: at each run of VGA page selects
    (its memory test), the values last written to the sizing registers (MEM_CNTL byte 0,
    MEM_ADDR_CONFIG low word, HW_DEBUG byte 2, EXT_MEM_CNTL byte 3), starting from what was
    written before sizing. A register the BIOS doesn't vary between tries is None in every try."""
    state = {}
    for e in ev[:cut]:
        w = _sizing_write(e)
        if w:
            state[w[0]] = w[1]
    tries, in_test = [], False
    for i in range(cut, len(ev)):
        e = ev[i]
        w = _sizing_write(e)
        if w:
            state[w[0]] = w[1]
            in_test = False
        elif e[1] & ~3 == MEM_VGA_WP_SEL:
            if not in_test and (not tries or tries[-1] != state):
                tries.append(dict(state))
            in_test = True
        elif i > end and e[1] & ~3 not in (MEM_VGA_WP_SEL, MEM_VGA_WP_SEL + 4):
            break                          # past the last size code's test: sizing is over
    varied = {n for n in SIZING_ORDER if len({t.get(n) for t in tries}) > 1}
    return [tuple(t.get(n) if n in varied else None for n in SIZING_ORDER) for t in tries]


SIZING_ORDER = ("mem_cntl", "mem_addr_config", "hw_debug_byte2", "ext_mem_cntl_byte3")


def main():
    title = sys.argv[2] if len(sys.argv) > 2 else "mach64 GT-B"
    ev = [e for e in load(sys.argv[1]) if not 0xC0 <= e[1] < 0xC4]
    # sizing starts at the first byte write to MEM_CNTL whose high nibble is 0xB (byte 0 with a size code)
    cut = next(i for i, e in enumerate(ev) if e[1] == MEM_CNTL and e[3] == 1 and e[2] & 0xF0 == 0xB0)
    end = max(i for i, e in enumerate(ev) if e[1] == MEM_CNTL and e[3] == 1 and e[2] & 0xF0 == 0xB0)
    pre = ev[:cut]
    # MEM_INIT: what the BIOS writes after setting up each try and before testing it, other than the
    # sizing registers themselves (the RAGE II+DVD redoes PLL_GEN_CNTL, DLL calibration and the SGRAM
    # mode set; the RAGE IIC writes nothing there)
    page = next(i for i in range(cut, len(ev)) if ev[i][1] & ~3 == MEM_VGA_WP_SEL)
    mem_init = [e for e in ev[cut + 1:page] if e[1] not in SIZING_REGS]
    # POST: after sizing (the last memory-init write if the BIOS redoes the init per try, else the
    # last size code), the few writes a non-VGA set-up still wants
    last = max([end] + [i for i, e in enumerate(ev) if e[1] == EXT_MEM_CNTL and i > cut])
    post = [e for e in ev[last + 1:] if (e[1] & ~3, e[1] & 3) in POST_KEEP and e[3] == 1]
    tries = sizing_tries(ev, cut, max(end, last))

    w = sys.stdout.write
    w(f'"""{title} BIOS POST register writes, for _boot.py.\n\n'
      'Generated by tools/mach64_bios_replay.py from a tools/mach64_bios_run.py capture of the card\'s\n'
      'own BIOS. Do not edit; regenerate.\n\n'
      'Entries are (delay_us before the write, I/O BAR offset, width, value). PLL registers are\n'
      'written through CLOCK_CNTL bytes 1 (index << 2 | write enable) and 2 (data), as the BIOS does.\n'
      '"""\n\n')
    w('# Memory sizing: the configurations the BIOS tested, in its order, as (MEM_CNTL byte 0,\n'
      '# MEM_ADDR_CONFIG low word, HW_DEBUG byte 2, EXT_MEM_CNTL byte 3); None = the BIOS doesn\'t vary it,\n'
      '# leave it as PRE left it. Each try is written, then MEM_INIT, then memory is tested.\n'
      'SIZING_TRIES = [\n')
    for t in tries:
        w('    (' + ', '.join('None' if v is None else f'{v:#x}' for v in t) + '),\n')
    w(']\n\n')
    for name, part in (('PRE', pre), ('MEM_INIT', mem_init), ('POST', post)):
        w(f'{name} = [\n')
        for delay, off, width, value in table(part):
            w(f'    ({delay}, {off:#05x}, {width}, {value:#x}),\n')
        w(']\n\n')


if __name__ == '__main__':
    main()
