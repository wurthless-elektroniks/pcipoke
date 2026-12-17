#!/usr/bin/env python3
"""Run a mach64 PCI video BIOS's POST entry in Unicorn and log every I/O access.

usage: tools/mach64_bios_run.py rom.bin results.jsonl out.jsonl [--max=N] [--trace]
       (pip install unicorn; rom.bin and results.jsonl from a mach64_dump run)

Writes out.jsonl (every I/O event, then the final register, PLL and config state)
and out.txt (the mach64 register and PLL writes, readable).

Limits: there is no VRAM behind the VGA window, so the BIOS's memory sizing
(MEM_VGA_WP_SEL/RP_SEL paging) sees every page alias and settles on the smallest
size; measure the size on the card instead. The 8254 timer runs one tick per
instruction, INT 15h waits return at once, and status registers are idle.

The card is modelled from a pcipoke mach64_dump run (results.jsonl): config space,
BARs and the block 0 / PLL power-on values. I/O to the card's block I/O BAR, the
legacy mach64 ports and the VGA ports is logged in order; reads of the mach64
register file return what was last written (power-on value before that), with a
few registers given live behaviour (status bits, vertical line counter).
"""
import json, struct, sys, collections
from unicorn import *
from unicorn.x86_const import *

ROMSEG = 0xC000
STUB = 0x0500            # far return target: HLT
args = [a for a in sys.argv[1:] if not a.startswith('--')]
MAXI = int(next((a.split('=')[1] for a in sys.argv if a.startswith('--max=')), 200_000_000))
TRACE = '--trace' in sys.argv
rom = open(args[0], 'rb').read()
img = rom[:rom[2] * 512]

# ---------------------------------------------------------------- card model from the dump
res = [json.loads(l) for l in open(args[1])]
def rv(what, case=None):
    for r in res:
        if r['what'] == what and (case is None or r['case'] == case):
            return r['value']['value'] if isinstance(r['value'], dict) and 'value' in r['value'] else r['value']
cfgd = next(r['value'] for r in res if r['what'] == 'config dwords')
cfg = bytearray(256)
for k, v in cfgd.items():
    struct.pack_into('<I', cfg, int(k, 16), v['value'])
BAR_SIZES = {0x10: 16 << 20, 0x14: 256, 0x18: 4096, 0x30: 128 << 10}
bar_probe = {}
regs = {}
for r in res:
    if r['test'] == 'mach64_dump_regs' and r['case'] == 'block0' and 'offset' in r:
        regs[r['offset']['value']] = r['value']['value']
pll = [0] * 16
for r in res:
    if r['test'] == 'mach64_dump_regs' and r['case'] == 'pll' and 'index' in r and r['index']['value'] < 16:
        pll[r['index']['value']] = r['value']['value']
IOBASE = struct.unpack_from('<I', cfg, 0x14)[0] & ~3
BUSDEVFN = (1, 4, 0)
DEVFN = (BUSDEVFN[1] << 3) | BUSDEVFN[2]

log = []
icount = 0
vline = 0
vga = collections.defaultdict(int)

def cfg_read(off, width):
    if off in bar_probe and width == 4:
        return bar_probe.pop(off)
    return int.from_bytes(cfg[off:off + width], 'little')

def cfg_write(off, value, width):
    log.append(('cfgw', off, value, width, icount))
    if width == 4 and off in BAR_SIZES and (value & 0xFFFFF800) == 0xFFFFF800 | (value & 0x7FF) and value >> 11 == 0x1FFFFF:
        size = BAR_SIZES[off]
        cur = struct.unpack_from('<I', cfg, off)[0]
        bar_probe[off] = ((~(size - 1)) & 0xFFFFFFFF) | (cur & (1 if off == 0x14 else 0))
        return
    if off == 0x30 and width == 4:
        value = (value & 0xFFFE0001) or 0
    cfg[off:off + width] = value.to_bytes(width, 'little')

def reg_read(off):
    """mach64 block 0 register (byte offset, dword aligned)."""
    global vline
    if off == 0x90:                      # CLOCK_CNTL: data byte from the PLL
        w = regs.get(0x90, 0)
        return (w & 0xFF00FFFF) | (pll[(w >> 10) & 0xF] << 16)
    if off == 0x10:                      # CRTC_VLINE_CRNT_VLINE: count lines
        vline = (vline + 1) % 525
        return vline << 16
    if off == 0x338:                     # GUI_STAT: idle, FIFO empty
        return 0
    if off == 0x310:                     # FIFO_STAT
        return 0
    return regs.get(off, 0)

