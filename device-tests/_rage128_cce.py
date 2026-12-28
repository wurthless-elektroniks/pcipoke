"""Rage 128 CCE helpers shared by the device tests: registers, packet builders,
the microcode image, and starting, feeding and stopping the CCE in PIO modes.

Not a test file. rage128_cce_pio.py measured what this relies on (run
20261227-085106) and explains where the microcode comes from.
"""
import hashlib
import importlib.util
import os
import struct

from pcipoke import AgentError, RigLost, testing

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")


def _sibling(name):
    path = os.path.join(HERE, name + ".py")
    spec = importlib.util.spec_from_file_location(f"pcipoke_dt_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def models_from(name):
    """Another suite, for its models, without its tests joining this run."""
    mine = list(testing._registry)
    try:
        return _sibling(name)
    finally:
        testing._registry[:] = mine


R = _sibling("_rage128")

RAGE128_GL = dict(vendor=0x1002, device=0x5245)

PM4_BUFFER_CNTL = 0x0704                # mode 31:28, NOUPDATE 27, ring size 4:0
PM4_BUFFER_DL_RPTR = 0x0710
PM4_BUFFER_DL_WPTR = 0x0714
PM4_FIFO_FREE = 0x0740                  # no known name; Mac OS 9 reads free FIFO entries here
PM4_STAT = 0x07B8                       # free entries 11:0, BUSY 16, GUI_ACTIVE 31
PM4_MICROCODE_ADDR = 0x07D4
PM4_MICROCODE_RADDR = 0x07D8
PM4_MICROCODE_DATAH = 0x07DC
PM4_MICROCODE_DATAL = 0x07E0
PM4_MICRO_CNTL = 0x07FC
FREERUN = 1 << 30
NOUPDATE = 1 << 27
PM4_BUSY_BITS = 1 << 31 | 1 << 16
FIFO_WINDOW = 0x1000                    # PM4_FIFO_DATA_EVEN; 0x1004 is PM4_FIFO_DATA_ODD
GUI_SCRATCH_REG0 = 0x15E0               # six of them
SCRATCH = [GUI_SCRATCH_REG0 + 4 * i for i in range(6)]

STATUS = {"PM4_STAT": PM4_STAT, "PM4_FIFO_FREE": PM4_FIFO_FREE, "GUI_STAT": R.GUI_STAT,
          "PM4_MICRO_CNTL": PM4_MICRO_CNTL, "PM4_BUFFER_CNTL": PM4_BUFFER_CNTL}
PM4_REGISTERS = {
    "PM4_BUFFER_OFFSET": 0x0700, "PM4_BUFFER_CNTL": 0x0704, "PM4_BUFFER_WM_CNTL": 0x0708,
    "PM4_BUFFER_DL_RPTR_ADDR": 0x070C, "PM4_BUFFER_DL_RPTR": 0x0710, "PM4_BUFFER_DL_WPTR": 0x0714,
    "PM4_VC_FPU_SETUP": 0x071C, "PM4_IW_INDOFF": 0x0738, "PM4_IW_INDSIZE": 0x073C, "PM4_FIFO_FREE": 0x0740,
    "PM4_STAT": 0x07B8, "PM4_MICROCODE_ADDR": 0x07D4, "PM4_MICROCODE_RADDR": 0x07D8, "PM4_BUFFER_ADDR": 0x07F0,
    "PM4_MICRO_CNTL": 0x07FC, "GUI_STAT": R.GUI_STAT,
}
R.NAMES.update({reg: name for name, reg in PM4_REGISTERS.items()})
R.NAMES.update({PM4_MICROCODE_DATAH: "PM4_MICROCODE_DATAH", PM4_MICROCODE_DATAL: "PM4_MICROCODE_DATAL"})
R.NAMES.update({reg: f"GUI_SCRATCH_REG{i}" for i, reg in enumerate(SCRATCH)})

PIO_MODES = {1: 192, 3: 128, 5: 64, 7: 64, 15: 64}      # mode: primary FIFO entries (r128_reg.h's names)
SETTLE_US = 2000                        # a few register writes take the engine far less
WORDS = 256


# ------------------------------------------------------------ packets

def type0(reg, values, one_reg=False):
    """Register writes: consecutive registers from reg, or all to reg."""
    return [(len(values) - 1) << 16 | (0x8000 if one_reg else 0) | reg >> 2] + list(values)


def type1(reg0, value0, reg1, value1):
    return [1 << 30 | (reg1 >> 2) << 11 | reg0 >> 2, value0, value1]


def type2():
    return [2 << 30]


def type3(opcode, payload):
    return [3 << 30 | (len(payload) - 1) << 16 | opcode << 8] + list(payload)


def padded(dwords):
    """An even number of dwords, as every driver sends them."""
    return dwords + type2() if len(dwords) & 1 else dwords


# ------------------------------------------------------------ the CCE

def ucode_file(t):
    """--opt ucode=NAME: data/rage128_cce_NAME.bin, or a path; else $PCIPOKE_R128_UCODE; else data/rage128_cce.bin."""
    name = t.option("ucode")
    if name is None:
        return os.environ.get("PCIPOKE_R128_UCODE") or os.path.join(DATA, "rage128_cce.bin")
    path = name if os.path.dirname(name) or name.endswith(".bin") else os.path.join(DATA, f"rage128_cce_{name}.bin")
    if not os.path.exists(path):
        raise FileNotFoundError(f"--opt ucode={name}: no {path}")
    return path


def load_image(t):
    """The microcode as [(DATAH, DATAL)] and its SHA-1, or (None, None) without a file."""
    path = ucode_file(t)
    if not os.path.exists(path):
        return None, None
    with open(path, "rb") as f:
        data = f.read()
    if len(data) != 8 * WORDS:
        raise ValueError(f"{path}: {len(data)} bytes, not {8 * WORDS}; make it with tools/r128_ucode.py")
    d = struct.unpack(f"<{2 * WORDS}I", data)
    return list(zip(d[::2], d[1::2])), hashlib.sha1(data).hexdigest()


def need_image(t):
    """The image, logging which it is; skips the case without one."""
    words, sha1 = load_image(t)
    if words is None:
        t.skip("no microcode: see the top of rage128_cce_pio.py")
    t.result("microcode SHA-1", sha1)
    return words


def pack(words):
    return b"".join(struct.pack("<II", *w) for w in words)


def write_ucode(card, words):
    """Load words from address 0, the CCE stopped and the engine idle."""
    with card.rig.batch() as b:
        card.wait_idle(b)
        b.write32(card.regs + PM4_MICROCODE_ADDR, 0)
        for high, low in words:
            b.write32(card.regs + PM4_MICROCODE_DATAH, high)
            b.write32(card.regs + PM4_MICROCODE_DATAL, low)


def read_ucode(card):
    """All words by letting the read address advance."""
    with card.rig.batch() as b:
        b.write32(card.regs + PM4_MICROCODE_RADDR, 0)
        got = [(b.read32(card.regs + PM4_MICROCODE_DATAH), b.read32(card.regs + PM4_MICROCODE_DATAL))
               for _ in range(WORDS)]
    return [(h.value, low.value) for h, low in got]


def status(card):
    with card.rig.batch() as b:
        got = {name: b.read32(card.regs + reg) for name, reg in STATUS.items()}
    return {name: r.value for name, r in got.items()}


def busy(stat):
    """Whether status() shows anything still going on."""
    return bool(stat["PM4_STAT"] & PM4_BUSY_BITS or stat["GUI_STAT"] & R.GUI_ACTIVE
                or stat["GUI_STAT"] & R.GUI_FIFOCNT != R.FIFO_EMPTY)


def stop(t, card):
    """The CCE off and the engine idle, whatever state they were in; reboots the
    rig if a soft reset can't do it."""
    card.w(PM4_MICRO_CNTL, 0)
    card.w(PM4_BUFFER_CNTL, NOUPDATE)           # mode 0: direct register writes again
    try:
        card.engine_reset()
        card.w(PM4_BUFFER_DL_WPTR, 0)
        card.w(PM4_BUFFER_DL_RPTR, 0)
    except AgentError as e:
        if e.name != "TIMEOUT":
            raise
        t.note(f"the engine stayed busy after stopping the CCE and a soft reset (GUI_STAT {e.detail:#010x})")
        print("      the engine stayed busy after a soft reset: rebooting the rig")
        t.rig.reboot()
        raise RigLost("rebooted the rig: the engine stayed busy after stopping the CCE") from e


def start(card, mode, freerun=True):
    """Select a mode with the CCE stopped, reading PM4_BUFFER_ADDR as ATI's sample
    code does. freerun None leaves PM4_MICRO_CNTL alone."""
    card.w(PM4_BUFFER_CNTL, mode << 28 | NOUPDATE)
    card.r(0x07F0)
    if freerun is not None:
        card.w(PM4_MICRO_CNTL, FREERUN if freerun else 0)


def send(card, dwords, first=0):
    """Write dwords to the FIFO window, even and odd in turn. first is the
    position of dwords[0] in the stream."""
    with card.rig.batch() as b:
        for i, value in enumerate(dwords, first):
            b.write32(card.regs + FIFO_WINDOW + 4 * (i & 1), value & 0xFFFFFFFF)


def settle(card):
    """Give the CCE time to work, then the status and the scratch registers."""
    card.rig.delay(SETTLE_US)
    stat = status(card)
    with card.rig.batch() as b:
        got = [b.read32(card.regs + reg) for reg in SCRATCH]
    return stat, [r.value for r in got]


def clear_scratch(card):
    """Known values in the scratch registers, by direct writes with the CCE off."""
    values = [0xC1EA0000 | i for i in range(len(SCRATCH))]
    with card.rig.batch() as b:
        card.queue_writes(b, list(zip(SCRATCH, values)))
        card.wait_idle(b)
    return values


def randoms(t, n):
    return [t.rng.getrandbits(32) for _ in range(n)]
