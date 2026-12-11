#!/usr/bin/env python3
"""Convert macrun suite results (results/*.jsonl.gz from macrun's tools/suite.py) into replay data
for device-tests/rage2_macrun.py.

usage: tools/macrun_to_pcipoke.py RESULTS_DIR OUT_DIR [--code 0x206] [--groups g1,g2]

macrun ran the Mac OS 9 "ATI 3D Accelerator" extension against a fake chip and logged
every register write per RAVE call. This keeps one chip family's cases (default 0x206,
RAGE IIC: the closest the extension gets to a RAGE II+DVD, which it doesn't accept) and
writes OUT_DIR/<group>.jsonl.gz, one case per line:

  id, group, desc, bpp (draw context depth), ops (hex of packed records, see below),
  phases [[op index, RAVE call], ...], vram [[op index, VRAM offset, hex bytes], ...],
  surfaces [[offset, pitch in pixels, DP_PIX_WIDTH dst code], ...] (what to read back),
  skipped {register: count}, relocated (count)

ops records are 6 bytes, little-endian: u16 tag, u32 value. tag bits 9:0 = register byte
offset in block 0 (dword aligned), bit 12 = byte write (bits 11:10 = lane), bit 13 =
part of a cache-line burst (8 consecutive dword writes from HOST_DATA0 up, sent as one
block write).

Surfaces: every 640 px-or-wider destination of a trapezoid (DST_BRES_LNTH) or blit
(DST_HEIGHT_WIDTH) kick, and Z when the trapezoid has Z on. A blit whose top-left lies past
the end of VRAM is recorded where it lands instead: on the RAGE II+DVD (run 20261210-135032)
RenderEnd's copy to Y 6550, X 256 of the 0x1000 surface (byte 0x800000, from macrun's fake
window position) landed at 0x000000, i.e. the address wraps.

Changes made to the streams:
  - Writes below 0x100 are dropped, except HW_DEBUG: they are read-modify-writes of
    registers macrun's fake chip read as 0 (DAC_CNTL, CONFIG_STAT0, DAC_REGS), so the
    values would be wrong on a real card (CONFIG_STAT0 = 0x04 would change its memory
    type). MAME's run of the same extension leaves DAC_CNTL alone. Counted in "skipped".
  - VRAM offsets: macrun's fake card had 8 MB and its allocator starts at 3 MB and never
    frees, so back buffers, Z buffers and textures sit between 3 MB and about 4.4 MB.
    Offsets in [3 MB, 8 MB) move down by 2 MB (DST/SRC/Z_OFF_PITCH offset fields in
    units of 8 bytes; 0x1C0-0x1E4 and 0x378 hold byte offsets). The front buffer at
    0x1000 stays. Counted in "relocated".
"""
import argparse, glob, gzip, json, os, struct, sys

RELOC_FROM, RELOC_TO, RELOC_END = 0x300000, 0x100000, 0x800000
OFF_PITCH_REGS = {0x100, 0x148, 0x180}               # DST, Z, SRC _OFF_PITCH: bits 19:0 x 8 bytes
BYTE_OFFSET_REGS = set(range(0x1C0, 0x1E8, 4)) | {0x378}
KEEP_LOW = {0x07C}                                   # HW_DEBUG
DST_OFF_PITCH, Z_OFF_PITCH, Z_CNTL, DP_PIX_WIDTH = 0x100, 0x148, 0x14C, 0x2D0
DST_HEIGHT_WIDTH, DST_BRES_LNTH, DST_Y_X = 0x118, 0x120, 0x10C
MIN_SURFACE_PITCH = 640
VRAM_BYTES = 4 << 20
BYTES_PER_PIXEL = {2: 1, 3: 2, 4: 2, 5: 3, 6: 4}