def reg_write(off, value, mask):
    old = regs.get(off, 0)
    new = (old & ~mask) | (value & mask)
    if off == 0x90 and mask & 0x00FF0000:        # PLL data byte with write enable
        idx = (new >> 10) & 0xF
        if new & 0x200:
            pll[idx] = (new >> 16) & 0xFF
    regs[off] = new

def port_in(port, size):
    if 0xCFC <= port <= 0xCFF:
        addr = struct.unpack('<I', bytes(regs_cf8))[0]
        v = cfg_read((addr & 0xFC) + (port - 0xCFC), size) if (addr >> 8) & 0xFFFF == (BUSDEVFN[0] << 8 | DEVFN) and addr & 0x80000000 else (1 << 8 * size) - 1
        log.append(('cfgr', (addr & 0xFC) + port - 0xCFC, v, size, icount))
        return v
    if 0xCF8 <= port <= 0xCFB:
        return int.from_bytes(bytes(regs_cf8)[port - 0xCF8:port - 0xCF8 + size], 'little')
    if IOBASE <= port < IOBASE + 0x100:
        off = port - IOBASE
        w = reg_read(off & ~3)
        v = (w >> 8 * (off & 3)) & ((1 << 8 * size) - 1)
        log.append(('in', off, v, size, icount))
        return v
    if port == 0x3DA or port == 0x3BA:          # input status 1: toggle retrace bits
        vga['st'] ^= 0x09
        log.append(('vin', port, vga['st'], size, icount))
        return vga['st']
    if 0x3B0 <= port <= 0x3DF or port in (0x1CE, 0x1CF, 0x46E8, 0x102, 0x3C3):
        v = vga[('p', port)]
        if port in (0x3B5, 0x3D5): v = vga[('crtc', vga[('p', port - 1)])]
        if port == 0x3C5: v = vga[('seq', vga[('p', 0x3C4)])]
        if port == 0x3CF: v = vga[('gc', vga[('p', 0x3CE)])]
        if port == 0x1CF: v = vga[('ati', vga[('p', 0x1CE)])]
        log.append(('vin', port, v, size, icount))
        return v & ((1 << 8 * size) - 1)
    # sparse legacy mach64 ports: 0x2EC + (n << 10), n = dword index for the first 32 regs
    if (port & 0x3FC) == 0x2EC:
        n = port >> 10
        log.append(('sin', port, 0, size, icount))
        return 0
    if port == 0x40:                       # 8254 channel 0, latched: low byte then high byte
        if not pit['bytes']:
            pit['bytes'] = list(((0x10000 - icount * PIT_PER_INSN) & 0xFFFF).to_bytes(2, 'little'))
        return pit['bytes'].pop(0)
    if port == 0x61:                       # port B: refresh toggle bit 4 flips
        pit['b'] ^= 0x10
        return pit['b']
    log.append(('xin', port, 0, size, icount))
    return 0

def port_out(port, size, value):
    if 0xCF8 <= port <= 0xCFB:
        regs_cf8[port - 0xCF8:port - 0xCF8 + size] = value.to_bytes(size, 'little')
        return
    if 0xCFC <= port <= 0xCFF:
        addr = struct.unpack('<I', bytes(regs_cf8))[0]
        if (addr >> 8) & 0xFFFF == (BUSDEVFN[0] << 8 | DEVFN) and addr & 0x80000000:
            cfg_write((addr & 0xFC) + port - 0xCFC, value, size)
        else:
            log.append(('cfgw-other', addr, value, size, icount))
        return
    if IOBASE <= port < IOBASE + 0x100:
        off = port - IOBASE
        log.append(('out', off, value, size, icount))
        sh = 8 * (off & 3)
        reg_write(off & ~3, value << sh, ((1 << 8 * size) - 1) << sh)
        return
    if 0x3B0 <= port <= 0x3DF or port in (0x1CE, 0x1CF, 0x46E8, 0x102, 0x3C3):
        log.append(('vout', port, value, size, icount))
        if size == 2:
            port_out(port, 1, value & 0xFF); port_out(port + 1, 1, value >> 8)
            log.pop(); log.pop()
            return
        vga[('p', port)] = value
        if port in (0x3B5, 0x3D5): vga[('crtc', vga[('p', port - 1)])] = value
        if port == 0x3C5: vga[('seq', vga[('p', 0x3C4)])] = value
        if port == 0x3CF: vga[('gc', vga[('p', 0x3CE)])] = value
        if port == 0x1CF: vga[('ati', vga[('p', 0x1CE)])] = value
        return
    if (port & 0x3FC) == 0x2EC:
        log.append(('sout', port, value, size, icount))
        return
    if port == 0x80:
        log.append(('post', port, value, size, icount)); return
    if port == 0x43:
        pit['bytes'] = []
        return
    log.append(('xout', port, value, size, icount))