def relocate(reg, value):
    """(new value, moved?)"""
    if reg in OFF_PITCH_REGS:
        off = (value & 0xFFFFF) * 8
        if RELOC_FROM <= off < RELOC_END:
            return (value & ~0xFFFFF) | ((off - (RELOC_FROM - RELOC_TO)) // 8), True
    elif reg in BYTE_OFFSET_REGS:
        if RELOC_FROM <= value < RELOC_END:
            return value - (RELOC_FROM - RELOC_TO), True
    return value, False


def convert_case(c):
    ops = bytearray()
    n = 0
    phases, vram, skipped, relocated = [], [], {}, 0
    state = {DST_OFF_PITCH: 0, Z_OFF_PITCH: 0, Z_CNTL: 0, DP_PIX_WIDTH: 0, DST_Y_X: 0}
    surfaces = {}

    def surface(reg_value, code, y_x=None):
        pitch = (reg_value >> 22) * 8
        if pitch < MIN_SURFACE_PITCH:
            return
        base = (reg_value & 0xFFFFF) * 8
        if y_x is not None:                     # a blit: where does its top-left land?
            bpp = BYTES_PER_PIXEL.get(code, 4)
            start = base + ((y_x & 0x7FFF) * pitch + ((y_x >> 16) & 0x3FFF)) * bpp
            if start >= VRAM_BYTES:
                base = start % VRAM_BYTES
        surfaces.setdefault((base, pitch, code), None)

    for ph in c['phases']:
        phases.append([n, ph['op']])
        for off, data in ph.get('vram', []):
            if isinstance(data, str):
                vram.append([n, off, data])
        writes = ph['writes']
        i = 0
        while i < len(writes):
            a, v, how = writes[i]
            if a < 0x100 and a not in KEEP_LOW:
                skipped['%03x' % a] = skipped.get('%03x' % a, 0) + 1
                i += 1
                continue
            if a >= 0x400:
                skipped['%03x' % a] = skipped.get('%03x' % a, 0) + 1
                i += 1
                continue
            v, moved = relocate(a, v)
            relocated += moved
            tag = a & 0x3FC
            if how.startswith('b') and how != 'burst':          # 'bN=XX': byte store to lane N
                lane = int(how[1])
                tag |= 0x1000 | (lane << 10)
                v = int(how[3:], 16)
            elif how == 'burst':
                tag |= 0x2000
            ops += struct.pack('<HI', tag, v & 0xFFFFFFFF)
            n += 1
            if a in state:
                state[a] = v
            if a in (DST_HEIGHT_WIDTH, DST_BRES_LNTH):
                code = state[DP_PIX_WIDTH] & 0xF
                surface(state[DST_OFF_PITCH], code, state[DST_Y_X] if a == DST_HEIGHT_WIDTH else None)
                if a == DST_BRES_LNTH and state[Z_CNTL] & 0x101:
                    surface(state[Z_OFF_PITCH], 0x3)            # 16-bit Z
            i += 1
    return {'id': c['id'], 'group': c['group'], 'desc': c.get('desc', ''), 'params': c.get('params'),
            'bpp': (c.get('params') or {}).get('bpp'), 'ops': ops.hex(), 'phases': phases, 'vram': vram,
            'surfaces': [list(s) for s in surfaces], 'skipped': skipped, 'relocated': relocated}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('results'); ap.add_argument('out')
    ap.add_argument('--code', type=lambda x: int(x, 0), default=0x206)
    ap.add_argument('--groups')
    o = ap.parse_args()
    os.makedirs(o.out, exist_ok=True)
    want = set(o.groups.split(',')) if o.groups else None
    index = {}
    for path in sorted(glob.glob(os.path.join(o.results, '*.jsonl.gz'))):
        group = os.path.basename(path).split('.')[0]
        if want and group not in want:
            continue
        cases = []
        for line in gzip.open(path, 'rt'):
            c = json.loads(line)
            if c.get('code') != o.code or not c.get('ok') or c.get('refused'):
                continue
            cases.append(convert_case(c))
        if not cases:
            continue
        with gzip.open(os.path.join(o.out, group + '.jsonl.gz'), 'wt') as f:
            for c in cases:
                f.write(json.dumps(c) + '\n')
        index[group] = [c['id'] for c in cases]
        ops = sum(len(c['ops']) // 12 for c in cases)
        print(f'{group:10} {len(cases):5} cases {ops:9} writes, '
              f'{sum(c["relocated"] for c in cases)} relocated, '
              f'{sum(sum(c["skipped"].values()) for c in cases)} skipped', flush=True)
    with open(os.path.join(o.out, 'index.json'), 'w') as f:
        json.dump({'code': o.code, 'groups': index}, f, indent=0)


if __name__ == '__main__':
    main()