regs_cf8 = bytearray(4)
pit = {'bytes': [], 'b': 0}
PIT_PER_INSN = 1          # 1.19 MHz ticks per emulated instruction (about a 1 GHz-ish... it only has to move)

# ---------------------------------------------------------------- machine
mu = Uc(UC_ARCH_X86, UC_MODE_16)
mu.mem_map(0, 0x110000)
mu.mem_write(ROMSEG << 4, img)
mu.mem_write(STUB, b'\xF4')
# BIOS data area basics
bda = 0x400
mu.mem_write(bda + 0x10, struct.pack('<H', 0x0021))     # equipment: colour 80x25? (bits 5:4 = 10)
mu.mem_write(bda + 0x13, struct.pack('<H', 640))
mu.mem_write(bda + 0x63, struct.pack('<H', 0x3D4))
# IVT: point every vector at an IRET stub at F000:FF53
mu.mem_write(0xFFF53, b'\xCF')
for v in range(256):
    mu.mem_write(4 * v, struct.pack('<HH', 0xFF53, 0xF000))

def iret_to(uc, cs, ip):
    pass

def hook_intr(uc, intno, user):
    ip = uc.reg_read(UC_X86_REG_IP); cs = uc.reg_read(UC_X86_REG_CS)
    ax = uc.reg_read(UC_X86_REG_AX)
    vec_ip, vec_cs = struct.unpack('<HH', uc.mem_read(4 * intno, 4))
    if vec_cs == ROMSEG:                 # the ROM's own handler: vector to it like a CPU would
        sp = uc.reg_read(UC_X86_REG_SP); ss = uc.reg_read(UC_X86_REG_SS)
        fl = uc.reg_read(UC_X86_REG_FLAGS)
        sp = (sp - 6) & 0xFFFF
        uc.mem_write((ss << 4) + sp, struct.pack('<HHH', ip, cs, fl & 0xFFFF))
        uc.reg_write(UC_X86_REG_SP, sp)
        uc.reg_write(UC_X86_REG_CS, vec_cs); uc.reg_write(UC_X86_REG_IP, vec_ip)
        log.append(('int', intno, ax, 0, icount))
        return
    log.append(('int-host', intno, ax, 0, icount))
    if intno == 0x1A and (ax >> 8) == 0xB1:
        fn = ax & 0xFF
        def ok(): uc.reg_write(UC_X86_REG_AX, uc.reg_read(UC_X86_REG_AX) & 0x00FF); clc()
        def clc(): uc.reg_write(UC_X86_REG_EFLAGS, uc.reg_read(UC_X86_REG_EFLAGS) & ~1)
        bdf = (BUSDEVFN[0] << 8) | DEVFN
        if fn == 0x01:
            uc.reg_write(UC_X86_REG_EDX, 0x20494350)        # ' ICP' = "PCI "
            uc.reg_write(UC_X86_REG_AX, 0x0001); uc.reg_write(UC_X86_REG_BX, 0x0210)
            uc.reg_write(UC_X86_REG_CX, 0x0001); clc(); return
        if fn == 0x02:
            dev = uc.reg_read(UC_X86_REG_CX); ven = uc.reg_read(UC_X86_REG_DX); idx = uc.reg_read(UC_X86_REG_SI)
            if (ven, dev) == struct.unpack_from('<HH', cfg, 0) and idx == 0:
                uc.reg_write(UC_X86_REG_BX, bdf); ok()
            else:
                uc.reg_write(UC_X86_REG_AX, (0x86 << 8) | (ax & 0xFF)); uc.reg_write(UC_X86_REG_EFLAGS, uc.reg_read(UC_X86_REG_EFLAGS) | 1)
            return
        if fn == 0x03:
            cls = uc.reg_read(UC_X86_REG_ECX) & 0xFFFFFF; idx = uc.reg_read(UC_X86_REG_SI)
            if cls == 0x030000 and idx == 0:
                uc.reg_write(UC_X86_REG_BX, bdf); ok()
            else:
                uc.reg_write(UC_X86_REG_AX, (0x86 << 8) | (ax & 0xFF)); uc.reg_write(UC_X86_REG_EFLAGS, uc.reg_read(UC_X86_REG_EFLAGS) | 1)
            return
        if fn in (0x08, 0x09, 0x0A, 0x0B, 0x0C, 0x0D):
            bx = uc.reg_read(UC_X86_REG_BX); di = uc.reg_read(UC_X86_REG_DI)
            if bx != bdf:
                if fn <= 0x0A:
                    uc.reg_write({0x08: UC_X86_REG_CL, 0x09: UC_X86_REG_CX, 0x0A: UC_X86_REG_ECX}[fn], 0xFFFFFFFF & ((1 << 8 * {8: 1, 9: 2, 10: 4}[fn]) - 1))
                ok(); return
            if fn <= 0x0A:
                w = {8: 1, 9: 2, 10: 4}[fn]
                v = cfg_read(di, w)
                log.append(('cfgr', di, v, w, icount))
                uc.reg_write({8: UC_X86_REG_CL, 9: UC_X86_REG_CX, 10: UC_X86_REG_ECX}[fn], v)
            else:
                w = {0xB: 1, 0xC: 2, 0xD: 4}[fn]
                v = uc.reg_read({0xB: UC_X86_REG_CL, 0xC: UC_X86_REG_CX, 0xD: UC_X86_REG_ECX}[fn])
                cfg_write(di, v, w)
            ok(); return
        uc.reg_write(UC_X86_REG_AX, (0x81 << 8) | (ax & 0xFF))
        uc.reg_write(UC_X86_REG_EFLAGS, uc.reg_read(UC_X86_REG_EFLAGS) | 1)
        return
    if intno == 0x15 and (ax >> 8) == 0x86:              # wait: return at once
        uc.reg_write(UC_X86_REG_EFLAGS, uc.reg_read(UC_X86_REG_EFLAGS) & ~1)
        return
    # anything else: behave like an IRET stub (no change)

def hook_in(uc, port, size, user):
    return port_in(port, size)

def hook_out(uc, port, size, value, user):
    port_out(port, size, value)

def hook_code(uc, addr, size, user):
    global icount
    icount += 1
    if TRACE and icount < 2000:
        print('%05x' % addr)
    if icount >= MAXI:
        uc.emu_stop()

mu.hook_add(UC_HOOK_INTR, hook_intr)
mu.hook_add(UC_HOOK_INSN, hook_in, None, 1, 0, UC_X86_INS_IN)
mu.hook_add(UC_HOOK_INSN, hook_out, None, 1, 0, UC_X86_INS_OUT)
mu.hook_add(UC_HOOK_CODE, hook_code)

# BIOS 40h:12h style timer tick at 46Ch advances so timeouts expire
tick = [0]
def hook_mem_read(uc, access, addr, size, value, user):
    if 0x46C <= addr < 0x470:
        tick[0] += 1
        uc.mem_write(0x46C, struct.pack('<I', tick[0] // 4))
mu.hook_add(UC_HOOK_MEM_READ, hook_mem_read, None, 0x46C, 0x46F)

# call C000:0003 far, with AX = bus/devfn as PCI 2.1 BIOSes pass it
ss, sp = 0x7000, 0xFFF0
mu.reg_write(UC_X86_REG_SS, ss)
mu.mem_write((ss << 4) + sp - 4, struct.pack('<HH', STUB, 0))
mu.reg_write(UC_X86_REG_SP, sp - 4)
mu.reg_write(UC_X86_REG_AX, (BUSDEVFN[0] << 8) | DEVFN)
mu.reg_write(UC_X86_REG_DS, 0x0040)
mu.reg_write(UC_X86_REG_ES, 0)
mu.reg_write(UC_X86_REG_CS, ROMSEG); mu.reg_write(UC_X86_REG_IP, 3)
try:
    mu.emu_start((ROMSEG << 4) + 3, STUB, count=0)
    why = 'returned' if (mu.reg_read(UC_X86_REG_CS) << 4) + mu.reg_read(UC_X86_REG_IP) in (STUB, STUB + 1) else 'stopped'
except UcError as e:
    why = 'error %s' % e
cs, ip = mu.reg_read(UC_X86_REG_CS), mu.reg_read(UC_X86_REG_IP)
print(f'{why} at {cs:04x}:{ip:04x} after {icount} instructions, {len(log)} I/O events')
with open(args[2], 'w') as f:
    for e in log:
        f.write(json.dumps(e) + '\n')
    f.write(json.dumps(['final_regs', {hex(k): hex(v) for k, v in sorted(regs.items())}]) + '\n')
    f.write(json.dumps(['final_pll', [hex(x) for x in pll]]) + '\n')
    f.write(json.dumps(['final_cfg', cfg.hex()]) + '\n')

# ---------------------------------------------------------------- readable listing
NAMES = {0x00: 'CRTC_H_TOTAL_DISP', 0x04: 'CRTC_H_SYNC_STRT_WID', 0x08: 'CRTC_V_TOTAL_DISP',
         0x0C: 'CRTC_V_SYNC_STRT_WID', 0x10: 'CRTC_VLINE_CRNT_VLINE', 0x14: 'CRTC_OFF_PITCH',
         0x18: 'CRTC_INT_CNTL', 0x1C: 'CRTC_GEN_CNTL', 0x20: 'DSP_CONFIG', 0x24: 'DSP_ON_OFF',
         0x2C: 'MEM_BUF_CNTL', 0x34: 'MEM_ADDR_CONFIG', 0x4C: 'VGA_DSP_CONFIG?', 0x50: 'VGA_DSP_ON_OFF?',
         0x78: 'GP_IO', 0x7C: 'HW_DEBUG', 0x80: 'SCRATCH_REG0', 0x84: 'SCRATCH_REG1', 0x90: 'CLOCK_CNTL',
         0xA0: 'BUS_CNTL', 0xAC: 'EXT_MEM_CNTL', 0xB0: 'MEM_CNTL', 0xB4: 'MEM_VGA_WP_SEL',
         0xB8: 'MEM_VGA_RP_SEL', 0xC0: 'DAC_REGS', 0xC4: 'DAC_CNTL', 0xD0: 'GEN_TEST_CNTL',
         0xDC: 'CONFIG_CNTL', 0xE0: 'CONFIG_CHIP_ID', 0xE4: 'CONFIG_STAT0'}
with open(args[2].rsplit('.', 1)[0] + '.txt', 'w') as f:
    f.write('# mach64 register and PLL writes made by the BIOS POST (emulated); instruction count first.\n'
            '# DAC_REGS palette writes and VGA port writes are left out. Names recalled from atyfb/atiregs.h.\n')
    pll_addr = 0
    for e in log:
        if e[0] == 'cfgw':
            f.write(f'{e[4]:9}  config[{e[1]:#04x}]/{e[3]} <- {e[2]:#x}\n')
        elif e[0] == 'out':
            off, v, w = e[1], e[2], e[3]
            reg = off & ~3
            if reg == 0x90 and off == 0x91:
                pll_addr = v
                continue
            if reg == 0x90 and off == 0x92:
                f.write(f'{e[4]:9}  PLL[{(pll_addr >> 2) & 0xF:#04x}] <- {v:#04x}'
                        f'{"" if pll_addr & 2 else "   (write enable clear)"}\n')
                continue
            if reg == 0xC0:
                continue
            f.write(f'{e[4]:9}  {NAMES.get(reg, hex(reg))}{"" if w == 4 else f" byte {off & 3}/{w}"} <- {v:#x}\n')
    f.write('\nfinal block 0: ' + ' '.join(f'{NAMES.get(k, hex(k))}={v:#x}' for k, v in sorted(regs.items())) + '\n')
    f.write('final PLL: ' + ' '.join(f'{i:x}:{v:02x}' for i, v in enumerate(pll)) + '\n')
